"""Tracing (agent/tracing.py; docs/plans/phase-3.md, sections 5 and 7): one trace per
question with a span for each node, model call and tool call; tokens and cost on every
model call; no result rows and no answer text in any span; errors by type only."""

from __future__ import annotations

import base64
import json
from pathlib import Path

import httpx2
import pytest
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import SecretStr

from agent.config import AgentSettings
from agent.llm.fake import ScriptedLlm
from agent.schemas import Answer, Plan, Route
from agent.tracing import (
    WITHHELD_QUESTION,
    JsonLinesExporter,
    LangfuseExport,
    TraceAttributes,
    exporters,
    langfuse_export,
    span,
    trace_attributes,
)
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


# -- Langfuse (Phase 6) --------------------------------------------------------------

LOCAL = "http://localhost:3000"
PUBLIC = "pk-lf-" + "a" * 48
SECRET = "sk-lf-" + "b" * 48


def export(host: str = LOCAL) -> LangfuseExport:
    return LangfuseExport(host=host, public_key=PUBLIC, secret_key=SecretStr(SECRET))


@pytest.mark.parametrize(
    "host",
    [
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://[::1]:3000",
        "https://localhost",
        # Compose's own name for the Langfuse on this machine (Phase 7): the agent's
        # container reaches it over Compose's network, not over loopback.
        "http://langfuse-web:3000",
    ],
)
def test_traces_may_go_to_a_langfuse_on_this_machine(host: str) -> None:
    assert export(host).endpoint == host + "/api/public/otel/v1/traces"


@pytest.mark.parametrize(
    "host",
    [
        "https://cloud.langfuse.com",
        "http://langfuse.example:3000",
        "http://10.0.0.5:3000",
        "http://localhost.example.com:3000",
        "ftp://localhost:3000",
        "localhost:3000",
        "http://langfuse-web.example.com:3000",
        "http://langfuse:3000",
        "http://evil-langfuse-web:3000",
    ],
)
def test_traces_never_go_to_a_langfuse_anywhere_else(host: str) -> None:
    # A trace is a copy of the data (POLICY.md): its questions and SQL stay on this machine.
    with pytest.raises(ValueError, match="this machine"):
        export(host)


def test_the_exporter_sends_the_project_keys_and_asks_for_live_ingestion() -> None:
    headers = export().headers()
    token = base64.b64encode(f"{PUBLIC}:{SECRET}".encode()).decode()
    assert headers == {"Authorization": f"Basic {token}", "x-langfuse-ingestion-version": "4"}
    assert SECRET not in repr(export())


def test_traces_go_to_langfuse_only_when_it_is_set_up(tmp_path: Path) -> None:
    assert exporters(None, None) == []
    assert [type(item) for item in exporters(tmp_path / "t.jsonl", None)] == [JsonLinesExporter]
    both = exporters(tmp_path / "t.jsonl", export())
    assert [type(item) for item in both] == [JsonLinesExporter, OTLPSpanExporter]


def settings(host: str | None, *, keys: bool = True) -> AgentSettings:
    public, secret = (SecretStr(PUBLIC), SecretStr(SECRET)) if keys else (None, None)
    return AgentSettings(
        _env_file=None,
        cl_langfuse_host=host,
        cl_langfuse_public_key=public,
        cl_langfuse_secret_key=secret,
    )


def test_settings_turn_langfuse_on_only_with_its_address_and_both_keys() -> None:
    assert langfuse_export(settings(None)) is None
    found = langfuse_export(settings(LOCAL))
    assert found is not None
    assert found.endpoint == export().endpoint
    assert found.headers() == export().headers()
    with pytest.raises(ValueError, match="CL_LANGFUSE_PUBLIC_KEY"):
        langfuse_export(settings(LOCAL, keys=False))


def test_trace_attributes_reach_every_span_started_inside_them() -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(TraceAttributes())
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("test")
    with trace_attributes({"langfuse.user.id": "u1"}), span(tracer, "outer"), span(tracer, "inner"):
        pass
    with span(tracer, "outside"):
        pass
    found = {
        item.name: (item.attributes or {}).get("langfuse.user.id")
        for item in exporter.get_finished_spans()
    }
    assert found == {"outer": "u1", "inner": "u1", "outside": None}


def tags_of(item: ReadableSpan) -> set[str]:
    tags = (item.attributes or {}).get("langfuse.trace.tags", ())
    assert isinstance(tags, tuple | list)
    return {str(tag) for tag in tags}


async def test_every_span_of_a_question_carries_its_user_and_tags(
    issuer: DevIssuer, tmp_path: Path
) -> None:
    _, spans = await answered(issuer, tmp_path)
    users = {(item.attributes or {}).get("langfuse.user.id") for item in spans}
    assert len(users) == 1
    assert None not in users
    for item in spans:
        assert {"role:supervisor", "model:gpt-6-luna"} <= tags_of(item), item.name


async def test_model_calls_are_generations_and_tool_calls_are_tools(
    issuer: DevIssuer, tmp_path: Path
) -> None:
    _, spans = await answered(issuer, tmp_path)
    kinds = {
        (item.name, (item.attributes or {}).get("langfuse.observation.type")) for item in spans
    }
    assert ("llm.call", "generation") in kinds
    assert ("mcp.tool", "tool") in kinds
    for item in spans:
        attributes = item.attributes or {}
        if item.name == "llm.call":
            assert attributes["gen_ai.usage.cost"] == 0.0
            usage = json.loads(str(attributes["langfuse.observation.usage_details"]))
            assert usage["input"] == 1_000
            assert usage["output"] == 50


async def test_the_root_span_holds_the_question_and_its_outcome(
    issuer: DevIssuer, tmp_path: Path
) -> None:
    _, spans = await answered(issuer, tmp_path)
    (root,) = [item for item in spans if item.name == "agent.ask"]
    attributes = root.attributes or {}
    assert attributes["langfuse.trace.name"] == "agent.ask"
    question = json.loads(str(attributes["langfuse.observation.input"]))
    assert question == {"question": "Which payer had the most claims?"}
    assert json.loads(str(attributes["langfuse.observation.output"])) == {"status": "answered"}
    assert "outcome:answered" in tags_of(root)
