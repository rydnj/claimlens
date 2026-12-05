"""The agent's MCP client: the calls it makes to the ClaimLens MCP server
(docs/plans/phase-3.md, section 4).

Each request opens its own client with the user's bearer token, so the server checks
every call against the user's own role; the agent holds no database credentials and no
role of its own. Every call carries the user's question and the request id in `_meta`,
so each audit event ties back to the question (control 7).

The server's answers are data. A success's structured content is validated against the
server's own output models. A refusal is read strictly from its untrusted-data envelope
(both delimiters with one nonce, then JSON) and becomes ToolRefusal(tool, code,
message), unless its code reports an outage (OUTAGE_CODES). That, and anything else, such
as no answer, a protocol error or a result that cannot be read, is ToolUnavailable, and
the server's or transport's text is not passed on.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from typing import Any, Protocol, cast

import anyio
import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError
from mcp_types import CallToolResult, RequestParamsMeta, TextContent
from pydantic import BaseModel, ValidationError

from agent.schemas import MetricCall
from mcp_server.policy.output_filter import BEGIN, END, NONCE_BYTES
from mcp_server.tools import (
    MAX_PURPOSE_LENGTH,
    CheckAnswerOutput,
    MetricOutput,
    QueryOutput,
    SchemaOutput,
)

# The server's _meta keys (mcp_server/server.py), repeated here so the agent does not
# import the server; tests/unit/test_agent_tools.py checks that they match.
QUESTION_META = "claimlens/question"
CORRELATION_META = "claimlens/correlation_id"
MAX_REFUSAL_MESSAGE = 1_000
# Refusals that report the server's own trouble rather than judge the call: the audit
# log, the database or the caller's share of the server is unavailable, or the server
# failed. They are ToolUnavailable, so no plan is retried and no text is withheld for
# them (review 3).
OUTAGE_CODES = frozenset({"audit_unavailable", "internal_error", "busy", "unavailable"})
# Transport failures a call can surface as, besides the protocol's own errors.
_TRANSPORT_ERRORS = (
    httpx2.HTTPError,
    anyio.ClosedResourceError,
    anyio.BrokenResourceError,
    anyio.EndOfStream,
)

Cell = str | int | float | bool | None


@dataclass(frozen=True)
class QueryResult:
    """A query's outcome as the server returned it: the SQL that ran and its rows."""

    executed_sql: str
    columns: tuple[tuple[str, str], ...]  # (name, type)
    rows: tuple[tuple[Cell, ...], ...]
    row_count: int
    truncated: bool
    suppressed_cells: int
    rewrites: tuple[str, ...]
    audit_id: str


@dataclass(frozen=True)
class CompiledMetric:
    """A defined metric compiled into SQL for the caller's role."""

    name: str
    label: str
    definition: str
    unit: str
    grain: str
    sql: str
    columns: tuple[str, ...]


class ToolRefusal(Exception):  # noqa: N818 - a refusal is an outcome, not an error
    """The server refused a call: a policy or input check failed. `message` is the
    server's own text, which the planner may read; it never holds result values."""

    def __init__(self, tool: str, code: str, message: str) -> None:
        super().__init__(f"{tool} refused the call: {code}")
        self.tool = tool
        self.code = code
        self.message = message


class ToolUnavailable(Exception):  # noqa: N818 - named for what the caller sees
    """The server could not be reached, or answered in a way that cannot be read."""


class Tools(Protocol):
    """What the graph calls on the MCP server."""

    async def describe_schema(self) -> dict[str, Any]: ...

    async def metric_catalog(self) -> dict[str, Any]: ...

    async def compile_metric(self, call: MetricCall) -> CompiledMetric: ...

    async def run_sql(self, sql: str, purpose: str | None) -> QueryResult: ...

    async def check_answer(self, text: str) -> None:
        """Pass quietly if the server lets `text` be shown; raise ToolRefusal if not."""
        ...


class ToolsFactory(Protocol):
    """Opens the tools for one request, with the user's token, question and request id,
    and the client's address when the API knows it."""

    def __call__(
        self, token: str, question: str, request_id: str, client_address: str | None = None
    ) -> AbstractAsyncContextManager[Tools]: ...


