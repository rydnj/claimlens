"""The agent's MCP client (agent/tools.py; docs/plans/phase-3.md, section 4): every call
carries the question and the request id, results are validated against the server's
own models, refusals are read strictly from their envelope, and failures never pass the
server's or the transport's text on."""

from __future__ import annotations

import socket
from typing import Any, cast

import httpx2
import pytest
from mcp import Client
from mcp.shared.exceptions import MCPError
from mcp_types import CallToolResult, TextContent

from agent.schemas import MetricCall, MetricFilter
from agent.tools import (
    CORRELATION_META,
    QUESTION_META,
    McpTools,
    ToolRefusal,
    ToolUnavailable,
    connect,
    mcp_headers,
    refusal,
)
from mcp_server.policy.output_filter import BEGIN, END, envelope
from mcp_server.server import CORRELATION_META as SERVER_CORRELATION_META
from mcp_server.server import QUESTION_META as SERVER_QUESTION_META
from mcp_server.tools import MAX_PURPOSE_LENGTH

pytestmark = pytest.mark.anyio

QUERY_OUTPUT: dict[str, Any] = {
    "executed_sql": "SELECT 1 AS one LIMIT 1000",
    "columns": [{"name": "one", "type": "integer"}],
    "rows": [[1]],
    "row_count": 1,
    "truncated": False,
    "suppressed_cells": 0,
    "rewrites": ["limit_added"],
    "audit_id": "00000000-0000-0000-0000-000000000001",
}
COMPILED: dict[str, Any] = {
    "metric": {
        "name": "claim_count",
        "label": "Claim count",
        "definition": "Distinct claims.",
        "unit": "claims",
        "grain": "claim",
        "sql": "SELECT count(DISTINCT claim_key) AS claim_count FROM claims",
        "columns": ["claim_count"],
    },
    "notes": [],
}


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def ok(payload: dict[str, Any]) -> CallToolResult:
    text, _ = envelope(payload)
    return CallToolResult(content=[TextContent(type="text", text=text)], structured_content=payload)


def error(text: str) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=text)], is_error=True)


class FakeClient:
    """Stands in for mcp.Client: answers call_tool from a script and records the calls."""

    def __init__(self, *answers: CallToolResult | Exception) -> None:
        self.answers = list(answers)
        self.calls: list[tuple[str, dict[str, Any] | None, Any]] = []

    async def call_tool(
        self, name: str, arguments: dict[str, Any] | None = None, *, meta: Any = None
    ) -> CallToolResult:
        self.calls.append((name, arguments, meta))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def tools(client: FakeClient) -> McpTools:
    return McpTools(cast(Client, client), question="Claims by payer?", request_id="req-1")


def test_the_meta_keys_are_the_servers() -> None:
    assert QUESTION_META == SERVER_QUESTION_META
    assert CORRELATION_META == SERVER_CORRELATION_META


async def test_every_call_carries_the_question_and_the_request_id() -> None:
    client = FakeClient(ok(QUERY_OUTPUT))
    found = await tools(client).run_sql("SELECT 1 AS one", "x" * (MAX_PURPOSE_LENGTH + 9))
    ((name, arguments, meta),) = client.calls
    assert name == "run_readonly_sql"
    assert meta == {QUESTION_META: "Claims by payer?", CORRELATION_META: "req-1"}
    assert arguments is not None
    assert len(arguments["purpose"]) == MAX_PURPOSE_LENGTH
    assert found.rows == ((1,),)
    assert found.columns == (("one", "integer"),)


async def test_a_metric_call_sends_filters_as_a_mapping_and_leaves_out_nulls() -> None:
    client = FakeClient(ok(COMPILED))
    call = MetricCall(
        name="claim_count",
        group_by=["payer"],
        filters=[MetricFilter(dimension="service_year", values=["2025"])],
        time_grain="year",
        start=None,
        end=None,
    )
    compiled = await tools(client).compile_metric(call)
    ((_, arguments, _),) = client.calls
    assert arguments == {
        "name": "claim_count",
        "group_by": ["payer"],
        "filters": {"service_year": ["2025"]},
        "time_grain": "year",
    }
    assert compiled.sql == COMPILED["metric"]["sql"]


