"""The audit middleware and the audit of refused HTTP requests (POLICY.md section 9,
control 7).

Every request the dispatcher sees leaves one event, whatever the dispatcher does with
it, even when the request is cancelled: the server stopping, or the caller going away.
A call the gateway had already answered keeps the gateway's outcome, so a block still
counts toward the lockout (section 8); a request cut short before that is recorded as
cancelled. The cancellation itself goes on. A write that the database never answers is
given up after a deadline, and the result is withheld, as for a refused write.

Requests refused before the dispatcher (tokens, headers, methods) are recorded by the
HTTP layer, up to a cap per address, and never twice.
"""

from __future__ import annotations

import hashlib
import logging
import threading
from functools import partial
from typing import Any, cast

import anyio
import anyio.lowlevel
import anyio.to_thread
import pytest
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken
from mcp.server.context import HandlerResult, ServerRequestContext
from mcp.shared.exceptions import MCPError
from mcp_types import INTERNAL_ERROR, INVALID_PARAMS, METHOD_NOT_FOUND
from pydantic import TypeAdapter, ValidationError
from starlette.requests import Request
from starlette.types import Message, Receive, Scope, Send

from mcp_server.db import AuditStore, AuditUnavailableError
from mcp_server.policy.audit import AuditEvent
from mcp_server.policy.limits import AddressLimiter, SubjectGate
from mcp_server.server import (
    _AUDIT_MARK,
    _EVENT,
    AUDIT_WITHHELD_MESSAGE,
    AuditMiddleware,
    HttpAudit,
)

pytestmark = pytest.mark.anyio

ARGUMENTS = {"sql": "SELECT name FROM providers", "purpose": "a test"}
DEADLINE_S = 0.2  # a short write deadline, so a hanging write is given up quickly


class FakeAudit:
    """Records the events written; optionally refuses them, as an unreachable log does,
    or holds each write until `release` is set, as a database that stops answering does."""

    def __init__(self, *, refuse: bool = False, hang: bool = False) -> None:
        self.events: list[AuditEvent] = []
        self.refuse = refuse
        self.hang = hang
        self.release = threading.Event()

    def append(self, event: AuditEvent) -> None:
        if self.hang:
            self.release.wait(timeout=30)
        if self.refuse:
            raise AuditUnavailableError("the audit log could not be written (OperationalError)")
        self.events.append(event)


def middleware(audit: FakeAudit, gate: SubjectGate | None = None) -> AuditMiddleware:
    return AuditMiddleware(cast(AuditStore, audit), gate)


def context(
    method: str = "tools/call",
    *,
    subject: str | None = "ana",
    request_id: int = 7,
    arguments: object = ARGUMENTS,
    tool: str = "run_readonly_sql",
) -> ServerRequestContext[Any, Any]:
    scope: dict[str, Any] = {"type": "http", "client": ("127.0.0.1", 50000), "headers": []}
    if subject is not None:
        token = AccessToken(
            token="not-a-real-token",
            client_id="claimlens-dev",
            scopes=["claimlens.query"],
            subject=subject,
            claims={"role": "analyst"},
        )
        scope["user"] = AuthenticatedUser(token)
    is_call = method == "tools/call"
    return ServerRequestContext(
        session=cast(Any, None),
        lifespan_context={},
        protocol_version="2026-07-28",
        method=method,
        params={"name": tool, "arguments": arguments} if is_call else {},
        request_id=request_id,
        request=Request(scope),
    )


def gateway_blocked() -> None:
    """What call_tool copies into the event once the gateway has answered: here, a block."""
    event = _EVENT.get()
    assert event is not None
    event.outcome, event.reason, event.hits = "blocked", "identifier_match", ["ssn"]
    event.submitted_sql = event.executed_sql = ARGUMENTS["sql"]
    event.row_count = 1


def test_the_middleware_uses_the_gate_it_is_given() -> None:
    gate = SubjectGate()  # empty, so falsy: it has a length
    assert middleware(FakeAudit(), gate).gate is gate


