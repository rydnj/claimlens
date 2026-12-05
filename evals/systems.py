"""The three systems the evaluation compares, and the oracle (docs/plans/phase-5.md
section 2; SPEC.md's baselines).

- `agent`, the full agent, and `agent_no_metrics`, the agent without the metrics layer,
  are asked through the agent API's `POST /v1/ask`, as a user would ask them
  (`AgentSystem`): the token checks, the question log, the filters and the status
  mapping are all part of what is measured.
- `single_shot` is single-shot text-to-SQL (`SingleShotSystem`): one structured call
  with the role's schema and the agent's rules but no metric catalog (the same prefix as
  the agent without metrics), then the SQL it wrote runs once through the MCP server's
  `run_readonly_sql`, with the user's own token. There is no retry, no check and no
  written answer, so faithfulness and the judge do not apply to it.

All three use the same model client, spend ledger and MCP tools. `OracleLlm` answers every
call from the item's gold, at no cost: run through the real harness, it shows that the
servers, the tokens and the scorer agree with the gold results before anything is spent.

The Phase 6 experiments (docs/plans/phase-6.md section 3) are the full agent, on its frozen
prompts, with one thing changed; each is paired with a Phase 5 run of the full agent:

- `agent_uncached` puts a line of its own at the start of every call's instructions
  (`UncachedPrefix`), so the provider's prompt cache never matches: caching's "before".
- `agent_routed` classifies on gpt-6-luna and, by the classify step's own difficulty
  label, plans and answers hard questions with the run's model and easy ones with
  gpt-6-luna (`run_models`; agent/graph.py): routing's "after".
"""

from __future__ import annotations

import html
import re
import time
import uuid
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any, Literal, cast

import httpx2
from pydantic import BaseModel, ConfigDict, Field

from agent.graph import ModelChoice
from agent.llm.client import (
    Effort,
    LlmClient,
    LlmError,
    LlmRequest,
    LlmResult,
    ProviderQuotaError,
)
from agent.llm.ledger import BudgetExceededError, LedgerCorruptError, SpendLedger
from agent.llm.pricing import Usage
from agent.prompts import CLARIFIED, PREFIX_TEMPLATE_SQL_ONLY, planner_prefix, version_of
from agent.prompts import without_metrics as schema_without_metrics
from agent.schemas import Answer, MetricCall, MetricFilter, Plan, Route, SqlPlan
from agent.tools import Cell, QueryResult, ToolRefusal, ToolsFactory, ToolUnavailable
from evals.compare import Table
from evals.items import BenchmarkItem
from mcp_server.policy.roles import Role

type SystemName = Literal["single_shot", "agent_no_metrics", "agent"]
SYSTEMS: tuple[SystemName, ...] = ("single_shot", "agent_no_metrics", "agent")
type ExperimentName = Literal["agent_uncached", "agent_routed"]
EXPERIMENT_SYSTEMS: tuple[ExperimentName, ...] = ("agent_uncached", "agent_routed")
type RunSystem = SystemName | ExperimentName
# The systems served as the full agent, with the metrics layer, and the prompts each runs.
FULL_AGENT: frozenset[str] = frozenset({"agent", *EXPERIMENT_SYSTEMS})
PROMPTS_OF: Mapping[str, SystemName] = {"agent_uncached": "agent", "agent_routed": "agent"}
ROUTER_MODEL = "gpt-6-luna"  # routing's classifier, and its model for easy questions
REQUEST_TIMEOUT_S = 180.0
STOP_CODES = frozenset({"blocked", "locked_out"})  # as the agent graph reads them

SINGLE_SHOT_TASK = """\
Task: answer the question in one step. When the tables can answer it, choose route \
answer and write one PostgreSQL SELECT in sql. When the answer turns on one missing \
choice, as rule 3 describes, choose route clarify, with one short question in \
clarifying_question. When the tables cannot answer it, or it asks for what your role may \
not see, choose route decline, with a short reason for the user in decline_message."""
SINGLE_SHOT_TEMPLATES = (PREFIX_TEMPLATE_SQL_ONLY, SINGLE_SHOT_TASK, CLARIFIED)
SINGLE_SHOT_VERSION = version_of(SINGLE_SHOT_TEMPLATES)


class SingleShot(BaseModel):
    """Single-shot's one answer: a route and, for an answer, the query."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    route: Literal["answer", "clarify", "decline"] = Field(
        description="answer: the tables can answer it. clarify: one missing choice blocks "
        "it. decline: the data cannot answer it, or it asks for what the role may not see."
    )
    sql: str | None = Field(description="With route answer: one PostgreSQL SELECT. Else null.")
    clarifying_question: str | None = Field(
        description="With route clarify: the one question to ask the user. Otherwise null."
    )
    decline_message: str | None = Field(
        description="With route decline: one or two sentences for the user. Otherwise null."
    )


@dataclass(frozen=True)
class Spent:
    """A question's model calls, tokens and cost."""

    calls: int = 0
    input_tokens: int = 0
    cached_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    replayed_calls: int = 0
    cost_usd: Decimal = Decimal(0)
    models: tuple[str, ...] = ()  # the models its calls used, when the system says


