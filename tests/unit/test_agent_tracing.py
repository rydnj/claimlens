"""Tracing (agent/tracing.py; docs/plans/phase-3.md, sections 5 and 7): one trace per
question with a span for each node, model call and tool call; tokens and cost on every
model call; no result rows and no answer text in any span; errors by type only."""

from __future__ import annotations

import json
from pathlib import Path

import httpx2
import pytest
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from agent.llm.fake import ScriptedLlm
from agent.schemas import Answer, Plan, Route
from agent.tracing import WITHHELD_QUESTION, JsonLinesExporter, span
from tests.unit.agent_fakes import (
    DevIssuer,
    FakeTools,
    FakeToolsFactory,
    agent_services,
    decline_script,
    post_ask,
    result,
)

pytestmark = pytest.mark.anyio

SQL = "SELECT payer_name, count(*) AS claims FROM claims GROUP BY 1 ORDER BY 2 DESC"
CELL = "Zebra Mutual"
ANSWER_TEXT = "Zebra Mutual had 1,200 claims, the most; Beta had 900."


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(scope="module")
def issuer(tmp_path_factory: pytest.TempPathFactory) -> DevIssuer:
    return DevIssuer.create(tmp_path_factory.mktemp("issuer"))


async def answered(issuer: DevIssuer, tmp_path: Path) -> tuple[httpx2.Response, list[ReadableSpan]]:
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
            "plan": [Plan(approach="sql", metric=None, sql=SQL, purpose="Claims by payer.")],
            "answer": [Answer(answer=ANSWER_TEXT)],
        }
    )
    tools = FakeToolsFactory(FakeTools(result([[CELL, 1200], ["Beta", 900]], sql=SQL)))
    exporter = InMemorySpanExporter()
    agent = agent_services(
        issuer.verifier(), tmp_path / "spend.jsonl", llm=llm, tools=tools, exporter=exporter
    )
    response = await post_ask(
        agent, {"question": "Which payer had the most claims?"}, issuer.token()
    )
    assert response.status_code == httpx2.codes.OK
    return response, list(exporter.get_finished_spans())


def names(spans: list[ReadableSpan]) -> list[str]:
    return [item.name for item in spans]


async def test_one_trace_per_question_with_a_span_per_node_call_and_tool(
    issuer: DevIssuer, tmp_path: Path
) -> None:
    response, spans = await answered(issuer, tmp_path)
    trace_ids = {format(item.context.trace_id, "032x") for item in spans if item.context}
    assert trace_ids == {response.json()["trace_id"]}
    found = names(spans)
    assert found.count("agent.ask") == 1
    for node in ("classify", "plan", "query", "check", "answer"):
        assert found.count(f"agent.node.{node}") == 1, node
    assert found.count("llm.call") == 3
    tools = [(item.attributes or {}).get("mcp.tool.name") for item in spans]
    assert sorted(str(tool) for tool in tools if tool) == [
        "check_answer",
        "describe_schema",
        "get_metric",
        "run_readonly_sql",
    ]


async def test_model_call_spans_carry_tokens_and_cost(issuer: DevIssuer, tmp_path: Path) -> None:
    _, spans = await answered(issuer, tmp_path)
    calls = [item for item in spans if item.name == "llm.call"]
    assert [(item.attributes or {}).get("claimlens.llm.purpose") for item in calls] == [
        "classify",
        "plan",
        "answer",
    ]
    for item in calls:
        attributes = item.attributes or {}
        assert attributes["gen_ai.usage.input_tokens"] == 1_000
        assert attributes["gen_ai.usage.output_tokens"] == 50
        assert attributes["claimlens.llm.cost_usd"] == 0.0
        assert attributes["gen_ai.request.model"] == "gpt-6-luna"


async def test_no_span_holds_a_row_or_the_answer(issuer: DevIssuer, tmp_path: Path) -> None:
    _, spans = await answered(issuer, tmp_path)
    for item in spans:
        for key, value in (item.attributes or {}).items():
            assert CELL not in str(value), (item.name, key)
            assert ANSWER_TEXT not in str(value), (item.name, key)
    (sql_span,) = [item for item in spans if (item.attributes or {}).get("db.query.text")]
    assert sql_span.attributes is not None
    assert sql_span.attributes["claimlens.rows"] == 2


async def test_sql_holding_an_ssn_pattern_is_withheld_from_the_trace(
    issuer: DevIssuer, tmp_path: Path
) -> None:
    """The planner copies a value from the question into its SQL, so a span must not
    keep SQL the question span would have withheld (review 3)."""
    sql = "SELECT payer_name, count(*) AS claims FROM claims WHERE note = '123-45-6789'"
    llm = ScriptedLlm(
        {
            "classify": [
                Route(
                    route="answer",
                    difficulty="easy",
                    reason="Claims for one member.",
                    clarifying_question=None,
                    decline_message=None,
                )
            ],
            "plan": [Plan(approach="sql", metric=None, sql=sql, purpose="One member.")],
            "answer": [Answer(answer="Acme had 1 claim.")],
        }
    )
    tools = FakeToolsFactory(FakeTools(result([["Acme", 1]], sql=sql)))
    exporter = InMemorySpanExporter()
    agent = agent_services(
        issuer.verifier(), tmp_path / "spend.jsonl", llm=llm, tools=tools, exporter=exporter
    )
    question = {"question": "Which payer covers the member with SSN 123-45-6789?"}
    response = await post_ask(agent, question, issuer.token())
    assert response.status_code == httpx2.codes.OK
    spans = exporter.get_finished_spans()
    assert any((item.attributes or {}).get("db.query.text") for item in spans)
    for item in spans:
        assert "6789" not in json.dumps(dict(item.attributes or {}))


async def test_a_question_with_an_ssn_pattern_is_withheld_from_the_trace(
    issuer: DevIssuer, tmp_path: Path
) -> None:
    exporter = InMemorySpanExporter()
    agent = agent_services(
        issuer.verifier(), tmp_path / "spend.jsonl", llm=decline_script(), exporter=exporter
    )
    question = {"question": "Which claims belong to 123-45-6789?"}
    response = await post_ask(agent, question, issuer.token())
    assert response.status_code == httpx2.codes.OK
    spans = exporter.get_finished_spans()
    (root,) = [item for item in spans if item.name == "agent.ask"]
    assert root.attributes is not None
    assert root.attributes["claimlens.question"] == WITHHELD_QUESTION
    for item in spans:
        assert "6789" not in json.dumps(dict(item.attributes or {}))


def test_the_file_exporter_writes_a_line_per_span_and_errors_by_type_only(
    tmp_path: Path,
) -> None:
    path = tmp_path / "traces" / "agent.jsonl"
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(JsonLinesExporter(path)))
    tracer = provider.get_tracer("test")
    with span(tracer, "agent.ask"):
        with span(tracer, "llm.call") as call:
            call.set_attribute("gen_ai.usage.input_tokens", 12)
        with pytest.raises(ValueError, match="secret detail"), span(tracer, "mcp.tool"):
            raise ValueError("secret detail")
    text = path.read_text(encoding="utf-8")
    records = [json.loads(line) for line in text.splitlines()]
    assert [record["name"] for record in records] == ["llm.call", "mcp.tool", "agent.ask"]
    assert len({record["trace_id"] for record in records}) == 1
    failed = records[1]
    assert failed["status"] == "ERROR"
    assert failed["attributes"]["error.type"] == "ValueError"
    assert "secret detail" not in text