@pytest.mark.parametrize("method", ["tools/call", "tools/list"])
async def test_a_request_cancelled_while_it_runs_still_leaves_an_event(method: str) -> None:
    audit, gate = FakeAudit(), SubjectGate()
    running = anyio.Event()

    async def call_next(_: ServerRequestContext[Any, Any]) -> HandlerResult:
        running.set()
        await anyio.sleep_forever()
        return None  # never reached

    with anyio.fail_after(5):
        async with anyio.create_task_group() as group:
            group.start_soon(middleware(audit, gate), context(method), call_next)
            await running.wait()
            group.cancel_scope.cancel()
    (event,) = audit.events
    assert (event.method, event.outcome, event.reason) == (method, "error", "cancelled")
    assert (event.request_id, event.subject, event.role) == ("7", "ana", "analyst")
    assert event.duration_ms is not None
    if method == "tools/call":
        assert (event.tool, event.arguments) == ("run_readonly_sql", ARGUMENTS)
    assert len(gate) == 0  # the gate was released


@pytest.mark.parametrize("lands", ["inside the handler", "after the handler returned"])
async def test_a_call_cancelled_after_the_gateway_answered_keeps_its_outcome(lands: str) -> None:
    # The gateway runs to the end in its worker thread; the cancellation reaches the
    # task at its next checkpoint, inside the SDK or at the event's own write.
    audit = FakeAudit()

    async def call_next(_: ServerRequestContext[Any, Any]) -> HandlerResult:
        gateway_blocked()
        scope.cancel()
        if lands == "inside the handler":
            await anyio.lowlevel.checkpoint()
        return {"content": []}

    with anyio.fail_after(5), anyio.CancelScope() as scope:
        await middleware(audit)(context(), call_next)
    (event,) = audit.events
    assert (event.outcome, event.reason, event.hits) == ("blocked", "identifier_match", ["ssn"])
    assert (event.submitted_sql, event.row_count) == (ARGUMENTS["sql"], 1)


async def test_a_call_cancelled_while_waiting_at_the_gate_still_leaves_an_event() -> None:
    audit, gate = FakeAudit(), SubjectGate()
    server = middleware(audit, gate)  # one middleware, as one server has
    holding, release = anyio.Event(), anyio.Event()

    async def first(_: ServerRequestContext[Any, Any]) -> HandlerResult:
        holding.set()
        await release.wait()
        event = _EVENT.get()
        assert event is not None
        event.outcome = "ok"
        return {"content": []}

    async def second(_: ServerRequestContext[Any, Any]) -> HandlerResult:
        raise AssertionError("a cancelled wait never reaches the handler")

    with anyio.fail_after(5):
        async with anyio.create_task_group() as group:
            group.start_soon(server, context(request_id=1), first)
            await holding.wait()
            async with anyio.create_task_group() as waiting:
                waiting.start_soon(server, context(request_id=2), second)
                await anyio.wait_all_tasks_blocked()
                assert len(gate) == 1  # the second call waits behind the first
                waiting.cancel_scope.cancel()
            release.set()
    outcomes = {event.request_id: (event.outcome, event.reason) for event in audit.events}
    assert outcomes == {"1": ("ok", None), "2": ("error", "cancelled")}
    assert len(gate) == 0


@pytest.mark.parametrize("when", ["before the handler", "while the handler runs"])
async def test_a_cancellation_goes_on_when_its_event_cannot_be_written(
    when: str, caplog: pytest.LogCaptureFixture
) -> None:
    # The audit failure is logged. The cancellation, not an MCP error, is what leaves,
    # so the task group ends quietly.
    audit = FakeAudit(refuse=True)
    running = anyio.Event()

    async def call_next(_: ServerRequestContext[Any, Any]) -> HandlerResult:
        running.set()
        await anyio.sleep_forever()
        return None  # never reached

    with caplog.at_level(logging.ERROR, logger="mcp_server.server"), anyio.fail_after(5):
        async with anyio.create_task_group() as group:
            if when == "before the handler":
                group.cancel_scope.cancel()  # lands at the call's first checkpoint, the gate
            group.start_soon(middleware(audit), context(), call_next)
            if when == "while the handler runs":
                await running.wait()
                group.cancel_scope.cancel()
    assert running.is_set() == (when == "while the handler runs")
    assert any("not written" in record.getMessage() for record in caplog.records)


