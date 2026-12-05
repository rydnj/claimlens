"""The agent's HTTP API (docs/plans/phase-3.md, sections 1, 3 and 4).

`POST /v1/ask` answers one question. Before any model call it:

1. verifies the bearer token exactly as the MCP server does (the same verifier, issuer
   and audience: control 1) and requires the `claimlens.query` scope, so a caller
   without a valid token cannot spend anything;
2. reads at most `body_bytes` of the body and checks its shape and the question's length;
3. refuses a flood from one user (`flood_per_minute`, well above the quota) before
   anything is stored, so the question log cannot be filled at the request rate;
4. records the question, who asked it and the request id in the audit schema's question
   log (control 7), refusing the question if the log does not take it in time;
5. counts the question against the user's per-minute and per-day quotas;
6. checks that the spend ledger has room for a question under every cap, the user's
   share of the day included;
7. waits briefly for one of a fixed number of slots, so a burst cannot pile up work.
   A refusal at step 6 or 7 gives the question back to the user's quota;
8. asks the MCP server for the role's schema, which also checks that the user is not
   locked out, before any model call (review 3).

Then it runs the graph under a time limit, with the user's own token on every MCP call,
and returns the answer, the SQL, the table and the question's usage. The answer is plain
text: a client shows it as text, never as markdown or HTML.

The API keeps no state between requests: a clarification comes back as
`{"asked", "reply"}` with the next request. Errors carry a fixed code and message and
the request id, never a stack trace or a provider's text. Every response carries
X-Request-Id and Cache-Control: no-store. The API serves no docs or OpenAPI schema.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from typing import Any, Literal, Protocol

import anyio
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from opentelemetry.trace import SpanKind, Tracer
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from agent.graph import (
    LOCKED_CODE,
    LOCKED_TEXT,
    AgentContext,
    AgentState,
    AnswerChecks,
    ModelChoice,
    build_graph,
    run_agent,
    usage_of,
)
from agent.llm.client import LlmClient, LlmError, ProviderQuotaError
from agent.llm.ledger import BudgetExceededError, LedgerCorruptError, SpendLedger
from agent.prompts import (
    PROMPT_VERSION,
    Clarification,
    planner_prefix,
    prompt_version,
    without_metrics,
)
from agent.quotas import QuotaExceededError, SubjectQuotas
from agent.tools import Cell, ToolRefusal, Tools, ToolsFactory, ToolUnavailable
from agent.tracing import (
    TRACE_ID,
    RecentTraces,
    TracedLlm,
    TracedTools,
    question_for_trace,
    span,
    trace_attributes,
    trace_id_of,
)
from mcp_server.db import AuditUnavailableError
from mcp_server.policy.audit import QuestionRecord
from mcp_server.policy.auth import JwtVerifier, Principal, principal_from
from mcp_server.policy.roles import Role

LOG = logging.getLogger("claimlens.agent")

REQUEST_ID_HEADER = "X-Request-Id"
MAX_QUESTION_CHARS = 1_000
BUDGET_MESSAGE = "The service has used its model budget for now. Try again later."
SHARE_MESSAGE = "You have used your share of today's model budget. Try again tomorrow (UTC)."
FLOOD_MESSAGE = "Too many requests. Wait a minute, then try again."
AUDIT_MESSAGE = "The audit log is unavailable, so the question was not run. Try again later."


@dataclass(frozen=True)
class ApiLimits:
    """Bounds on one request's size, time and share of the server."""

    body_bytes: int = 16_384
    # The whole request's deadline, from its start: time spent recording the question or
    # waiting for a slot comes off the answer's, since the web and CloudFront give up at a
    # fixed time from the start too.
    timeout_s: float = 120.0
    max_concurrent: int = 4
    queue_wait_s: float = 5.0
    table_rows: int = 200
    # Below this much room under any spend cap, no question starts. A question's calls
    # run one at a time, each settling at its real cost before the next, so the room
    # must hold one call's reservation: enough for this agent's prompts on the cheapest
    # model (results/agent/prompt_sizes.txt), not for a dearer model or a prompt near
    # MAX_INPUT_BYTES. Such a call is refused by the ledger mid-question (D152).
    min_headroom_usd: Decimal = Decimal("0.02")
    schema_ttl_s: float = 600.0
    # A question the log has not recorded by then is refused, and nothing runs.
    audit_timeout_s: float = 5.0
    # Requests a minute from one user past which nothing is stored: five times the
    # default quota, so only a flood meets it.
    flood_per_minute: int = 30
    # How long /readyz reuses its answer, so polling it cannot load the ledger, the MCP
    # server or the question log's pool.
    readiness_ttl_s: float = 5.0