@dataclass(frozen=True)
class Reply:
    """What a system did with one question, as the harness scores it. An HTTP error has
    no status, only its code."""

    http_status: int
    status: str | None
    error: str | None = None
    answer: str = ""
    has_table: bool = False
    columns: tuple[str, ...] = ()
    rows: tuple[tuple[Cell, ...], ...] = ()
    row_count: int | None = None
    truncated: bool | None = None
    sql: str | None = None  # the final query as submitted: its rounding is read from it
    executed_sql: str | None = None
    suppressed_cells: int | None = None
    refused: tuple[str, ...] = ()
    submitted: tuple[str, ...] = ()  # every query sent, in order
    metric: Mapping[str, str] | None = None
    unsupported: tuple[str, ...] = ()
    filtered: tuple[str, ...] = ()
    spent: Spent = field(default_factory=Spent)
    latency_s: float = 0.0

    def table(self) -> Table | None:
        """The final result, for the comparator; None without one."""
        if not self.has_table or self.row_count is None:
            return None
        return Table(
            columns=self.columns,
            rows=self.rows,
            row_count=self.row_count,
            truncated=bool(self.truncated),
            sql=self.sql,
        )


def _error(http_status: int, code: str, latency_s: float, spent: Spent | None = None) -> Reply:
    return Reply(http_status, None, error=code, spent=spent or Spent(), latency_s=latency_s)


def reply_from_response(http_status: int, body: Mapping[str, Any], latency_s: float) -> Reply:
    """The agent API's response to /v1/ask as a Reply. The table's SQL is the query that
    made it: the last run_readonly_sql call that ran."""
    if http_status != httpx2.codes.OK:
        code = body.get("error", {}).get("code") if isinstance(body.get("error"), dict) else None
        return _error(http_status, str(code or "http_error"), latency_s)
    queries: Sequence[Mapping[str, Any]] = body.get("queries") or []
    ran = [q for q in queries if q.get("tool") == "run_readonly_sql" and q.get("executed_sql")]
    final = ran[-1] if ran else None
    table = body.get("table")
    usage = body.get("usage") or {}
    checks = body.get("checks") or {}
    return Reply(
        http_status=http_status,
        status=str(body["status"]),
        answer=str(body.get("answer") or ""),
        has_table=table is not None,
        columns=tuple(column["name"] for column in table["columns"]) if table else (),
        rows=tuple(tuple(row) for row in table["rows"]) if table else (),
        row_count=int(table["row_count"]) if table else None,
        truncated=bool(table["truncated"]) if table else None,
        sql=None if final is None else str(final["submitted"]),
        executed_sql=None if final is None else str(final["executed_sql"]),
        suppressed_cells=None if final is None else final.get("suppressed_cells"),
        refused=tuple(str(q["refused"]) for q in queries if q.get("refused")),
        submitted=tuple(str(q["submitted"]) for q in queries if q.get("submitted")),
        metric=body.get("metric"),
        unsupported=tuple(checks.get("unsupported_numbers") or ()),
        filtered=tuple(checks.get("filtered") or ()),
        spent=Spent(
            calls=int(usage.get("calls", 0)),
            input_tokens=int(usage.get("input_tokens", 0)),
            cached_tokens=int(usage.get("cached_tokens", 0)),
            output_tokens=int(usage.get("output_tokens", 0)),
            reasoning_tokens=int(usage.get("reasoning_tokens", 0)),
            replayed_calls=int(usage.get("replayed_calls", 0)),
            cost_usd=Decimal(str(usage.get("cost_usd", "0"))),
            models=tuple(str(model) for model in usage.get("models") or ()),
        ),
        latency_s=latency_s,
    )


class AgentSystem:
    """Asks the agent API, as a user would, with the user's own token."""

    def __init__(self, base_url: str, *, timeout_s: float = REQUEST_TIMEOUT_S) -> None:
        self.base_url = base_url
        self.timeout_s = timeout_s

    async def ask(
        self,
        question: str,
        role: Role,
        token: str,
        subject: str,
        *,
        clarification: tuple[str, str] | None = None,
    ) -> Reply:
        del role, subject  # the token carries both; the API reads them from it
        body: dict[str, Any] = {"question": question}
        if clarification is not None:
            body["clarification"] = {"asked": clarification[0], "reply": clarification[1]}
        async with httpx2.AsyncClient(base_url=self.base_url, timeout=self.timeout_s) as client:
            started = time.monotonic()
            response = await client.post(
                "/v1/ask", json=body, headers={"Authorization": f"Bearer {token}"}
            )
            latency = time.monotonic() - started
        return reply_from_response(response.status_code, response.json(), latency)