# -- what the dispatcher refuses ------------------------------------------------------


def invalid_params() -> ValidationError:
    """The error the SDK raises when a request's params do not fit its model."""
    try:
        TypeAdapter(int).validate_python("not a number")
    except ValidationError as error:
        return error
    raise AssertionError("the value validated")


async def ok_next(_: ServerRequestContext[Any, Any]) -> HandlerResult:
    return {"tools": []}


@pytest.mark.parametrize(
    ("error", "outcome", "reason"),
    [
        (MCPError(code=METHOD_NOT_FOUND, message="no such method"), "rejected", "method_not_found"),
        (MCPError(code=INVALID_PARAMS, message="bad params"), "rejected", "invalid_params"),
        (MCPError(code=INTERNAL_ERROR, message="it broke"), "error", "internal_error"),
        (MCPError(code=-32099, message="another error"), "error", "rpc_error"),
        (invalid_params(), "rejected", "invalid_params"),
        (RuntimeError("it broke"), "error", "internal_error"),
    ],
    ids=["unknown method", "bad params", "rpc internal", "other rpc", "params model", "crash"],
)
async def test_a_request_the_dispatcher_refuses_leaves_one_event_with_its_reason(
    error: Exception, outcome: str, reason: str
) -> None:
    audit = FakeAudit()

    async def call_next(_: ServerRequestContext[Any, Any]) -> HandlerResult:
        raise error

    with pytest.raises(type(error)):
        await middleware(audit)(context("prompts/list"), call_next)
    (event,) = audit.events
    assert (event.method, event.outcome, event.reason) == ("prompts/list", outcome, reason)


@pytest.mark.parametrize("arguments", [[1, 2], "SELECT 1", 5, False])
async def test_arguments_that_are_not_an_object_are_recorded_as_sent(arguments: object) -> None:
    audit = FakeAudit()

    async def call_next(_: ServerRequestContext[Any, Any]) -> HandlerResult:
        raise invalid_params()

    with pytest.raises(ValidationError):
        await middleware(audit)(context(arguments=arguments), call_next)
    (event,) = audit.events
    assert event.arguments == {"_raw": arguments}
    assert (event.outcome, event.reason) == ("rejected", "invalid_params")


async def test_a_call_without_arguments_records_none() -> None:
    audit = FakeAudit()
    await middleware(audit)(context(arguments=None), ok_next)
    assert audit.events[0].arguments is None


# -- a database that stops answering --------------------------------------------------


async def test_an_audit_write_that_hangs_is_given_up_and_the_result_withheld(
    caplog: pytest.LogCaptureFixture,
) -> None:
    audit = FakeAudit(hang=True)
    server = AuditMiddleware(cast(AuditStore, audit), write_deadline_s=DEADLINE_S)
    try:
        with anyio.fail_after(5), pytest.raises(MCPError) as raised:
            await server(context("tools/list"), ok_next)
    finally:
        audit.release.set()
    assert raised.value.error.message == AUDIT_WITHHELD_MESSAGE
    assert any("not written" in record.getMessage() for record in caplog.records)


async def set_later(flag: threading.Event, delay_s: float) -> None:
    await anyio.sleep(delay_s)
    flag.set()


async def test_audit_writes_have_worker_threads_of_their_own() -> None:
    # Gateway calls stuck on a silent database can hold every default worker thread;
    # events must still be written, or given up, rather than wait for one. The stuck
    # thread is let go after a while, so a write that does wait still ends, late.
    audit, stuck = FakeAudit(), threading.Event()
    threads = anyio.to_thread.current_default_thread_limiter()
    total = threads.total_tokens
    threads.total_tokens = 1
    try:
        async with anyio.create_task_group() as group:
            group.start_soon(partial(anyio.to_thread.run_sync, stuck.wait, abandon_on_cancel=True))
            await anyio.wait_all_tasks_blocked()
            group.start_soon(set_later, stuck, 2.0)
            with anyio.fail_after(10):
                await middleware(audit)(context("tools/list"), ok_next)
            written_while_stuck = not stuck.is_set()
            stuck.set()
            group.cancel_scope.cancel()
    finally:
        threads.total_tokens = total
    assert written_while_stuck
    assert [event.outcome for event in audit.events] == ["ok"]


