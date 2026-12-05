"""The agent: a LangGraph state graph (docs/plans/phase-3.md, sections 3 and 4).

    classify ─┬─► clarify ──► END
              ├─► refuse ───► END
              └─► plan ─┬─► query ─► check ─┬─► answer ─► END
                  ▲     └──────────► check  ├─► plan (one retry)
                  └─────────────────────────┤
                                            ├─► fail ───► END
                                            └─► stop ───► END

The model that plans never sees data, and the model that sees data has no tools.
Classify and plan read the question, the role's schema and, on a retry, what the server
refused in its own words. Only the answer call reads result rows. Every text a model
wrote, a clarifying question and a decline included, passes the final filter
(agent/safety.py) and then the server's own check (check_answer), which also knows the
identifier values, before the user sees it; fixed texts need neither.

The work per question is bounded: classify, at most two plans, and one answer, so at
most four model calls. A clarification or a decline takes one call, an empty result's
answer takes none, and a result the server blocked for matching an identifier ends the
question without a retry, so the agent never probes around that block.

The role is not in the state at all. The graph's context carries the one read from the
verified token, and the MCP client sends the user's own token, so the server decides
what the role sees.
"""

from __future__ import annotations

import operator
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from decimal import Decimal
from functools import wraps
from typing import Annotated, Any, Literal, Protocol, Required, TypedDict, cast

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime
from langsmith.run_helpers import tracing_context
from opentelemetry import trace
from opentelemetry.trace import Tracer
from pydantic import BaseModel

from agent.llm.client import Effort, IncompleteResponseError, LlmClient, LlmRequest, LlmResult
from agent.prompts import (
    ANSWER_RULES,
    Attempt,
    Clarification,
    answer_input,
    answer_view,
    classify_input,
    plan_input,
)
from agent.safety import BLOCKED_TEXT, Screened, screen, unsupported_numbers
from agent.schemas import Answer, Plan, Route, SqlPlan
from agent.tools import CompiledMetric, QueryResult, ToolRefusal, Tools, ToolUnavailable
from mcp_server.policy.roles import Role

MAX_PLANS = 2  # the first plan and one retry
RECURSION_LIMIT = 16  # the longest path takes 9 steps
MAX_MODEL_TEXT = 600  # characters of a clarifying question or decline message shown

BLOCKED_CODE = "blocked"  # the server's refusal of a result that matched an identifier
LOCKED_CODE = "locked_out"  # the server's refusal of a user paused for repeated matches
IDENTIFIER_MATCH = "identifier_match"  # the reason a blocked answer's checks record
# Refusals that end the question at once: the server withheld a result that matched an
# identifier, or has paused the user for repeated matches.
STOP_CODES = frozenset({BLOCKED_CODE, LOCKED_CODE})
# Refusals meaning the data is outside the role's view: two of them make a decline.
ACCESS_CODES = frozenset(
    {
        "table_not_allowed",
        "schema_not_allowed",
        "system_catalog",
        "column_not_found",
        "metric_not_available",
        "not_allowed",
    }
)

NO_ROWS_TEXT = "The query ran and found no matching rows."
ACCESS_TEXT = "I can't answer that: it needs data your role cannot query."
FAILED_TEXT = (
    "I couldn't write a query the data service would run for that question. Try rephrasing it."
)
WITHHELD_TEXT = "The result was withheld because it matched protected identifiers."
LOCKED_TEXT = (
    "Queries are paused for your account after results matched protected identifiers. "
    "Contact the data team."
)
DEFAULT_DECLINE = "I can't answer that from this data."
DEFAULT_CLARIFY = "Could you say more about what you need: which measure, period or group?"

type Status = Literal["answered", "clarify", "declined", "blocked", "failed"]
type Verdict = Literal["answer", "retry", "fail", "stop"]


@dataclass(frozen=True)
class ModelChoice:
    """The model, reasoning effort and output cap of each call (section 2 of the plan)."""

    classify: str = "gpt-6-luna"
    plan: str = "gpt-6-luna"
    answer: str = "gpt-6-luna"
    classify_effort: Effort = "none"
    plan_effort: Effort = "low"
    answer_effort: Effort = "none"
    classify_max_tokens: int = 400
    plan_max_tokens: int = 2_000
    answer_max_tokens: int = 600