class QuestionLog(Protocol):
    """Where every question is recorded before anything runs (mcp_server.db.QuestionLog;
    POLICY.md section 9)."""

    def append(self, record: QuestionRecord) -> None:
        """Record one question, or raise AuditUnavailableError."""
        ...

    def ready(self) -> bool:
        """Whether the log answers now."""
        ...


@dataclass(frozen=True)
class AgentServices:
    """Everything the API uses, built once per process (agent/__main__.py)."""

    verifier: JwtVerifier
    llm: LlmClient
    ledger: SpendLedger
    tools: ToolsFactory
    quotas: SubjectQuotas
    tracer: Tracer
    questions: QuestionLog
    models: ModelChoice = field(default_factory=ModelChoice)
    limits: ApiLimits = field(default_factory=ApiLimits)
    probe: Callable[[], Awaitable[bool]] | None = None  # does the MCP server answer?
    # False only for the Phase 5 baseline without the metrics layer, which the evaluation
    # harness builds; `python -m agent` always serves the full agent.
    metrics: bool = True
    # Routing by difficulty (Phase 6, agent/graph.py): set only by the harness's routing
    # experiment. `python -m agent` serves `models` for every call.
    hard_models: ModelChoice | None = None
    # The recent questions' spans, for the trace view (Phase 7); None: no view.
    traces: RecentTraces | None = None


# -- the request and the response ------------------------------------------------------


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class ClarificationIn(_Input):
    asked: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS)
    reply: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS)


class AskRequest(_Input):
    question: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS)
    clarification: ClarificationIn | None = Field(
        default=None, description="The question the agent asked, and the user's reply."
    )


class QueryOut(BaseModel):
    tool: str
    submitted: str
    executed_sql: str | None
    row_count: int | None
    truncated: bool | None
    suppressed_cells: int | None
    refused: str | None


class ColumnOut(BaseModel):
    name: str
    type: str


class TableOut(BaseModel):
    columns: list[ColumnOut]
    rows: list[list[Cell]]
    row_count: int
    truncated: bool


class MetricOut(BaseModel):
    name: str
    label: str
    definition: str
    unit: str


class ChecksOut(BaseModel):
    filtered: list[str]
    unsupported_numbers: list[str]


class UsageOut(BaseModel):
    calls: int
    input_tokens: int
    cached_tokens: int
    output_tokens: int
    reasoning_tokens: int
    replayed_calls: int  # answered from the response cache, at no cost
    cost_usd: str
    models: list[str]  # the models the question's calls used


class AskResponse(BaseModel):
    status: Literal["answered", "clarify", "declined", "blocked", "failed"]
    answer: str
    queries: list[QueryOut]
    table: TableOut | None
    metric: MetricOut | None
    checks: ChecksOut
    trace_id: str
    request_id: str
    usage: UsageOut


# -- errors ---------------------------------------------------------------------------


class ApiError(Exception):
    """A refusal with a fixed code and message."""

    def __init__(
        self, status: int, code: str, message: str, headers: dict[str, str] | None = None
    ) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.message = message
        self.headers = headers or {}

    def response(self, request_id: str) -> JSONResponse:
        body = {"error": {"code": self.code, "message": self.message}, "request_id": request_id}
        return JSONResponse(body, status_code=self.status, headers=self.headers)


NO_TRACE = "There is no trace of yours with that id."


def _seconds_to_utc_midnight() -> int:
    now = dt.datetime.now(dt.UTC)
    tomorrow = dt.datetime.combine(now.date() + dt.timedelta(days=1), dt.time(), dt.UTC)
    return max(1, int((tomorrow - now).total_seconds()))