# -- requests refused before the dispatcher (HttpAudit) -------------------------------


def refusing_app(status: int, *, challenge: str = "", dispatched: bool = False) -> Any:
    """An app that answers every request with `status`; `dispatched` marks the request
    as one the dispatcher saw, as AuditMiddleware does."""

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        if dispatched:
            scope[_AUDIT_MARK].dispatched = True
        headers = [(b"www-authenticate", challenge.encode())] if challenge else []
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": b""})

    return app


def http_audit(app: Any, audit: FakeAudit, **options: Any) -> HttpAudit:
    return HttpAudit(app, cast(AuditStore, audit), "/mcp", **options)


async def post(http: HttpAudit, *, token: bool = False) -> int:
    headers = [(b"authorization", b"Bearer not-a-real-token")] if token else []
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/mcp",
        "headers": headers,
        "client": ("127.0.0.1", 50000),
    }
    sent: list[Message] = []

    async def receive() -> Message:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: Message) -> None:
        sent.append(message)

    await http(scope, receive, send)
    status: int = sent[0]["status"]
    return status


@pytest.mark.parametrize(
    ("status", "token", "challenge", "outcome", "reason"),
    [
        (401, False, 'Bearer error="invalid_token"', "unauthenticated", "missing_token"),
        (401, True, 'Bearer error="invalid_token"', "unauthenticated", "invalid_token"),
        (403, True, 'Bearer error="insufficient_scope"', "unauthenticated", "insufficient_scope"),
        (421, True, "", "rejected", "http_421"),
    ],
)
async def test_a_refused_request_is_recorded_with_why(
    status: int, token: bool, challenge: str, outcome: str, reason: str
) -> None:
    audit = FakeAudit()
    http = http_audit(refusing_app(status, challenge=challenge), audit)
    assert await post(http, token=token) == status
    (event,) = audit.events
    assert (event.method, event.outcome, event.reason) == ("HTTP POST", outcome, reason)
    assert (event.client_address, event.subject) == ("127.0.0.1", None)


async def test_a_dispatched_request_refused_over_http_is_not_recorded_again() -> None:
    # The 2026-07-28 protocol answers an unknown method with HTTP 404 and bad params
    # with 400; AuditMiddleware has already written that request's event.
    audit = FakeAudit()
    assert await post(http_audit(refusing_app(404, dispatched=True), audit), token=True) == 404
    assert audit.events == []


async def test_refused_requests_past_the_cap_are_counted_in_the_next_event() -> None:
    audit, now = FakeAudit(), [1000.0]
    http = http_audit(refusing_app(401), audit)
    http.limiter = AddressLimiter(per_minute=1, clock=lambda: now[0])
    for _ in range(3):
        await post(http)
    now[0] += 60
    await post(http)
    assert [event.arguments for event in audit.events] == [None, {"not_recorded_before_this": 2}]


async def test_a_refusal_is_sent_even_when_its_event_hangs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    audit = FakeAudit(hang=True)
    http = http_audit(refusing_app(401), audit, write_deadline_s=DEADLINE_S)
    try:
        with anyio.fail_after(5):
            assert await post(http) == 401
    finally:
        audit.release.set()
    assert any("could not be recorded" in record.getMessage() for record in caplog.records)


# -- the agent's answer check keeps no text in the log --------------------------------


@pytest.mark.parametrize(
    "arguments",
    [{"text": "Jose871 Garcia152 billed the most."}, {"text": ["Jose871 Garcia152"]}, "Jose871"],
)
async def test_a_checked_answer_is_recorded_by_its_digest_not_its_text(arguments: object) -> None:
    audit = FakeAudit()
    await middleware(audit)(context(tool="check_answer", arguments=arguments), ok_next)
    (event,) = audit.events
    assert event.arguments is not None
    assert set(event.arguments) == {"text_sha256", "text_chars"}
    assert "Jose871" not in repr(event.arguments)
    if isinstance(arguments, dict) and isinstance(arguments["text"], str):
        text = arguments["text"]
        assert event.arguments == {
            "text_sha256": hashlib.sha256(text.encode()).hexdigest(),
            "text_chars": len(text),
        }