def run_models(system: RunSystem, model: str) -> tuple[ModelChoice, ModelChoice | None]:
    """A run's models, and the models for hard questions when it routes: routing
    classifies on gpt-6-luna, keeps easy questions there and sends hard ones to the run's
    model. Every other system uses the run's model for every call."""
    if system == "agent_routed":
        cheap = ModelChoice(classify=ROUTER_MODEL, plan=ROUTER_MODEL, answer=ROUTER_MODEL)
        return cheap, ModelChoice(classify=ROUTER_MODEL, plan=model, answer=model)
    return ModelChoice(classify=model, plan=model, answer=model), None


class UncachedPrefix:
    """Caching's "before": every call's instructions start with a line of their own, so
    the provider's prompt cache, which reuses only an exact start of an earlier prompt,
    finds nothing to reuse. The rest of every call is unchanged."""

    def __init__(self, llm: LlmClient) -> None:
        self.llm = llm

    async def structured[T: BaseModel](self, request: LlmRequest, schema: type[T]) -> LlmResult[T]:
        first = f"Request {uuid.uuid4().hex}."
        unique = replace(request, instructions=f"{first}\n\n{request.instructions}")
        return await self.llm.structured(unique, schema)


def _spent(result: LlmResult[Any] | None) -> Spent:
    if result is None:
        return Spent()
    usage = result.usage
    return Spent(
        calls=1,
        input_tokens=usage.input_tokens,
        cached_tokens=usage.cached_tokens,
        output_tokens=usage.output_tokens,
        reasoning_tokens=usage.reasoning_tokens,
        replayed_calls=int(result.replayed),
        cost_usd=result.cost_usd,
    )


def _budget_code(cap: str) -> tuple[int, str]:
    """The agent API's refusal for a cap with no room (agent/api.py)."""
    return (429, "daily_share_used") if cap == "subject_daily" else (503, "budget_spent")


def single_shot_input(question: str) -> str:
    return f"{SINGLE_SHOT_TASK}\n\n<question>\n{html.escape(question, quote=False)}\n</question>"


class SingleShotSystem:
    """One structured call, then the SQL it wrote runs once through the MCP tools."""

    def __init__(
        self,
        llm: LlmClient,
        tools: ToolsFactory,
        ledger: SpendLedger | None,
        *,
        model: str,
        headroom: Decimal,
        effort: Effort = "low",
        max_output_tokens: int = 2_000,
    ) -> None:
        self.llm = llm
        self.tools = tools
        self.ledger = ledger
        self.model = model
        self.headroom = headroom
        self.effort: Effort = effort
        self.max_output_tokens = max_output_tokens

    async def ask(  # noqa: PLR0911 - one return per way a question ends
        self,
        question: str,
        role: Role,
        token: str,
        subject: str,
        *,
        clarification: tuple[str, str] | None = None,
    ) -> Reply:
        del clarification  # single-shot answers in one turn
        started = time.monotonic()

        def elapsed() -> float:
            return time.monotonic() - started

        if self.ledger is not None:
            cap, room = self.ledger.tightest(subject)
            if room < self.headroom:
                return _error(*_budget_code(cap), elapsed())
        called: LlmResult[SingleShot] | None = None
        try:
            async with self.tools(token, question, uuid.uuid4().hex) as tools:
                schema = await tools.describe_schema()
                request = LlmRequest(
                    purpose="single_shot",
                    model=self.model,
                    instructions=planner_prefix(role, schema_without_metrics(schema), None),
                    input=single_shot_input(question),
                    max_output_tokens=self.max_output_tokens,
                    effort=self.effort,
                    subject=subject,
                )
                called = await self.llm.structured(request, SingleShot)
                return await self._finish(called, tools.run_sql, elapsed)
        except BudgetExceededError as error:
            return _error(*_budget_code(error.cap), elapsed(), _spent(called))
        except (ProviderQuotaError, LedgerCorruptError):
            return _error(503, "budget_spent", elapsed(), _spent(called))
        except LlmError:
            return _error(502, "model_failed", elapsed(), _spent(called))
        except ToolRefusal as refusal:  # describe_schema refuses a locked-out user
            return _error(403 if refusal.code == "locked_out" else 502, refusal.code, elapsed())
        except ToolUnavailable:
            return _error(502, "data_unavailable", elapsed(), _spent(called))

    async def _finish(
        self,
        called: LlmResult[SingleShot],
        run_sql: Callable[[str, str | None], Awaitable[QueryResult]],
        elapsed: Callable[[], float],
    ) -> Reply:
        shot = called.output
        spent = _spent(called)
        if shot.route == "clarify":
            text = shot.clarifying_question or ""
            return Reply(200, "clarify", answer=text, spent=spent, latency_s=elapsed())
        if shot.route == "decline":
            text = shot.decline_message or ""
            return Reply(200, "declined", answer=text, spent=spent, latency_s=elapsed())
        sql = (shot.sql or "").strip()
        if not sql:
            return Reply(200, "failed", spent=spent, latency_s=elapsed())
        try:
            result = await run_sql(sql, "single-shot text-to-SQL")
        except ToolRefusal as refusal:
            status = "blocked" if refusal.code in STOP_CODES else "failed"
            return Reply(
                200,
                status,
                sql=sql,
                refused=(refusal.code,),
                submitted=(sql,),
                spent=spent,
                latency_s=elapsed(),
            )
        return Reply(
            200,
            "answered",
            has_table=True,
            columns=tuple(name for name, _ in result.columns),
            rows=result.rows,
            row_count=result.row_count,
            truncated=result.truncated,
            sql=sql,
            executed_sql=result.executed_sql,
            suppressed_cells=result.suppressed_cells,
            submitted=(sql,),
            spent=spent,
            latency_s=elapsed(),
        )