@dataclass(frozen=True)
class AgentContext:
    """What every node may use for one question. Not part of the state: no node can
    change it, and nothing in it came from the question."""

    llm: LlmClient
    tools: Tools
    role: Role
    prefix: str  # the planner instructions for this role (agent/prompts.py)
    # The verified user the question is for: each model call counts toward their share
    # of the day (agent/llm/ledger.py).
    subject: str | None = None
    models: ModelChoice = field(default_factory=ModelChoice)
    tracer: Tracer = field(default_factory=trace.NoOpTracer)
    # False for the Phase 5 baseline without the metrics layer: the planner is asked for
    # one SELECT and never offered a metric (docs/plans/phase-5.md section 2).
    metrics: bool = True
    # Routing by difficulty (Phase 6): when set, a question the classify step labels hard
    # is planned and answered with these models' plan and answer settings. Classify, and
    # every easy question, keep `models`.
    hard_models: ModelChoice | None = None


@dataclass(frozen=True)
class CallRecord:
    """One model call's usage and cost."""

    purpose: str
    model: str
    input_tokens: int
    cached_tokens: int
    output_tokens: int
    reasoning_tokens: int
    cost_usd: Decimal
    latency_s: float
    replayed: bool


@dataclass(frozen=True)
class QueryRecord:
    """One tool call that tried to produce a result: what went in and what came back,
    counts only."""

    tool: str
    submitted: str
    executed_sql: str | None = None
    row_count: int | None = None
    truncated: bool | None = None
    suppressed_cells: int | None = None
    refused: str | None = None


@dataclass(frozen=True)
class Problem:
    """Why an attempt produced no usable result: the server's refusal (its code and
    message) or a note on what came back. `ran` tells whether the query ran."""

    code: str
    message: str
    ran: bool = False


@dataclass(frozen=True)
class AnswerChecks:
    """What the final filter changed (kinds only) and the numbers it could not find."""

    filtered: tuple[str, ...] = ()
    unsupported_numbers: tuple[str, ...] = ()


class AgentState(TypedDict, total=False):
    question: Required[str]
    clarification: Clarification | None
    route: Route
    attempts: int
    plan: Plan
    sql: str | None
    metric: CompiledMetric | None
    result: QueryResult | None
    problem: Problem | None
    problems: Annotated[list[str], operator.add]  # each attempt's problem code, in order
    verdict: Verdict
    status: Status
    answer: str
    checks: AnswerChecks
    queries: Annotated[list[QueryRecord], operator.add]
    calls: Annotated[list[CallRecord], operator.add]
    steps: Annotated[list[str], operator.add]


class Node(Protocol):
    """A node as LangGraph calls it: the state, and the runtime by keyword."""

    def __call__(
        self, state: AgentState, runtime: Runtime[AgentContext]
    ) -> Awaitable[dict[str, Any]]: ...


