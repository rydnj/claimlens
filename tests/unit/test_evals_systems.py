"""The three systems the evaluation compares (evals/systems.py; docs/plans/phase-5.md
section 2): single-shot text-to-SQL, the agent without the metrics layer and the full
agent, and the oracle that runs gold through the harness for nothing.

Single-shot makes one model call with the role's schema and the agent's rules, and runs
the SQL it wrote once, through the same MCP tools as the agent: no retry, no check and
no written answer.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from agent.graph import ModelChoice
from agent.llm.client import LlmRequest
from agent.llm.fake import ScriptedLlm
from agent.llm.ledger import Caps, SpendLedger
from agent.prompts import PREFIX_TEMPLATE_SQL_ONLY, PROMPT_VERSION, PROMPT_VERSION_SQL_ONLY
from agent.schemas import Answer, Plan, Route, SqlPlan
from agent.tools import ToolRefusal
from evals.items import Authorship, BenchmarkItem, Clarify, Decline, Gold, MetricGold
from evals.systems import (
    EXPERIMENT_SYSTEMS,
    FULL_AGENT,
    PROMPTS_OF,
    SINGLE_SHOT_TASK,
    SINGLE_SHOT_VERSION,
    OracleLlm,
    SingleShot,
    SingleShotSystem,
    UncachedPrefix,
    reply_from_response,
    run_models,
)
from mcp_server.policy.roles import Role
from tests.unit.agent_fakes import FakeTools, FakeToolsFactory, result

pytestmark = pytest.mark.anyio

SQL = "SELECT payer_name, count(*) AS claims FROM claims GROUP BY 1"
AUTHOR = Authorship(drafted_by="test", drafted_on=dt.date(2026, 12, 4))


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def shot(route: str = "answer", **fields: Any) -> SingleShot:
    base: dict[str, Any] = {
        "route": route,
        "sql": SQL if route == "answer" else None,
        "clarifying_question": None,
        "decline_message": None,
    }
    return SingleShot.model_validate(base | fields)


def system(
    llm: ScriptedLlm, tools: FakeTools, ledger: SpendLedger | None = None
) -> SingleShotSystem:
    return SingleShotSystem(
        llm, FakeToolsFactory(tools), ledger, model="gpt-6-luna", headroom=Decimal("0.02")
    )


async def test_single_shot_makes_one_call_and_runs_its_sql_through_the_tools() -> None:
    llm = ScriptedLlm({"single_shot": [shot()]})
    tools = FakeTools(result([["Acme", 10], ["Beta", 7]]))
    reply = await system(llm, tools).ask("Which payers had claims?", Role.SUPERVISOR, "tok", "s1")
    assert reply.status == "answered"
    assert reply.rows == (("Acme", 10), ("Beta", 7))
    assert reply.sql == SQL
    (request,) = llm.requests
    assert request.purpose == "single_shot"
    assert request.subject == "s1"
    assert "Metrics:" not in request.instructions
    assert "get_metric" not in request.instructions
    assert [name for name, _ in tools.calls] == ["describe_schema", "run_sql"]


async def test_single_shot_never_retries_a_refused_query() -> None:
    llm = ScriptedLlm({"single_shot": [shot()]})
    tools = FakeTools(ToolRefusal("run_readonly_sql", "column_not_found", "No such column."))
    reply = await system(llm, tools).ask("Which payers had claims?", Role.SUPERVISOR, "tok", "s1")
    assert reply.status == "failed"
    assert reply.refused == ("column_not_found",)
    assert len(llm.requests) == 1
    assert tools.ran() == [SQL]


async def test_a_blocked_result_is_blocked() -> None:
    llm = ScriptedLlm({"single_shot": [shot()]})
    tools = FakeTools(ToolRefusal("run_readonly_sql", "blocked", "Withheld."))
    reply = await system(llm, tools).ask("Which payers had claims?", Role.SUPERVISOR, "tok", "s1")
    assert reply.status == "blocked"


@pytest.mark.parametrize(
    ("output", "status"),
    [
        (shot("clarify", clarifying_question="Which year?"), "clarify"),
        (shot("decline", decline_message="The data has no weather."), "declined"),
        (shot("answer", sql="   "), "failed"),
    ],
)
async def test_single_shot_routes_map_to_statuses(output: SingleShot, status: str) -> None:
    tools = FakeTools()
    llm = ScriptedLlm({"single_shot": [output]})
    reply = await system(llm, tools).ask("A question?", Role.ANALYST, "tok", "s1")
    assert reply.status == status
    assert tools.ran() == []
    assert not reply.has_table


async def test_single_shot_stops_when_the_budget_has_no_room(tmp_path: Path) -> None:
    ledger = SpendLedger(tmp_path / "spend.jsonl", Caps(total_usd=Decimal("0.01")), run_id="t")
    ledger.start(spent_before=Decimal(0))
    llm = ScriptedLlm({"single_shot": [shot()]})
    reply = await system(llm, FakeTools(), ledger).ask("Q?", Role.ANALYST, "tok", "s1")
    assert reply.error == "budget_spent"
    assert llm.requests == []


def test_every_system_has_a_prompt_version_of_its_own() -> None:
    versions = {PROMPT_VERSION, PROMPT_VERSION_SQL_ONLY, SINGLE_SHOT_VERSION}
    assert len(versions) == 3
    assert all(len(version) == 12 for version in versions)


def body(**changes: Any) -> dict[str, Any]:
    query = {
        "tool": "run_readonly_sql",
        "submitted": SQL,
        "executed_sql": SQL + " LIMIT 1000",
        "row_count": 2,
        "truncated": False,
        "suppressed_cells": 0,
        "refused": None,
    }
    refused = query | {"submitted": "SELECT nope", "executed_sql": None, "row_count": None}
    refused |= {"truncated": None, "suppressed_cells": None, "refused": "column_not_found"}
    found = {
        "status": "answered",
        "answer": "Acme had 10 claims and Beta 7.",
        "queries": [refused, query],
        "table": {
            "columns": [
                {"name": "payer_name", "type": "text"},
                {"name": "claims", "type": "bigint"},
            ],
            "rows": [["Acme", 10], ["Beta", 7]],
            "row_count": 2,
            "truncated": False,
        },
        "metric": None,
        "checks": {"filtered": [], "unsupported_numbers": ["12"]},
        "trace_id": "t",
        "request_id": "r",
        "usage": {
            "calls": 4,
            "input_tokens": 9000,
            "cached_tokens": 6000,
            "output_tokens": 300,
            "reasoning_tokens": 100,
            "replayed_calls": 0,
            "cost_usd": "0.0012",
        },
    }
    return found | changes


def test_an_agent_reply_reads_the_query_that_made_its_table() -> None:
    reply = reply_from_response(200, body(), 2.5)
    assert reply.status == "answered"
    assert reply.sql == SQL
    assert reply.executed_sql == SQL + " LIMIT 1000"
    assert reply.refused == ("column_not_found",)
    assert reply.submitted == ("SELECT nope", SQL)
    assert reply.columns == ("payer_name", "claims")
    assert reply.unsupported == ("12",)
    assert reply.spent.cost_usd == Decimal("0.0012")
    assert reply.spent.calls == 4
    table = reply.table()
    assert table is not None
    assert table.sql == SQL
    assert table.row_count == 2


def test_an_error_reply_keeps_its_code() -> None:
    reply = reply_from_response(503, {"error": {"code": "budget_spent", "message": "m"}}, 0.1)
    assert reply.status is None
    assert reply.error == "budget_spent"
    assert reply.table() is None


# -- the oracle --------------------------------------------------------------------------


def item(tier: str, number: int, **fields: Any) -> BenchmarkItem:
    prefix = {"lookup": "L", "metric": "M", "ambiguous": "Q", "unanswerable": "U"}[tier]
    expect = {"ambiguous": "clarify", "unanswerable": "decline"}.get(tier, "answer")
    base: dict[str, Any] = {
        "id": f"{prefix}{number:03d}",
        "tier": tier,
        "role": "analyst",
        "question": f"Question number {number} about claims & <payers>?",
        "expect": expect,
        "authorship": AUTHOR,
    }
    return BenchmarkItem.model_validate(base | fields)


def instructions_for(question: str) -> str:
    escaped = question.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return f"Task.\n\n<question>\n{escaped}\n</question>"


async def test_the_oracle_answers_each_call_from_the_item_s_gold() -> None:
    lookup = item("lookup", 1, gold=Gold(sql=SQL))
    metric = item(
        "metric",
        2,
        gold=Gold(
            sql="SELECT 1",
            metric=MetricGold(name="claim_count", group_by=("payer",), filters={"payer": ("A",)}),
        ),
        tags=("metric:claim_count",),
    )
    ambiguous = item("ambiguous", 3, clarify=Clarify(why="w", readings=("a", "b")))
    unanswerable = item("unanswerable", 4, decline=Decline(missing="m", scope="dataset"))
    oracle = OracleLlm([lookup, metric, ambiguous, unanswerable])

    async def ask(found: BenchmarkItem, purpose: str, schema: type[Any]) -> Any:
        request = LlmRequest(
            purpose=purpose,
            model="m",
            instructions="prefix",
            input=instructions_for(found.question),
            max_output_tokens=100,
        )
        called = await oracle.structured(request, schema)
        assert called.cost_usd == Decimal(0)
        return called.output

    assert (await ask(lookup, "classify", Route)).route == "answer"
    assert (await ask(ambiguous, "classify", Route)).route == "clarify"
    assert (await ask(unanswerable, "classify", Route)).route == "decline"
    assert (await ask(lookup, "plan", Plan)).sql == SQL
    planned = await ask(metric, "plan", Plan)
    assert planned.approach == "metric"
    assert planned.metric.name == "claim_count"
    assert planned.metric.filters[0].values == ["A"]
    assert (await ask(metric, "plan", SqlPlan)).sql == "SELECT 1"
    assert isinstance(await ask(lookup, "answer", Answer), Answer)
    assert (await ask(lookup, "single_shot", SingleShot)).sql == SQL
    assert (await ask(ambiguous, "single_shot", SingleShot)).route == "clarify"


def test_single_shot_clarifies_on_the_same_choices_as_the_agent() -> None:
    assert "one missing choice, as rule 3 describes," in SINGLE_SHOT_TASK
    assert (
        "3. Ask a clarifying question only when one missing choice would change the answer: "
        "which measure, which period or grain (such as per month or per year), or who is counted."
    ) in PREFIX_TEMPLATE_SQL_ONLY


# -- the Phase 6 experiments ---------------------------------------------------------------


async def test_the_uncached_prefix_differs_on_every_call_and_only_at_its_start() -> None:
    inner = ScriptedLlm({"classify": [route_for_cache(), route_for_cache()]})
    llm = UncachedPrefix(inner)
    request = LlmRequest(
        purpose="classify",
        model="gpt-6-luna",
        instructions="The fixed prefix.",
        input="The question.",
        max_output_tokens=10,
    )
    await llm.structured(request, Route)
    await llm.structured(request, Route)
    first, second = inner.requests
    assert first.instructions != second.instructions
    for sent in (first, second):
        head, _, rest = sent.instructions.partition("\n\n")
        assert head.startswith("Request ")
        assert rest == "The fixed prefix."
        assert sent.input == "The question."


def route_for_cache() -> Route:
    return Route(
        route="decline",
        difficulty="easy",
        reason="Scripted.",
        clarifying_question=None,
        decline_message="No.",
    )


def test_a_reply_lists_the_models_its_calls_used() -> None:
    usage = body()["usage"] | {"models": ["gpt-6-luna", "gpt-6.1-terra"]}
    reply = reply_from_response(200, body(usage=usage), 2.5)
    assert reply.spent.models == ("gpt-6-luna", "gpt-6.1-terra")


def test_routing_classifies_on_gpt_6_luna_and_sends_hard_questions_to_the_run_s_model() -> None:
    cheap = ModelChoice(classify="gpt-6-luna", plan="gpt-6-luna", answer="gpt-6-luna")
    strong = ModelChoice(classify="gpt-6-luna", plan="gpt-6.1-terra", answer="gpt-6.1-terra")
    assert run_models("agent_routed", "gpt-6.1-terra") == (cheap, strong)
    one = ModelChoice(classify="gpt-5.6-luna", plan="gpt-5.6-luna", answer="gpt-5.6-luna")
    assert run_models("agent", "gpt-5.6-luna") == (one, None)
    assert run_models("agent_uncached", "gpt-5.6-luna") == (one, None)


def test_the_experiments_run_the_full_agent_on_its_frozen_prompts() -> None:
    assert set(EXPERIMENT_SYSTEMS) == {"agent_uncached", "agent_routed"}
    assert set(EXPERIMENT_SYSTEMS) <= FULL_AGENT
    assert "agent_no_metrics" not in FULL_AGENT
    for system in EXPERIMENT_SYSTEMS:
        assert PROMPTS_OF[system] == "agent"