def _budget_refusal(cap: str) -> ApiError:
    """The refusal for a cap with no room left: the user's share of the day is theirs to
    wait out (429), the rest are the service's (503). A day's cap says when it resets."""
    until_midnight = {"Retry-After": str(_seconds_to_utc_midnight())}
    if cap == "subject_daily":
        return ApiError(429, "daily_share_used", SHARE_MESSAGE, until_midnight)
    return ApiError(503, "budget_spent", BUDGET_MESSAGE, until_midnight if cap == "daily" else {})


def _leaves(error: BaseException) -> Iterator[BaseException]:
    """The failures inside an exception group, depth first; the error itself otherwise."""
    if isinstance(error, BaseExceptionGroup):
        for inner in error.exceptions:
            yield from _leaves(inner)
    else:
        yield error


def _api_error(error: BaseException) -> ApiError | None:
    """The refusal for a known failure while answering; None for anything else. A failure
    inside the MCP connection arrives wrapped in exception groups, as anyio's task groups
    raise it, and maps as the first known failure inside them."""
    for leaf in _leaves(error):
        mapped = _known_failure(leaf)
        if mapped is not None:
            return mapped
    return None


def _known_failure(error: BaseException) -> ApiError | None:
    if isinstance(error, BudgetExceededError):
        return _budget_refusal(error.cap)
    if isinstance(error, ProviderQuotaError | LedgerCorruptError):
        return ApiError(503, "budget_spent", BUDGET_MESSAGE)
    if isinstance(error, LlmError):
        return ApiError(502, "model_failed", "The language model gave no usable answer.")
    if isinstance(error, ToolUnavailable):
        return ApiError(502, "data_unavailable", "The data service did not answer.")
    if isinstance(error, TimeoutError):
        return ApiError(504, "timeout", "The question took too long to answer.")
    return None


# -- the request id on every response -------------------------------------------------


class RequestIdMiddleware:
    """Gives each request a fresh id (never the client's), and sets it, with
    Cache-Control: no-store, on every response."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_id = uuid.uuid4().hex
        scope.setdefault("state", {})["request_id"] = request_id

        async def send_with_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers[REQUEST_ID_HEADER] = request_id
                headers["Cache-Control"] = "no-store"
                headers["X-Content-Type-Options"] = "nosniff"
            await send(message)

        await self.app(scope, receive, send_with_id)


# -- answering ------------------------------------------------------------------------


class PrefixCache:
    """The planner instructions per role, kept for `ttl_s`: repeated questions share one
    byte-identical prefix (so the provider can cache it) and skip the catalog call.

    The schema itself is asked for on every question. That call is the first the server
    sees, and the server checks the user's lock before any tool, so a locked-out user is
    refused before any model call (review 3); the prefix is reused only while the
    schema is the same. Keyed by the role from the verified token and the schema's
    digest; a role's schema is the same for every user."""

    def __init__(
        self, ttl_s: float, clock: Callable[[], float] = time.monotonic, *, metrics: bool = True
    ) -> None:
        self._ttl_s = ttl_s
        self._clock = clock
        self._metrics = metrics
        self._entries: dict[tuple[Role, str], tuple[float, str]] = {}

    async def get(self, role: Role, tools: Tools) -> str:
        schema = await tools.describe_schema()
        if schema.get("role") != role.value:
            raise ToolUnavailable("the MCP server described another role's tables")
        key = (role, hashlib.sha256(json.dumps(schema, sort_keys=True).encode()).hexdigest())
        now = self._clock()
        found = self._entries.get(key)
        if found is not None and now - found[0] < self._ttl_s:
            return found[1]
        if self._metrics:
            prefix = planner_prefix(role, schema, await tools.metric_catalog())
        else:  # the baseline without metrics never reads the catalog
            prefix = planner_prefix(role, without_metrics(schema), None)
        self._entries = {k: v for k, v in self._entries.items() if k[0] != role}
        self._entries[key] = (now, prefix)
        return prefix