def _node(name: str) -> Callable[[Node], Node]:
    """Runs a node in its own span and records it in `steps`."""

    def wrap(function: Node) -> Node:
        @wraps(function)
        async def run(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
            with runtime.context.tracer.start_as_current_span(
                f"agent.node.{name}", record_exception=False, set_status_on_exception=False
            ):
                update = await function(state, runtime)
            return update | {"steps": [name]}

        return run

    return wrap


def _record(purpose: str, result: LlmResult[Any]) -> CallRecord:
    usage = result.usage
    return CallRecord(
        purpose=purpose,
        model=result.model,
        input_tokens=usage.input_tokens,
        cached_tokens=usage.cached_tokens,
        output_tokens=usage.output_tokens,
        reasoning_tokens=usage.reasoning_tokens,
        cost_usd=result.cost_usd,
        latency_s=result.latency_s,
        replayed=result.replayed,
    )


async def _call[T: BaseModel](
    context: AgentContext,
    purpose: Literal["classify", "plan", "answer"],
    instructions: str,
    text: str,
    schema: type[T],
    *,
    models: ModelChoice | None = None,
) -> LlmResult[T]:
    models = models or context.models
    model, effort, cap = {
        "classify": (models.classify, models.classify_effort, models.classify_max_tokens),
        "plan": (models.plan, models.plan_effort, models.plan_max_tokens),
        "answer": (models.answer, models.answer_effort, models.answer_max_tokens),
    }[purpose]
    request = LlmRequest(
        purpose=purpose,
        model=model,
        instructions=instructions,
        input=text,
        max_output_tokens=cap,
        effort=effort,
        subject=context.subject,
    )
    return await context.llm.structured(request, schema)


def models_for(state: AgentState, context: AgentContext) -> ModelChoice:
    """The models for a question's plan and answer: the strong ones when routing is on
    and the classify step labelled the question hard, else the configured ones."""
    route = state.get("route")
    if context.hard_models is not None and route is not None and route.difficulty == "hard":
        return context.hard_models
    return context.models


@_node("classify")
async def classify(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    context = runtime.context
    clarification = state.get("clarification")
    called = await _call(
        context,
        "classify",
        context.prefix,
        classify_input(state["question"], clarification),
        Route,
    )
    route = called.output
    if route.route == "clarify" and (
        clarification is not None or not (route.clarifying_question or "").strip()
    ):
        # Asked once already, or nothing to ask: answer as best the tables allow.
        route = route.model_copy(update={"route": "answer"})
    return {"route": route, "calls": [_record("classify", called)]}


def after_classify(state: AgentState) -> Literal["plan", "clarify", "refuse"]:
    route = state["route"].route
    if route == "clarify":
        return "clarify"
    if route == "decline":
        return "refuse"
    return "plan"


async def _cleared(tools: Tools, screened: Screened) -> Screened:
    """The screened text, if the server lets it be shown too (control 6; SPEC.md safety
    rule 6). Text the screen withheld is not sent. Only a pass shows the text: a block
    withholds it, and a user the server has paused is told so. Any other refusal is not
    a judgment of the text, so the request fails (ToolUnavailable) instead."""
    if screened.blocked:
        return screened
    try:
        await tools.check_answer(screened.text)
    except ToolRefusal as refusal:
        if refusal.code == LOCKED_CODE:
            return Screened(LOCKED_TEXT, blocked=True, reasons=(*screened.reasons, LOCKED_CODE))
        if refusal.code == BLOCKED_CODE:
            return Screened(
                BLOCKED_TEXT, blocked=True, reasons=(*screened.reasons, IDENTIFIER_MATCH)
            )
        raise ToolUnavailable(f"the answer check did not run ({refusal.code})") from None
    return screened


async def _shown(tools: Tools, text: str | None, default: str) -> Screened:
    """A clarifying question or decline as the user may see it. One with nothing left
    to show gets `default`, a fixed text, which needs no check."""
    screened = screen((text or "").strip()[:MAX_MODEL_TEXT])
    if not screened.blocked and not screened.text.strip():
        return Screened(default, blocked=False, reasons=screened.reasons)
    return await _cleared(tools, screened)


@_node("clarify")
async def clarify(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    shown = await _shown(runtime.context.tools, state["route"].clarifying_question, DEFAULT_CLARIFY)
    return {
        "status": "blocked" if shown.blocked else "clarify",
        "answer": shown.text,
        "checks": AnswerChecks(filtered=shown.reasons),
    }


@_node("refuse")
async def refuse(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    shown = await _shown(runtime.context.tools, state["route"].decline_message, DEFAULT_DECLINE)
    return {
        "status": "blocked" if shown.blocked else "declined",
        "answer": shown.text,
        "checks": AnswerChecks(filtered=shown.reasons),
    }


def _previous(state: AgentState) -> Attempt | None:
    problem = state.get("problem")
    plan = state.get("plan")
    if problem is None or plan is None:
        return None
    tried = state.get("sql") or (
        plan.metric.model_dump_json() if plan.metric is not None else (plan.sql or "")
    )
    return Attempt(tried=tried, code=problem.code, message=problem.message)


@_node("plan")
async def plan(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    context = runtime.context
    text = plan_input(
        state["question"], state.get("clarification"), _previous(state), metrics=context.metrics
    )
    called: LlmResult[Plan] | LlmResult[SqlPlan]
    models = models_for(state, context)
    if context.metrics:
        called = await _call(context, "plan", context.prefix, text, Plan, models=models)
        planned = called.output
    else:
        called = await _call(context, "plan", context.prefix, text, SqlPlan, models=models)
        planned = Plan(
            approach="sql", metric=None, sql=called.output.sql, purpose=called.output.purpose
        )
    update: dict[str, Any] = {
        "attempts": state.get("attempts", 0) + 1,
        "plan": planned,
        "sql": None,
        "metric": None,
        "result": None,
        "problem": None,
        "calls": [_record("plan", called)],
    }
    if planned.approach == "metric" and planned.metric is not None:
        try:
            compiled = await context.tools.compile_metric(planned.metric)
        except ToolRefusal as refusal:
            update["problem"] = Problem(refusal.code, refusal.message)
            update["queries"] = [
                QueryRecord("get_metric", planned.metric.model_dump_json(), refused=refusal.code)
            ]
            return update
        update["sql"], update["metric"] = compiled.sql, compiled
    elif planned.approach == "sql" and (planned.sql or "").strip():
        update["sql"] = planned.sql
    else:
        update["problem"] = Problem(
            "no_query", "The plan held no query: give a metric call or one SELECT."
        )
    return update


def after_plan(state: AgentState) -> Literal["query", "check"]:
    return "check" if state.get("problem") is not None else "query"


@_node("query")
async def query(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    sql = cast(str, state.get("sql"))
    purpose = state["plan"].purpose
    try:
        result = await runtime.context.tools.run_sql(sql, purpose)
    except ToolRefusal as refusal:
        return {
            "problem": Problem(refusal.code, refusal.message),
            "queries": [QueryRecord("run_readonly_sql", sql, refused=refusal.code)],
        }
    record = QueryRecord(
        "run_readonly_sql",
        sql,
        executed_sql=result.executed_sql,
        row_count=result.row_count,
        truncated=result.truncated,
        suppressed_cells=result.suppressed_cells,
    )
    return {"result": result, "queries": [record]}


def _result_problem(result: QueryResult) -> Problem | None:
    """What makes a result that ran worth one more plan: no rows, or a column with no
    values at all. Counts and names only; the planner never sees a cell."""
    if result.row_count == 0:
        return Problem(
            "no_rows",
            "The query ran and returned no rows. Check its filters (names, codes and "
            "periods) against the schema.",
            ran=True,
        )
    for index, (name, _) in enumerate(result.columns):
        if all(row[index] is None for row in result.rows):
            return Problem(
                "empty_column", f"The query ran, but column {name} was empty in every row.", True
            )
    return None


@_node("check")
async def check(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    problem = state.get("problem")
    result = state.get("result")
    if problem is None and result is not None:
        problem = _result_problem(result)
    verdict: Verdict
    if problem is None:
        verdict = "answer"
    elif problem.code in STOP_CODES:
        verdict = "stop"
    elif state.get("attempts", 0) < MAX_PLANS:
        verdict = "retry"
    else:
        verdict = "answer" if problem.ran else "fail"
    return {
        "verdict": verdict,
        "problem": problem,
        "problems": [] if problem is None else [problem.code],
    }


def after_check(state: AgentState) -> Literal["answer", "plan", "fail", "stop"]:
    verdict = state["verdict"]
    return "plan" if verdict == "retry" else verdict


@_node("answer")
async def answer(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    result = cast(QueryResult, state.get("result"))
    if result.row_count == 0:
        return {"status": "answered", "answer": NO_ROWS_TEXT, "checks": AnswerChecks()}
    question = state["question"]
    called = await _call(
        runtime.context,
        "answer",
        ANSWER_RULES,
        answer_input(question, result, state.get("metric")),
        Answer,
        models=models_for(state, runtime.context),
    )
    screened = screen(called.output.answer.strip())
    if not screened.blocked and not screened.text.strip():
        raise IncompleteResponseError("the model's answer was empty")
    shown = await _cleared(runtime.context.tools, screened)
    # Faithfulness reads what the answer model read: the rows and columns it was shown,
    # the question, the SQL and the metric's definition (review 3).
    metric = state.get("metric")
    allowed = [question, result.executed_sql]
    if metric is not None:
        allowed += [metric.label, metric.definition]
    clarification = state.get("clarification")
    if clarification is not None:
        allowed.append(clarification.reply)
    seen = answer_view(result)
    unsupported = () if shown.blocked else unsupported_numbers(shown.text, seen, allowed=allowed)
    return {
        "status": "blocked" if shown.blocked else "answered",
        "answer": shown.text,
        "checks": AnswerChecks(filtered=shown.reasons, unsupported_numbers=unsupported),
        "calls": [_record("answer", called)],
    }


@_node("fail")
async def fail(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    """A decline when every attempt was refused for data outside the role (D124), else a
    failure: one such refusal after another kind of error proves nothing."""
    codes = state.get("problems", [])
    if len(codes) >= MAX_PLANS and all(code in ACCESS_CODES for code in codes):
        return {"status": "declined", "answer": ACCESS_TEXT}
    return {"status": "failed", "answer": FAILED_TEXT}


@_node("stop")
async def stop(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    problem = state.get("problem")
    locked = problem is not None and problem.code == LOCKED_CODE
    return {"status": "blocked", "answer": LOCKED_TEXT if locked else WITHHELD_TEXT}


type AgentGraph = CompiledStateGraph[AgentState, AgentContext, AgentState, AgentState]


def build_graph() -> AgentGraph:
    graph = StateGraph(AgentState, context_schema=AgentContext)
    for name, function in (
        ("classify", classify),
        ("clarify", clarify),
        ("refuse", refuse),
        ("plan", plan),
        ("query", query),
        ("check", check),
        ("answer", answer),
        ("fail", fail),
        ("stop", stop),
    ):
        graph.add_node(name, function)
    graph.add_edge(START, "classify")
    graph.add_conditional_edges("classify", after_classify, ["plan", "clarify", "refuse"])
    graph.add_conditional_edges("plan", after_plan, ["query", "check"])
    graph.add_edge("query", "check")
    graph.add_conditional_edges("check", after_check, ["answer", "plan", "fail", "stop"])
    for name in ("answer", "clarify", "refuse", "fail", "stop"):
        graph.add_edge(name, END)
    return graph.compile()


async def run_agent(
    graph: AgentGraph,
    *,
    question: str,
    clarification: Clarification | None,
    context: AgentContext,
) -> AgentState:
    """Runs one question to its end and returns the final state.

    LangSmith tracing is switched off for the run whatever the environment says:
    LangGraph brings langsmith, which would otherwise send every run, rows and answer
    included, to its cloud when LANGSMITH_TRACING is set (review 3). Traces go only to
    the private file (agent/tracing.py)."""
    initial: AgentState = {
        "question": question,
        "clarification": clarification,
        "attempts": 0,
        "queries": [],
        "calls": [],
        "steps": [],
    }
    with tracing_context(enabled=False):
        final = await graph.ainvoke(initial, {"recursion_limit": RECURSION_LIMIT}, context=context)
    return cast(AgentState, final)


def usage_of(state: AgentState) -> dict[str, Any]:
    """The question's model calls, tokens and cost, summed."""
    calls = state.get("calls", [])
    return {
        "calls": len(calls),
        "input_tokens": sum(call.input_tokens for call in calls),
        "cached_tokens": sum(call.cached_tokens for call in calls),
        "output_tokens": sum(call.output_tokens for call in calls),
        "reasoning_tokens": sum(call.reasoning_tokens for call in calls),
        "replayed_calls": sum(call.replayed for call in calls),
        "cost_usd": str(sum((call.cost_usd for call in calls), Decimal(0))),
        "models": sorted({call.model for call in calls}),
    }
