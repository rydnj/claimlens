"""The trace view (Phase 7): `GET /v1/traces/{trace_id}` shows a question's spans to the
user who asked it, and to no one else (POLICY.md section 11). Langfuse stays on this
machine (D210), so the agent keeps its recent traces in memory. Spans never hold a
result's rows or the answer's text, so neither does the view."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

import httpx2
import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.trace import set_span_in_context

from agent.api import AgentServices, create_app
from agent.config import AgentSettings
from agent.llm.fake import ScriptedLlm
from agent.schemas import Answer, Plan, Route
from agent.tracing import RecentTraces
from mcp_server.policy.roles import Role
from tests.unit.agent_fakes import (
    SALES_SCHEMA,
    DevIssuer,
    FakeTools,
    FakeToolsFactory,
    agent_services,
    result,
)

QUESTION = {"question": "Which payer had the most claims?"}


def record_trace(store: RecentTraces, subject: str, *children: str, end_root: bool = True) -> str:
    """One question's spans: a root `agent.ask` naming `subject`, with `children`."""
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(store))
    tracer = provider.get_tracer("test")
    root = tracer.start_span("agent.ask", attributes={"claimlens.subject": subject})
    parent = set_span_in_context(root)
    for name in children:
        tracer.start_span(name, context=parent).end()
    if end_root:
        root.end()
    return format(root.get_span_context().trace_id, "032x")


def test_a_users_own_trace_is_shown_to_them() -> None:
    store = RecentTraces()
    trace_id = record_trace(store, "user-a", "agent.node.classify", "llm.call", "mcp.tool")
    spans = store.trace(trace_id, "user-a")
    assert spans is not None
    kinds = {span["name"]: span["kind"] for span in spans}
    assert kinds == {
        "agent.ask": "other",
        "agent.node.classify": "graph",
        "llm.call": "model",
        "mcp.tool": "tool",
    }
    (root,) = [span for span in spans if span["name"] == "agent.ask"]
    assert root["parent_id"] is None
    assert all(span["parent_id"] == root["span_id"] for span in spans if span is not root)
    for span in spans:
        assert datetime.fromisoformat(span["start"]).utcoffset() is not None  # UTC, stated
        assert span["duration_ms"] >= 0


def test_another_users_trace_or_an_unknown_one_is_not_shown() -> None:
    store = RecentTraces()
    trace_id = record_trace(store, "user-a", "llm.call")
    assert store.trace(trace_id, "user-b") is None
    assert store.trace("0" * 32, "user-a") is None


def test_a_trace_still_running_is_not_shown() -> None:
    # Spans arrive as they end; the root, which names the user, ends last.
    store = RecentTraces()
    trace_id = record_trace(store, "user-a", "llm.call", end_root=False)
    assert store.trace(trace_id, "user-a") is None


def test_the_oldest_traces_are_dropped() -> None:
    store = RecentTraces(capacity=2)
    first, second, third = (record_trace(store, "user-a", "llm.call") for _ in range(3))
    assert store.trace(first, "user-a") is None
    assert store.trace(second, "user-a") is not None
    assert store.trace(third, "user-a") is not None


def test_list_attributes_are_shown_as_text() -> None:
    store = RecentTraces()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(store))
    with provider.get_tracer("test").start_as_current_span(
        "agent.ask", attributes={"claimlens.subject": "user-a", "tags": ["role:sales", "x:y"]}
    ) as root:
        pass
    spans = store.trace(format(root.get_span_context().trace_id, "032x"), "user-a")
    assert spans is not None
    assert spans[0]["attributes"]["tags"] == "role:sales, x:y"


def test_an_empty_trace_path_keeps_no_trace_file() -> None:
    # The deployed agent writes no trace file (CL_TRACE_PATH empty); its traces live in
    # memory for the view, and go nowhere else.
    assert AgentSettings(cl_trace_path="").cl_trace_path is None


@asynccontextmanager
async def client(agent: AgentServices) -> AsyncIterator[httpx2.AsyncClient]:
    transport = httpx2.ASGITransport(app=create_app(agent))
    async with httpx2.AsyncClient(transport=transport, base_url="http://agent.test") as opened:
        yield opened


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def answering_agent(issuer: DevIssuer, tmp_path: Path, traces: RecentTraces) -> AgentServices:
    """An agent that answers from rows and with an answer whose words are distinctive."""
    sql = "SELECT payer_name, count(*) AS claims FROM claims GROUP BY 1 ORDER BY 2 DESC"
    llm = ScriptedLlm(
        {
            "classify": [
                Route(
                    route="answer",
                    difficulty="easy",
                    reason="Claims by payer.",
                    clarifying_question=None,
                    decline_message=None,
                )
            ],
            "plan": [Plan(approach="sql", metric=None, sql=sql, purpose="Claims by payer.")],
            "answer": [Answer(answer="Zephyrine Mutual had 98,765 claims, the most.")],
        }
    )
    rows = result([["Zephyrine Mutual", 98765]], sql=sql)
    tools = FakeToolsFactory(FakeTools(rows, schema=SALES_SCHEMA))
    return agent_services(
        issuer.verifier(), tmp_path / "spend.jsonl", llm=llm, tools=tools, traces=traces
    )


@pytest.mark.anyio
async def test_the_asker_reads_their_trace_and_no_one_else_does(
    issuer: DevIssuer, tmp_path: Path
) -> None:
    agent = answering_agent(issuer, tmp_path, RecentTraces())
    owner = issuer.token(Role.SALES, subject="user-owner")
    other = issuer.token(Role.SALES, subject="user-other")
    async with client(agent) as http:
        asked = await http.post("/v1/ask", json=QUESTION, headers=bearer(owner))
        assert asked.status_code == 200
        trace_id = asked.json()["trace_id"]
        mine = await http.get(f"/v1/traces/{trace_id}", headers=bearer(owner))
        theirs = await http.get(f"/v1/traces/{trace_id}", headers=bearer(other))
        unknown = await http.get(f"/v1/traces/{'0' * 32}", headers=bearer(owner))
        malformed = await http.get("/v1/traces/not-a-trace-id", headers=bearer(owner))
        anonymous = await http.get(f"/v1/traces/{trace_id}")
    assert mine.status_code == 200
    body = mine.json()
    assert body["trace_id"] == trace_id
    assert body["request_id"] == mine.headers["x-request-id"]
    names = {span["name"] for span in body["spans"]}
    assert {"agent.ask", "llm.call", "mcp.tool"} <= names
    for refused in (theirs, unknown, malformed):
        assert refused.status_code == 404
        assert refused.json()["error"]["code"] == "not_found"
    assert anonymous.status_code == 401


@pytest.mark.anyio
async def test_a_trace_holds_no_rows_and_no_answer_text(issuer: DevIssuer, tmp_path: Path) -> None:
    agent = answering_agent(issuer, tmp_path, RecentTraces())
    owner = issuer.token(Role.SALES, subject="user-owner")
    async with client(agent) as http:
        asked = await http.post("/v1/ask", json=QUESTION, headers=bearer(owner))
        assert "Zephyrine" in asked.text  # the answer and its rows came back to the asker
        view = await http.get(f"/v1/traces/{asked.json()['trace_id']}", headers=bearer(owner))
    assert view.status_code == 200
    shown = json.dumps(view.json())
    assert "Zephyrine" not in shown
    assert "98765" not in shown
    assert "98,765" not in shown


@pytest.fixture(scope="module")
def issuer(tmp_path_factory: pytest.TempPathFactory) -> DevIssuer:
    return DevIssuer.create(tmp_path_factory.mktemp("issuer"))