class _Answerer:
    def __init__(self, services: AgentServices) -> None:
        self.services = services
        self.limits = services.limits
        self.graph = build_graph()
        self.llm = TracedLlm(services.llm, services.tracer)
        self.prefixes = PrefixCache(services.limits.schema_ttl_s, metrics=services.metrics)
        self.slots = asyncio.Semaphore(services.limits.max_concurrent)
        flood = services.limits.flood_per_minute
        self.flood = SubjectQuotas(per_minute=flood, per_day=flood * 24 * 60)
        self._readiness: tuple[float, dict[str, bool]] | None = None

    async def ask(self, request: Request) -> JSONResponse:
        request_id: str = request.state.request_id
        started = time.monotonic()
        deadline = asyncio.get_running_loop().time() + self.limits.timeout_s
        try:
            principal, token = self._authenticate(request)
            asked = _parse(await _read_body(request, self.limits.body_bytes))
            try:
                self.flood.acquire(principal.subject)
            except QuotaExceededError as error:
                LOG.warning("ask %s dropped: over the flood limit", request_id)
                raise ApiError(
                    429,
                    "too_many_requests",
                    FLOOD_MESSAGE,
                    {"Retry-After": str(error.retry_after_s)},
                ) from None
            await self._record(request, request_id, principal, asked)
            try:
                self.services.quotas.acquire(principal.subject)
            except QuotaExceededError as error:
                raise ApiError(
                    429,
                    "quota_exceeded",
                    f"You have asked the most questions allowed per {error.window}.",
                    {"Retry-After": str(error.retry_after_s)},
                ) from None
            try:
                await self._check_budget(principal.subject)
                await self._take_slot()
            except ApiError:
                # Refused before anything ran: the question does not count.
                self.services.quotas.refund(principal.subject)
                raise
            try:
                address = None if request.client is None else request.client.host
                body, state = await self._answer(
                    request_id, principal, token, asked, deadline, client_address=address
                )
            finally:
                self.slots.release()
        except ApiError as error:
            LOG.info("ask %s refused: %s", request_id, error.code)
            return error.response(request_id)
        except Exception as error:
            mapped = _api_error(error)
            if mapped is None:
                LOG.exception("ask %s failed", request_id)
                mapped = ApiError(500, "internal_error", "The question could not be answered.")
            else:
                LOG.warning("ask %s failed: %s", request_id, type(error).__name__)
            return mapped.response(request_id)
        usage = body.usage
        LOG.info(
            "ask %s %s role=%s calls=%d cost_usd=%s ms=%d",
            request_id,
            state["status"],
            principal.role.value,
            usage.calls,
            usage.cost_usd,
            (time.monotonic() - started) * 1000,
        )
        return JSONResponse(body.model_dump(mode="json"))

    def trace(self, request: Request, trace_id: str) -> JSONResponse:
        """A question's spans, for the user who asked it only. Any other trace, someone
        else's or none at all, is the same 404, so the view tells nobody what exists."""
        request_id: str = request.state.request_id
        try:
            principal, _ = self._authenticate(request)
        except ApiError as error:
            return error.response(request_id)
        store = self.services.traces
        found = (
            store.trace(trace_id, principal.subject)
            if store is not None and TRACE_ID.fullmatch(trace_id)
            else None
        )
        if found is None:
            return ApiError(404, "not_found", NO_TRACE).response(request_id)
        return JSONResponse({"trace_id": trace_id, "spans": found, "request_id": request_id})

    def _authenticate(self, request: Request) -> tuple[Principal, str]:
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        token = token.strip()
        if scheme.lower() != "bearer" or not token:
            raise ApiError(
                401, "unauthorized", "A bearer token is required.", {"WWW-Authenticate": "Bearer"}
            )
        principal = principal_from(self.services.verifier.verify(token))
        if principal is None:
            raise ApiError(
                401,
                "invalid_token",
                "The bearer token is not valid.",
                {"WWW-Authenticate": 'Bearer error="invalid_token"'},
            )
        required = self.services.verifier.required_scope  # the token mode's scope
        if required not in principal.scopes:
            raise ApiError(
                403,
                "insufficient_scope",
                f"The token lacks the {required} scope.",
                {"WWW-Authenticate": f'Bearer error="insufficient_scope", scope="{required}"'},
            )
        return principal, token

    async def _record(
        self, request: Request, request_id: str, principal: Principal, asked: AskRequest
    ) -> None:
        """Record the question before anything runs (control 7; POLICY.md section 9). A
        question the log does not take within `audit_timeout_s` is refused: the write
        may still land later, but nothing has run."""
        clarification = asked.clarification
        record = QuestionRecord(
            request_id=request_id,
            subject=principal.subject,
            role=principal.role,
            question=asked.question,
            clarification_asked=None if clarification is None else clarification.asked,
            clarification_reply=None if clarification is None else clarification.reply,
            client_address=None if request.client is None else request.client.host,
        )
        try:
            with anyio.fail_after(self.limits.audit_timeout_s):
                await anyio.to_thread.run_sync(
                    self.services.questions.append, record, abandon_on_cancel=True
                )
        except (AuditUnavailableError, TimeoutError):
            raise ApiError(503, "audit_unavailable", AUDIT_MESSAGE) from None

    async def _check_budget(self, subject: str) -> None:
        try:
            cap, room = await anyio.to_thread.run_sync(self.services.ledger.tightest, subject)
        except LedgerCorruptError:
            raise ApiError(503, "budget_spent", BUDGET_MESSAGE) from None
        if room < self.limits.min_headroom_usd:
            raise _budget_refusal(cap)

    async def _take_slot(self) -> None:
        """One of the slots, within `queue_wait_s`; the caller releases it."""
        try:
            async with asyncio.timeout(self.limits.queue_wait_s):
                await self.slots.acquire()
        except TimeoutError:
            raise ApiError(
                503, "busy", "The service is busy. Try again shortly.", {"Retry-After": "5"}
            ) from None

    async def _prefix(self, role: Role, tools: Tools) -> str:
        """The planner prefix, after the server has checked the user's lock."""
        try:
            return await self.prefixes.get(role, tools)
        except ToolRefusal as refusal:
            if refusal.code == LOCKED_CODE:
                raise ApiError(403, "locked_out", LOCKED_TEXT) from None
            raise ToolUnavailable(f"describe_schema was refused ({refusal.code})") from None

    async def _answer(
        self,
        request_id: str,
        principal: Principal,
        token: str,
        asked: AskRequest,
        deadline: float,
        *,
        client_address: str | None = None,
    ) -> tuple[AskResponse, AgentState]:
        services = self.services
        clarification = (
            Clarification(asked.clarification.asked, asked.clarification.reply)
            if asked.clarification is not None
            else None
        )
        tags = [f"role:{principal.role.value}", f"model:{services.models.plan}"]
        with (
            trace_attributes({"langfuse.user.id": principal.subject, "langfuse.trace.tags": tags}),
            span(services.tracer, "agent.ask", SpanKind.SERVER) as root,
        ):
            root.set_attributes(
                {
                    "langfuse.trace.name": "agent.ask",
                    "langfuse.observation.input": json.dumps(
                        {"question": question_for_trace(asked.question)}
                    ),
                    "claimlens.request_id": request_id,
                    "claimlens.subject": principal.subject,
                    "claimlens.role": principal.role.value,
                    "claimlens.question": question_for_trace(asked.question),
                    "claimlens.clarified": clarification is not None,
                    "claimlens.prompt.version": prompt_version(metrics=services.metrics),
                }
            )
            async with (
                asyncio.timeout_at(deadline),
                services.tools(token, asked.question, request_id, client_address) as opened,
            ):
                tools = TracedTools(opened, services.tracer)
                context = AgentContext(
                    llm=self.llm,
                    tools=tools,
                    role=principal.role,
                    prefix=await self._prefix(principal.role, tools),
                    subject=principal.subject,
                    models=services.models,
                    tracer=services.tracer,
                    metrics=services.metrics,
                    hard_models=services.hard_models,
                )
                state = await run_agent(
                    self.graph,
                    question=asked.question,
                    clarification=clarification,
                    context=context,
                )
            usage = usage_of(state)
            root.set_attributes(
                {
                    "langfuse.trace.tags": [*tags, f"outcome:{state['status']}"],
                    "langfuse.observation.output": json.dumps({"status": state["status"]}),
                    "claimlens.status": state["status"],
                    "claimlens.steps": state.get("steps", []),
                    "claimlens.difficulty": state["route"].difficulty if "route" in state else "",
                    "claimlens.llm.calls": usage["calls"],
                    "claimlens.llm.cost_usd": float(usage["cost_usd"]),
                    "claimlens.unsupported_numbers": len(
                        state.get("checks", AnswerChecks()).unsupported_numbers
                    ),
                }
            )
            return self._response(state, request_id, trace_id_of(root), usage), state

    def _response(
        self, state: AgentState, request_id: str, trace_id: str, usage: dict[str, Any]
    ) -> AskResponse:
        result = state.get("result")
        status = state["status"]
        table = None
        if result is not None and status == "answered":
            shown = result.rows[: self.limits.table_rows]
            table = TableOut(
                columns=[ColumnOut(name=name, type=kind) for name, kind in result.columns],
                rows=[list(row) for row in shown],
                row_count=result.row_count,
                truncated=result.truncated or len(shown) < result.row_count,
            )
        metric = state.get("metric")
        checks = state.get("checks", AnswerChecks())
        return AskResponse(
            status=status,
            answer=state["answer"],
            queries=[QueryOut(**asdict(record)) for record in state.get("queries", [])],
            table=table,
            metric=(
                MetricOut(
                    name=metric.name,
                    label=metric.label,
                    definition=metric.definition,
                    unit=metric.unit,
                )
                if metric is not None and status == "answered"
                else None
            ),
            checks=ChecksOut(
                filtered=list(checks.filtered),
                unsupported_numbers=list(checks.unsupported_numbers),
            ),
            trace_id=trace_id,
            request_id=request_id,
            usage=UsageOut(**usage),
        )

    async def ready(self) -> JSONResponse:
        """Whether a question could run now, reused for `readiness_ttl_s`: the check
        reads the whole ledger and asks the MCP server and the question log, and anyone
        may call it."""
        now = time.monotonic()
        if self._readiness is None or now - self._readiness[0] >= self.limits.readiness_ttl_s:
            self._readiness = (now, await self._readiness_now())
        found = self._readiness[1]
        return JSONResponse(found, status_code=200 if found["ready"] else 503)

    async def _readiness_now(self) -> dict[str, bool]:
        try:
            remaining = await anyio.to_thread.run_sync(self.services.ledger.remaining)
            budget = remaining >= self.limits.min_headroom_usd
        except LedgerCorruptError:
            budget = False
        probe = self.services.probe
        mcp = True if probe is None else await probe()
        try:
            with anyio.fail_after(self.limits.audit_timeout_s):
                audit = await anyio.to_thread.run_sync(
                    self.services.questions.ready, abandon_on_cancel=True
                )
        except TimeoutError:
            audit = False
        return {"ready": budget and mcp and audit, "budget": budget, "mcp": mcp, "audit": audit}