async def test_a_refusal_becomes_a_tool_refusal() -> None:
    text, _ = envelope({"error": {"code": "table_not_allowed", "message": "no such table"}})
    with pytest.raises(ToolRefusal) as refused:
        await tools(FakeClient(error(text))).run_sql("SELECT * FROM patients", None)
    assert (refused.value.code, refused.value.message) == ("table_not_allowed", "no such table")


NONCE = "0123456789abcdef"


@pytest.mark.parametrize(
    "text",
    [
        "the server is down",
        f"{BEGIN} {NONCE}\n{{}}\n{END} fedcba9876543210",
        f"{BEGIN} {NONCE}\n{{}}\n\n{END} {NONCE}",
        f"{BEGIN} {NONCE}\nnot json\n{END} {NONCE}",
        f'{BEGIN} {NONCE}\n{{"error": {{"code": 7, "message": "x"}}}}\n{END} {NONCE}',
        f'{BEGIN} {NONCE}\n{{"rows": []}}\n{END} {NONCE}',
        f"{BEGIN} 0123\n{{}}\n{END} 0123",
    ],
)
def test_a_refusal_that_cannot_be_read_is_unavailable(text: str) -> None:
    assert isinstance(refusal("run_readonly_sql", error(text)), ToolUnavailable)


async def test_a_result_that_does_not_match_the_servers_model_is_unavailable() -> None:
    bad = ok(QUERY_OUTPUT | {"rows": "not rows"})
    with pytest.raises(ToolUnavailable):
        await tools(FakeClient(bad)).run_sql("SELECT 1", None)


@pytest.mark.parametrize(
    "failure",
    [
        MCPError(-32603, "audit unavailable: secret detail"),
        httpx2.ConnectError("secret detail"),
    ],
)
async def test_a_failed_call_is_unavailable_without_its_text(failure: Exception) -> None:
    with pytest.raises(ToolUnavailable) as failed:
        await tools(FakeClient(failure)).describe_schema()
    assert "secret detail" not in str(failed.value)
    assert failed.value.__suppress_context__


async def test_an_unreachable_server_is_unavailable() -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    url = f"http://127.0.0.1:{port}/mcp"
    with pytest.raises(ToolUnavailable):
        async with connect(url, "token", question="q", request_id="r", timeout_s=5):
            pytest.fail("connected to a closed port")


async def test_an_answer_check_sends_the_text_and_passes_quietly() -> None:
    text = "Medicare had the most claims in 2025, with 35,027."
    client = FakeClient(ok({"text": text}))
    await tools(client).check_answer(text)
    ((name, arguments, meta),) = client.calls
    assert (name, arguments) == ("check_answer", {"text": text})
    assert meta == {QUESTION_META: "Claims by payer?", CORRELATION_META: "req-1"}


async def test_an_answer_check_that_comes_back_changed_is_unavailable() -> None:
    client = FakeClient(ok({"text": "something else"}))
    with pytest.raises(ToolUnavailable):
        await tools(client).check_answer("Medicare had the most claims.")


@pytest.mark.parametrize("code", ["audit_unavailable", "internal_error", "busy", "unavailable"])
async def test_a_refusal_for_a_server_outage_is_unavailable(code: str) -> None:
    """An outage is not a policy decision: it must neither be retried by the planner nor
    shown as a withheld answer."""
    text, _ = envelope({"error": {"code": code, "message": "secret detail"}})
    with pytest.raises(ToolUnavailable) as failed:
        await tools(FakeClient(error(text))).run_sql("SELECT 1", None)
    assert "secret detail" not in str(failed.value)
    with pytest.raises(ToolUnavailable):
        await tools(FakeClient(error(text))).check_answer("Acme had 10 claims.")


async def test_a_blocked_answer_check_is_a_refusal() -> None:
    text, _ = envelope({"error": {"code": "blocked", "message": "blocked by the data policy"}})
    with pytest.raises(ToolRefusal) as refused:
        await tools(FakeClient(error(text))).check_answer("The top patient is someone.")
    assert refused.value.code == "blocked"


def test_the_mcp_requests_carry_the_token_and_the_clients_address() -> None:
    assert mcp_headers("a.b.c", "203.0.113.9") == {
        "Authorization": "Bearer a.b.c",
        "X-Forwarded-For": "203.0.113.9",
    }
    assert mcp_headers("a.b.c", None) == {"Authorization": "Bearer a.b.c"}