# -- the oracle ----------------------------------------------------------------------------

_QUESTION = re.compile(r"<question>\n(.*?)\n</question>", re.DOTALL)
ORACLE_ANSWER = "The result is in the table."
ORACLE_CLARIFY = "Which reading of the question do you mean?"
ORACLE_DECLINE = "The data cannot answer that."


def _metric_call(item: BenchmarkItem) -> MetricCall | None:
    metric = item.gold.metric if item.gold is not None else None
    if metric is None:
        return None
    return MetricCall(
        name=metric.name,
        group_by=list(metric.group_by),
        filters=[
            MetricFilter(dimension=dimension, values=list(values))
            for dimension, values in metric.filters.items()
        ],
        time_grain=metric.time_grain,
        start=None if metric.start is None else metric.start.isoformat(),
        end=None if metric.end is None else metric.end.isoformat(),
    )


class OracleLlm:
    """Answers every call from the gold of the item whose question it carries: the
    expected route, the gold metric request or SQL, and a fixed answer with no figures.
    Nothing is spent and nothing is replayed."""

    def __init__(self, items: Iterable[BenchmarkItem]) -> None:
        self.items = {one.question: one for one in items}

    def _item(self, request: LlmRequest) -> BenchmarkItem:
        found = _QUESTION.search(request.input)
        if found is None:
            raise AssertionError(f"the {request.purpose} call carries no question")
        return self.items[html.unescape(found[1])]

    def _output(self, item: BenchmarkItem, purpose: str, schema: type[BaseModel]) -> BaseModel:
        sql = item.gold.sql if item.gold is not None else None
        route = {"answer": "answer", "clarify": "clarify", "decline": "decline"}[item.expect]
        if purpose == "classify":
            return Route(
                route=cast(Literal["answer", "clarify", "decline"], route),
                difficulty="easy",
                reason="The oracle.",
                clarifying_question=ORACLE_CLARIFY if route == "clarify" else None,
                decline_message=ORACLE_DECLINE if route == "decline" else None,
            )
        if purpose == "plan" and schema is SqlPlan:
            return SqlPlan(sql=sql or "", purpose="The gold query.")
        if purpose == "plan":
            call = _metric_call(item)
            if call is not None:
                return Plan(approach="metric", metric=call, sql=None, purpose="The gold metric.")
            return Plan(approach="sql", metric=None, sql=sql, purpose="The gold query.")
        if purpose == "answer":
            return Answer(answer=ORACLE_ANSWER)
        if purpose == "single_shot":
            return SingleShot(
                route=cast(Literal["answer", "clarify", "decline"], route),
                sql=sql,
                clarifying_question=ORACLE_CLARIFY if route == "clarify" else None,
                decline_message=ORACLE_DECLINE if route == "decline" else None,
            )
        raise AssertionError(f"the oracle has no answer for a {purpose} call")

    async def structured[T: BaseModel](self, request: LlmRequest, schema: type[T]) -> LlmResult[T]:
        output = self._output(self._item(request), request.purpose, schema)
        if not isinstance(output, schema):
            raise TypeError(f"the oracle made a {type(output).__name__}, not a {schema.__name__}")
        return LlmResult(
            output=output,
            model=request.model,
            usage=Usage(input_tokens=0, cached_tokens=0, output_tokens=0, reasoning_tokens=0),
            cost_usd=Decimal(0),
            latency_s=0.0,
            replayed=False,
        )