async def _read_body(request: Request, limit: int) -> bytes:
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > limit:
        raise ApiError(413, "too_large", f"The request body is over {limit} bytes.")
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
            raise ApiError(413, "too_large", f"The request body is over {limit} bytes.")
    return bytes(body)


def _parse(body: bytes) -> AskRequest:
    try:
        return AskRequest.model_validate_json(body)
    except ValidationError as error:
        problems = "; ".join(
            f"{'.'.join(str(part) for part in item['loc']) or 'body'}: {item['msg']}"
            for item in error.errors(include_input=False, include_url=False)
        )
        raise ApiError(422, "invalid_request", f"The request is not valid. {problems}") from None


def create_app(services: AgentServices) -> FastAPI:
    """The API over one set of services."""
    answerer = _Answerer(services)
    app = FastAPI(
        title="ClaimLens agent",
        version=PROMPT_VERSION,
        description="Questions about synthetic claims data, answered with SQL.",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.add_middleware(RequestIdMiddleware)

    @app.post(
        "/v1/ask",
        response_model=AskResponse,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {"application/json": {"schema": AskRequest.model_json_schema()}},
            }
        },
    )
    async def ask(request: Request) -> JSONResponse:
        return await answerer.ask(request)

    @app.get("/v1/traces/{trace_id}")
    async def trace(request: Request, trace_id: str) -> JSONResponse:
        return answerer.trace(request, trace_id)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz() -> JSONResponse:
        return await answerer.ready()

    return app