class McpTools:
    """The calls, through one MCP client that carries the user's token."""

    def __init__(self, client: Client, *, question: str, request_id: str) -> None:
        self._client = client
        self._meta = cast(
            RequestParamsMeta, {QUESTION_META: question, CORRELATION_META: request_id}
        )

    async def describe_schema(self) -> dict[str, Any]:
        found = _validated(SchemaOutput, await self._call("describe_schema", {}))
        return found.model_dump(mode="json")

    async def metric_catalog(self) -> dict[str, Any]:
        found = _validated(MetricOutput, await self._call("get_metric", {}))
        return found.model_dump(mode="json", exclude_none=True)

    async def compile_metric(self, call: MetricCall) -> CompiledMetric:
        arguments: dict[str, Any] = {
            "name": call.name,
            "group_by": list(call.group_by),
            "filters": {item.dimension: list(item.values) for item in call.filters},
        }
        for name in ("time_grain", "start", "end"):
            value = getattr(call, name)
            if value is not None:
                arguments[name] = value
        found = _validated(MetricOutput, await self._call("get_metric", arguments))
        if found.metric is None:
            raise ToolUnavailable("get_metric answered without the compiled metric")
        metric = found.metric
        return CompiledMetric(
            name=metric.name,
            label=metric.label,
            definition=metric.definition,
            unit=metric.unit,
            grain=metric.grain,
            sql=metric.sql,
            columns=tuple(metric.columns),
        )

    async def run_sql(self, sql: str, purpose: str | None) -> QueryResult:
        arguments: dict[str, Any] = {"sql": sql}
        if purpose:
            arguments["purpose"] = purpose[:MAX_PURPOSE_LENGTH]
        found = _validated(QueryOutput, await self._call("run_readonly_sql", arguments))
        return QueryResult(
            executed_sql=found.executed_sql,
            columns=tuple((column.name, column.type) for column in found.columns),
            rows=tuple(tuple(row) for row in found.rows),
            row_count=found.row_count,
            truncated=found.truncated,
            suppressed_cells=found.suppressed_cells,
            rewrites=tuple(found.rewrites),
            audit_id=found.audit_id,
        )

    async def check_answer(self, text: str) -> None:
        found = _validated(CheckAnswerOutput, await self._call("check_answer", {"text": text}))
        if found.text != text:
            # A pass must name the text that was checked, or it passes nothing.
            raise ToolUnavailable("check_answer passed a different text")

    async def _call(self, tool: str, arguments: dict[str, Any]) -> object:
        try:
            result = await self._client.call_tool(tool, arguments, meta=self._meta)
        except MCPError as error:
            raise ToolUnavailable(f"the MCP server failed the {tool} call ({error.code})") from None
        except _TRANSPORT_ERRORS:
            raise ToolUnavailable(f"the MCP server did not answer the {tool} call") from None
        if result.is_error:
            raise refusal(tool, result)
        if result.structured_content is None:
            raise ToolUnavailable(f"the {tool} result carried no structured content")
        return result.structured_content


def _validated[M: BaseModel](model: type[M], payload: object) -> M:
    try:
        return model.model_validate(payload)
    except ValidationError:
        raise ToolUnavailable(f"a result did not match {model.__name__}") from None


def refusal(tool: str, result: CallToolResult) -> ToolRefusal | ToolUnavailable:
    """The refusal an error result carries, or ToolUnavailable if it cannot be read as
    one: exactly one text block, both delimiters with the same nonce, and JSON holding
    {"error": {"code": str, "message": str}}."""
    error = _unwrap(result)
    if isinstance(error, dict):
        error = error.get("error")
    if isinstance(error, dict):
        code, message = error.get("code"), error.get("message")
        if isinstance(code, str) and isinstance(message, str):
            if code in OUTAGE_CODES:
                return ToolUnavailable(f"the MCP server could not serve the {tool} call ({code})")
            return ToolRefusal(tool, code, message[:MAX_REFUSAL_MESSAGE])
    return ToolUnavailable(f"the {tool} refusal could not be read")


def _unwrap(result: CallToolResult) -> object:
    if len(result.content) != 1 or not isinstance(result.content[0], TextContent):
        return None
    try:
        first, body, last = result.content[0].text.split("\n")
    except ValueError:  # not exactly three lines
        return None
    nonce = first.removeprefix(f"{BEGIN} ")
    if nonce == first or len(nonce) != 2 * NONCE_BYTES or last != f"{END} {nonce}":
        return None
    try:
        return json.loads(body)
    except ValueError:
        return None


def mcp_headers(token: str, client_address: str | None) -> dict[str, str]:
    """The headers of every request to the MCP server: the user's token, and the
    client's address when the API knows it. The server trusts that address only from
    the agent's own addresses (mcp_server.policy.forwarded; POLICY.md section 12)."""
    headers = {"Authorization": f"Bearer {token}"}
    if client_address:
        headers["X-Forwarded-For"] = client_address
    return headers


@asynccontextmanager
async def connect(
    url: str,
    token: str,
    *,
    question: str,
    request_id: str,
    timeout_s: float = 60.0,
    client_address: str | None = None,
) -> AsyncIterator[McpTools]:
    """The tools over Streamable HTTP, sending `token` (and the client's address) with
    every request. A failure to connect is ToolUnavailable; errors raised while the
    tools are in use pass through."""
    async with AsyncExitStack() as stack:
        try:
            http = await stack.enter_async_context(
                httpx2.AsyncClient(headers=mcp_headers(token, client_address), timeout=timeout_s)
            )
            client = await stack.enter_async_context(
                Client(
                    streamable_http_client(url, http_client=http), read_timeout_seconds=timeout_s
                )
            )
        except Exception:  # whatever the connection failed with, the caller sees one error
            raise ToolUnavailable("the MCP server could not be reached") from None
        yield McpTools(client, question=question, request_id=request_id)


@dataclass(frozen=True)
class McpToolsFactory:
    """Opens McpTools against one MCP server URL."""

    url: str
    timeout_s: float = 60.0

    def __call__(
        self, token: str, question: str, request_id: str, client_address: str | None = None
    ) -> AbstractAsyncContextManager[Tools]:
        return connect(
            self.url,
            token,
            question=question,
            request_id=request_id,
            timeout_s=self.timeout_s,
            client_address=client_address,
        )
