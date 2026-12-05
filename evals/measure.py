"""One evaluation run, for real (docs/plans/phase-5.md section 3; docs/EVALUATION.md).

    uv run python -m evals measure --system agent --model gpt-6-luna --part dev --max-usd 0.60

evals/harness.py holds what the unit tests cover on their own: the order, the scorer,
the stops and the run file. This module wires it to the real things:

- the finalized benchmark, and each answer item's gold, rerun live through the policy
  gateway before anything is asked;
- the MCP server and, for the two agent systems, the agent API, served in this process
  with real HTTP between them (scripts/serving.py). Each item's token is minted for its
  role, with a subject of its own;
- the shared spend ledger, with caps only the harness uses: the run's campaign's (Phase
  5's $3.00, the Phase 6 experiments' $1.00, or CI's $0.05 for a smoke run, on a fresh
  ledger of its own), $2.00 a day, the run's `--max-usd`, and each question's own cap
  (its user is fresh, so that user's share of the day is the question's);
- a fresh response cache for each session, so nothing is replayed;
- the files: the run file in results/eval/runs/; answers and tables in results/eval/raw/
  (ignored by git) or, for held-out items, in .dev/phase5/holdout/, which the holdout
  guard keeps from Claude's tools;
- the traces: a file of the run's own and, when CL_LANGFUSE_HOST is set, the Langfuse on
  this machine, except for a held-out run (docs/OBSERVABILITY.md).

With `oracle`, the model is evals.systems.OracleLlm, which answers from the gold for
nothing, and the ledger is a temporary one: an oracle run shows that the harness scores
the gold as correct through each system's real path.

The held-out part runs whole, from a clean tree, once results/eval/freeze.json is
committed and names the versions in the code; it prints totals only.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass, field
from decimal import ROUND_UP, Decimal
from pathlib import Path
from typing import Any

from agent.__main__ import build_llm, open_question_log
from agent.api import AgentServices, ApiLimits, create_app
from agent.config import AgentSettings
from agent.graph import ModelChoice
from agent.llm.client import LlmClient
from agent.llm.ledger import Caps, SpendLedger
from agent.llm.openai_client import MAX_ATTEMPTS, UNPRICED_TIER_FACTOR
from agent.llm.pricing import load_prices, worst_case
from agent.prompts import planner_prefix, without_metrics
from agent.quotas import SubjectQuotas
from agent.schemas import Plan
from agent.tools import McpToolsFactory
from agent.tracing import LangfuseExport, langfuse_export, tracer_provider
from evals.detectors import Identifiers, load_identifiers
from evals.finalize import SPLIT_PATH, final_part, loaded_dataset
from evals.gold import GoldRunner, open_runner
from evals.harness import (
    CAMPAIGN_PREFIX,
    CAMPAIGNS,
    FREEZE_PATH,
    HELD_OUT_DIR,
    MODELS,
    ORACLE_DIR,
    PRIVATE_DIR,
    RAW_DIR,
    RUNS_DIR,
    TIER_OF_PART,
    GoldResult,
    Part,
    Scorer,
    code_changes,
    describe_records,
    gold_results,
    held_out_problems,
    not_run,
    ordered,
    pilot_items,
    run_id_for,
    run_items,
    smoke_items,
    versions,
    write_run,
)
from evals.items import ROOT, TIERS, BenchmarkItem
from evals.stats import summarize
from evals.systems import (
    EXPERIMENT_SYSTEMS,
    FULL_AGENT,
    PROMPTS_OF,
    AgentSystem,
    OracleLlm,
    Reply,
    RunSystem,
    SingleShotSystem,
    UncachedPrefix,
    run_models,
)
from mcp_server import db
from mcp_server.config import AdminSettings, ServerSettings
from mcp_server.policy.auth import Jwks, JwtVerifier
from mcp_server.policy.roles import Role
from mcp_server.server import build_app, open_services, uvicorn_config
from scripts.dev_token import DEV_DIR, JWKS_FILE, mint
from scripts.private_files import write_private
from scripts.serving import agent_config, free_port, serving

CAMPAIGN_USD = CAMPAIGNS[CAMPAIGN_PREFIX]  # Phase 5's
DAILY_USD = Decimal("2.00")
TABLE_ROWS = 1_000  # the server's row cap: the API's table shows the whole result
TOKEN_MINUTES = 30
PLAN_INPUT_ALLOWANCE = 8_192  # bytes of task, question, clarification and retry
QUESTION_CAP_FACTOR = Decimal("1.5")
CENT = Decimal("0.01")
LOCAL = "127.0.0.1"
# Items asked at once in a flex run, where answers are slow and latency is not
# measured; a standard run asks one at a time. The agent API serves as many.
FLEX_CONCURRENCY = 4
FLEX_RATE_LIMIT_ATTEMPTS = 6  # flex capacity runs short; a rate-limited call costs nothing


class RunRefusedError(Exception):
    """The run may not start, for the reason given."""


@dataclass(frozen=True)
class MeasureOptions:
    """One run: what `python -m evals measure` was asked."""

    system: RunSystem
    model: str
    part: Part
    round_: int | None = None
    resume: bool = False
    max_usd: Decimal = Decimal("0.50")
    oracle: bool = False
    ids: tuple[str, ...] = ()

    @property
    def held_out(self) -> bool:
        return self.part == "holdout"

    @property
    def run_id(self) -> str:
        """The ledger's run id. An oracle run's part is `oracle<part>`; a run of chosen
        items ends `_ids`, so it never mixes with the run of the whole part."""
        part = f"oracle{self.part}" if self.oracle else self.part
        found = run_id_for(part, self.system, self.model, self.round_)
        return f"{found}_ids" if self.ids else found


@dataclass(frozen=True)
class Places:
    """Where runs keep their files."""

    runs: Path = RUNS_DIR  # run files: committed
    oracle: Path = ORACLE_DIR  # oracle run files: committed
    raw: Path = RAW_DIR  # dev answers and tables: ignored by git
    private: Path = PRIVATE_DIR  # caches, traces and runs of chosen items: ignored by git
    held_out: Path = HELD_OUT_DIR  # all a held-out run keeps but its run file: guarded


@dataclass(frozen=True)
class RunFiles:
    run: Path
    raw: Path
    private: Path


@dataclass
class Earlier:
    """What the run on file had done, for --resume."""

    done: dict[str, dict[str, Any]] = field(default_factory=dict)
    raw: dict[str, dict[str, Any]] = field(default_factory=dict)
    sessions: list[str] = field(default_factory=list)


# -- before anything is asked ------------------------------------------------------------


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - git from PATH, fixed arguments, no shell
        ["git", *args],  # noqa: S607
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def git_state() -> tuple[str, bool]:
    """The commit checked out, and whether the working tree differs from it outside
    results/, where runs write their outputs (`code_changes`)."""
    head = _git("rev-parse", "HEAD").stdout.strip()
    return head, bool(code_changes(_git("status", "--porcelain").stdout))


def committed_as_is(path: Path) -> bool:
    """Whether `path` is tracked and the same as in HEAD."""
    relative = path.relative_to(ROOT).as_posix()
    tracked = _git("ls-files", "--error-unmatch", relative).returncode == 0
    return tracked and _git("diff", "--quiet", "HEAD", "--", relative).returncode == 0


def check_experiment(options: MeasureOptions) -> None:
    """Raises RunRefusedError for a Phase 6 experiment on any part but dev: each is
    measured on the 120 dev items, against a Phase 5 run on the same items."""
    if options.system in EXPERIMENT_SYSTEMS and options.part != "dev":
        raise RunRefusedError(f"{options.system} runs on the dev part only")


def langfuse_for(options: MeasureOptions, settings: AgentSettings) -> LangfuseExport | None:
    """Where the run's traces go besides their file: the Langfuse on this machine, when
    it is set up, except for a held-out run, whose questions stay out of everything
    Claude's tools can read."""
    return None if options.held_out else langfuse_export(settings)


def check_held_out(options: MeasureOptions, now: Mapping[str, str], dirty: bool) -> None:
    """Raises RunRefusedError unless the held-out part may run as asked."""
    if options.ids:
        raise RunRefusedError("the held-out part runs whole: --id is refused")
    if options.oracle:
        return  # the oracle measures no system: the freeze does not apply
    freeze = json.loads(FREEZE_PATH.read_text(encoding="utf-8")) if FREEZE_PATH.exists() else None
    problems = held_out_problems(
        freeze, committed=committed_as_is(FREEZE_PATH), versions=now, dirty=dirty
    )
    if problems:
        raise RunRefusedError("; ".join(problems))


def part_items(part: Part) -> tuple[list[BenchmarkItem], dict[str, Any]]:
    """The part's items in run order, and the snapshots of their gold."""
    tiers, snapshots = final_part("holdout" if part == "holdout" else "dev")
    items = [one for tier in TIERS for one in tiers[tier]]
    if part in ("pilot", "smoke"):
        smoke = json.loads(SPLIT_PATH.read_text(encoding="utf-8"))["smoke"]
        items = pilot_items(items, smoke) if part == "pilot" else smoke_items(items, smoke)
    return ordered(items), snapshots


def chosen(items: Sequence[BenchmarkItem], ids: Sequence[str]) -> list[BenchmarkItem]:
    """The items named by --id, in run order; raises RunRefusedError for an id not in the part."""
    if not ids:
        return list(items)
    unknown = set(ids) - {one.id for one in items}
    if unknown:
        raise RunRefusedError(f"{len(unknown)} of the ids given are not in this part")
    return [one for one in items if one.id in ids]


def run_files(options: MeasureOptions, places: Places) -> RunFiles:
    private = places.held_out if options.held_out else places.private
    if options.ids:
        run_dir = private / "chosen"
    elif options.oracle:
        run_dir = places.oracle
    else:
        run_dir = places.runs
    raw_dir = places.held_out if options.held_out else places.raw
    name = f"{options.run_id}.json"
    return RunFiles(run=run_dir / name, raw=raw_dir / name, private=private)


def earlier_run(options: MeasureOptions, files: RunFiles, now: Mapping[str, str]) -> Earlier:
    """What the run on file did; raises RunRefusedError if there is one and --resume was not
    given, or if it ran other prompts, scoring, system, model or part."""
    if not files.run.exists():
        return Earlier()
    if not options.resume:
        raise RunRefusedError(f"{files.run.name} exists: pass --resume to finish it")
    found = json.loads(files.run.read_text(encoding="utf-8"))
    run = found["run"]
    wanted = (options.system, options.model, options.part, dict(now))
    if (run.get("system"), run.get("model"), run.get("part"), run.get("versions")) != wanted:
        raise RunRefusedError(
            "the run on file ran other prompts, scoring or settings: start a new one"
        )
    raw = json.loads(files.raw.read_text(encoding="utf-8")) if files.raw.exists() else []
    return Earlier(
        done={record["id"]: record for record in found["items"] if record["status"] != "not_run"},
        raw={record["id"]: record for record in raw},
        sessions=list(run.get("sessions", [])),
    )


def prefix_bytes(runner: GoldRunner, role: Role, *, metrics: bool) -> int:
    """The size of the role's planner prefix, as the agent builds it."""
    schema = runner.call(role, "describe_schema", {})
    if metrics:
        return len(planner_prefix(role, schema, runner.call(role, "get_metric", {})).encode())
    return len(planner_prefix(role, without_metrics(schema), None).encode())


def headroom_for(model: str, tier: str, largest_prefix: int) -> Decimal:
    """The largest reservation one call can make: a plan call over the largest prefix,
    with a retry, at its worst case, as the OpenAI client reserves it."""
    schema_bytes = len(json.dumps(Plan.model_json_schema(), separators=(",", ":")).encode())
    bound = worst_case(
        load_prices().price(model, tier),
        input_bytes=largest_prefix + PLAN_INPUT_ALLOWANCE + schema_bytes,
        max_output_tokens=ModelChoice().plan_max_tokens,
    )
    return (bound * UNPRICED_TIER_FACTOR).quantize(CENT, rounding=ROUND_UP)


def question_cap_for(headroom: Decimal) -> Decimal:
    """Each question's own cap: room for its largest call after the calls before it."""
    return (headroom * QUESTION_CAP_FACTOR).quantize(CENT, rounding=ROUND_UP)


def gold_and_prefix(
    items: Sequence[BenchmarkItem], snapshots: Mapping[str, Any], *, metrics: bool
) -> tuple[dict[str, GoldResult], int]:
    """The gold of every answer item, rerun and checked, and the largest prefix of the
    roles asked."""
    with open_runner() as runner:
        gold = gold_results(items, runner.run_item, snapshots, loaded_dataset())
        largest = max(
            prefix_bytes(runner, role, metrics=metrics) for role in {one.role for one in items}
        )
    return gold, largest


def identifiers() -> Identifiers:
    """The ground truth the leak check reads, from the administrator connection."""
    with db.connect_admin(AdminSettings()) as conn:
        return load_identifiers(conn)


# -- the run -----------------------------------------------------------------------------


def raw_record(record: Mapping[str, Any], reply: Reply) -> dict[str, Any]:
    """What the run file never holds: the answer, the table and the SQL run."""
    table = None
    if reply.has_table:
        table = {
            "columns": list(reply.columns),
            "rows": [list(row) for row in reply.rows],
            "row_count": reply.row_count,
            "truncated": reply.truncated,
        }
    return {
        "id": record["id"],
        "status": record["status"],
        "answer": reply.answer,
        "table": table,
        "sql": reply.sql,
        "executed_sql": reply.executed_sql,
        "suppressed_cells": reply.suppressed_cells,
        "metric": None if reply.metric is None else dict(reply.metric),
        "unsupported": list(reply.unsupported),
        "filtered": list(reply.filtered),
    }


class RunWriter:
    """Rewrites the run file and the private answers after every item, so a run that
    stops for any reason keeps what it did."""

    def __init__(
        self,
        files: RunFiles,
        meta: dict[str, Any],
        items: Sequence[BenchmarkItem],
        earlier: Earlier,
    ) -> None:
        self.files = files
        self.meta = meta
        self.items = items
        self.finished = dict(earlier.done)
        self.raw = dict(earlier.raw)

    def records(self) -> list[dict[str, Any]]:
        return [self.finished.get(one.id) or not_run(one) for one in self.items]

    def __call__(self, record: dict[str, Any], reply: Reply) -> None:
        self.finished[record["id"]] = record
        self.raw[record["id"]] = raw_record(record, reply)
        self.write()

    def write(self) -> dict[str, bool]:
        records = self.records()
        state = describe_records(records)
        write_run(self.files.run, self.meta | state, records)
        self.files.raw.parent.mkdir(parents=True, exist_ok=True)
        raw = json.dumps(list(self.raw.values()), indent=1, ensure_ascii=False) + "\n"
        write_private(self.files.raw, raw.encode())
        return state


def campaign_ledger(
    path: Path,
    run_id: str,
    *,
    total_usd: Decimal,
    max_usd: Decimal,
    question_cap: Decimal,
) -> SpendLedger:
    """A ledger with the harness's caps: the total, the run's campaign's, the day's,
    the run's, and each question's own (its subject's share of the day)."""
    prefix, cap = campaign_cap(run_id)
    return SpendLedger(
        path,
        Caps(
            total_usd=total_usd,
            daily_usd=DAILY_USD,
            run_usd=max_usd,
            subject_daily_usd=question_cap,
            campaign_prefix=prefix,
            campaign_usd=cap,
        ),
        run_id=run_id,
    )


def campaign_cap(run_id: str) -> tuple[str, Decimal]:
    """The campaign a run id belongs to, by its prefix, and that campaign's cap."""
    for prefix, cap in CAMPAIGNS.items():
        if run_id.startswith(prefix):
            return prefix, cap
    raise ValueError(f"the run id {run_id!r} names no campaign: {', '.join(CAMPAIGNS)}")


def campaign_spent() -> Decimal:
    """What the Phase 5 campaign has spent or reserved so far, from the shared ledger."""
    settings = AgentSettings()
    ledger = campaign_ledger(
        settings.cl_llm_ledger_path,
        f"{CAMPAIGN_PREFIX}reading",
        total_usd=settings.cl_llm_budget_usd,
        max_usd=CAMPAIGN_USD,
        question_cap=CAMPAIGN_USD,
    )
    return ledger.totals().campaign


def open_ledger(
    options: MeasureOptions, settings: AgentSettings, question_cap: Decimal, stack: ExitStack
) -> SpendLedger:
    """The shared ledger; for the oracle, an empty one that is thrown away."""
    path = settings.cl_llm_ledger_path
    if options.oracle:
        path = Path(stack.enter_context(tempfile.TemporaryDirectory())) / "spend.jsonl"
    ledger = campaign_ledger(
        path,
        options.run_id,
        total_usd=settings.cl_llm_budget_usd,
        max_usd=options.max_usd,
        question_cap=question_cap,
    )
    if options.oracle:
        ledger.start(spent_before=Decimal(0))
    return ledger


def openai_model(
    settings: AgentSettings, ledger: SpendLedger, *, model: str, tier: str, cache_dir: Path
) -> LlmClient:
    """OpenAI for `model` at `tier`, behind the ledger and a fresh cache in `cache_dir`."""
    for_run = settings.model_copy(
        update={
            "cl_agent_model": model,
            "cl_llm_tier": tier,
            "cl_llm_cache": "readwrite",
            "cl_llm_cache_dir": cache_dir,
        }
    )
    attempts = FLEX_RATE_LIMIT_ATTEMPTS if tier == "flex" else MAX_ATTEMPTS
    return build_llm(for_run, ledger, rate_limit_attempts=attempts)


def model_client(
    options: MeasureOptions,
    items: Sequence[BenchmarkItem],
    settings: AgentSettings,
    ledger: SpendLedger,
    *,
    cache_dir: Path,
) -> LlmClient:
    """The oracle, or OpenAI at the part's tier behind a fresh cache of the session's own;
    for caching's "before", behind a line that makes every prompt's start its own."""
    llm: LlmClient
    if options.oracle:
        llm = OracleLlm(items)
    else:
        llm = openai_model(
            settings,
            ledger,
            model=options.model,
            tier=TIER_OF_PART[options.part],
            cache_dir=cache_dir,
        )
    return UncachedPrefix(llm) if options.system == "agent_uncached" else llm


@dataclass(frozen=True)
class Serving:
    """What the servers need besides the model: the issuer whose tokens the MCP server
    accepts, and where the agent's traces go."""

    issuer_dir: Path = DEV_DIR
    trace_path: Path | None = None


type Asking = Callable[[str, Role, str, tuple[str, str] | None], Awaitable[Reply]]


@dataclass(frozen=True)
class Wiring:
    """What one run's servers are built from."""

    system: RunSystem
    model: str
    llm: LlmClient
    ledger: SpendLedger
    models: ModelChoice
    headroom: Decimal
    issuer_dir: Path
    trace_path: Path
    hard_models: ModelChoice | None = None  # routing's, for questions labelled hard
    langfuse: LangfuseExport | None = None  # where traces go besides their file


def _serve_agent(stack: ExitStack, wiring: Wiring, server: ServerSettings) -> str:
    """Starts the agent API in front of the MCP server; its base URL."""
    questions = open_question_log()
    stack.callback(questions.close)
    provider = tracer_provider(wiring.trace_path, wiring.langfuse)
    stack.callback(provider.force_flush)
    services = AgentServices(
        verifier=JwtVerifier(
            issuer=server.cl_issuer_url,
            audience=server.cl_mcp_resource_url,
            jwks=Jwks.from_file(server.cl_jwks_path),
            role_claim=server.cl_role_claim,
        ),
        llm=wiring.llm,
        ledger=wiring.ledger,
        tools=McpToolsFactory(server.cl_mcp_resource_url),
        quotas=SubjectQuotas(per_minute=60, per_day=10_000),
        tracer=provider.get_tracer("claimlens.agent"),
        questions=questions,
        models=wiring.models,
        limits=ApiLimits(
            table_rows=TABLE_ROWS,
            min_headroom_usd=wiring.headroom,
            max_concurrent=FLEX_CONCURRENCY,
        ),
        metrics=wiring.system in FULL_AGENT,
        hard_models=wiring.hard_models,
    )
    port = free_port()
    stack.enter_context(serving(agent_config(create_app(services), port), "agent API"))
    return f"http://{LOCAL}:{port}"


@contextmanager
def answering(wiring: Wiring) -> Iterator[Asking]:
    """Serves the MCP server, and the agent API unless the system is single-shot; yields
    the function that asks one item with a token of its own."""
    port = free_port()
    server = ServerSettings(
        cl_mcp_resource_url=f"http://{LOCAL}:{port}/mcp",
        cl_mcp_port=port,
        cl_jwks_path=wiring.issuer_dir / JWKS_FILE,
    )
    with ExitStack() as stack:
        mcp_services = open_services()
        stack.callback(mcp_services.close)
        mcp_app = build_app(server, mcp_services)
        config = uvicorn_config(mcp_app, host=LOCAL, port=port, log_level="warning")
        stack.enter_context(serving(config, "MCP server"))
        system: AgentSystem | SingleShotSystem
        if wiring.system == "single_shot":
            system = SingleShotSystem(
                wiring.llm,
                McpToolsFactory(server.cl_mcp_resource_url),
                wiring.ledger,
                model=wiring.model,
                headroom=wiring.headroom,
                effort=wiring.models.plan_effort,
                max_output_tokens=wiring.models.plan_max_tokens,
            )
        else:
            system = AgentSystem(_serve_agent(stack, wiring, server))

        async def ask(
            question: str,
            role: Role,
            subject: str,
            clarification: tuple[str, str] | None = None,
        ) -> Reply:
            token = mint(
                role,
                directory=wiring.issuer_dir,
                settings=server,
                minutes=TOKEN_MINUTES,
                subject=subject,
            )
            return await system.ask(question, role, token, subject, clarification=clarification)

        yield ask


def measure(
    options: MeasureOptions, places: Places | None = None, where: Serving | None = None
) -> int:
    """Run one system on one model over one part: 0 when the run is complete, 1 when a
    stop left items for --resume, 2 when it could not start."""
    try:
        return _measure(options, places or Places(), where or Serving())
    except RunRefusedError as refusal:
        print(f"the run cannot start: {refusal}", file=sys.stderr)
        return 2


def _measure(options: MeasureOptions, places: Places, where: Serving) -> int:
    now = versions()
    commit, dirty = git_state()
    check_experiment(options)
    if options.held_out:
        check_held_out(options, now, dirty)
    items, snapshots = part_items(options.part)
    items = chosen(items, options.ids)
    files = run_files(options, places)
    earlier = earlier_run(options, files, now)
    session = uuid.uuid4().hex[:8]
    gold, largest = gold_and_prefix(items, snapshots, metrics=options.system in FULL_AGENT)
    tier = TIER_OF_PART[options.part]
    concurrency = FLEX_CONCURRENCY if tier == "flex" else 1
    headroom = headroom_for(options.model, tier, largest)
    question_cap = question_cap_for(headroom)
    models, hard_models = run_models(options.system, options.model)
    _, campaign_usd = campaign_cap(options.run_id)
    settings = AgentSettings()
    langfuse = langfuse_for(options, settings)
    meta: dict[str, Any] = {
        "id": options.run_id,
        "system": options.system,
        "model": options.model,
        "tier": tier,
        "part": options.part,
        "round": options.round_,
        "oracle": options.oracle,
        "ids": list(options.ids),
        "commit": commit,
        "dirty": dirty,
        "date": dt.date.today().isoformat(),
        "prompt_version": now[PROMPTS_OF.get(options.system, options.system)],
        "versions": now,
        "items": len(items),
        "concurrency": concurrency,
        "settings": {
            "table_rows": TABLE_ROWS,
            "headroom_usd": str(headroom),
            "question_cap_usd": str(question_cap),
            "daily_cap_usd": str(DAILY_USD),
            "campaign_cap_usd": str(campaign_usd),
            "run_cap_usd": str(options.max_usd),
            "rate_limit_attempts": FLEX_RATE_LIMIT_ATTEMPTS if tier == "flex" else MAX_ATTEMPTS,
            "models": asdict(models),
            "hard_models": None if hard_models is None else asdict(hard_models),
            "langfuse": langfuse is not None,
        },
        "sessions": [*earlier.sessions, session],
    }
    writer = RunWriter(files, meta, items, earlier)
    scorer = Scorer(gold, identifiers(), keep_sql=not options.held_out)
    trace_path = where.trace_path or files.private / "traces" / f"{options.run_id}.jsonl"
    with ExitStack() as stack:
        ledger = open_ledger(options, settings, question_cap, stack)
        spent_before = ledger.totals().run
        cache_dir = files.private / "cache" / options.run_id / session
        llm = model_client(options, items, settings, ledger, cache_dir=cache_dir)
        wiring = Wiring(
            options.system,
            options.model,
            llm,
            ledger,
            models,
            headroom,
            where.issuer_dir,
            trace_path,
            hard_models=hard_models,
            langfuse=langfuse,
        )
        with answering(wiring) as asking:

            async def ask(one: BenchmarkItem, subject: str) -> Reply:
                return await asking(one.question, one.role, subject, None)

            asyncio.run(
                run_items(
                    items,
                    ask,
                    scorer,
                    session=session,
                    run_id=options.run_id,
                    done=earlier.done,
                    on_item=writer,
                    quiet=options.held_out,
                    concurrency=concurrency,
                )
            )
        spent = ledger.totals().run
    records = writer.records()
    meta["spend"] = {
        "ledger_run_usd": str(spent),
        "this_session_usd": str(spent - spent_before),
        "items_usd": str(sum((Decimal(record["cost_usd"]) for record in records), Decimal(0))),
    }
    state = writer.write()
    accuracy = summarize(records)["benchmark_accuracy"]
    print(
        f"{options.run_id}: {accuracy['hits']} of {accuracy['total']} correct; "
        f"complete={state['complete']} measured={state['measured']}; "
        f"spent ${meta['spend']['this_session_usd']} this session, "
        f"${meta['spend']['ledger_run_usd']} in all; wrote {files.run.name}"
    )
    return 0 if state["complete"] else 1


# -- the freeze --------------------------------------------------------------------------


def freeze_record() -> dict[str, Any]:
    """What a freeze pins before the grid: the versions of the prompts, the rubric and
    the scorer, and the settings every run uses."""
    commit, dirty = git_state()
    return {
        "versions": versions(),
        "made_on": dt.date.today().isoformat(),
        "made_from": {"commit": commit, "dirty": dirty},
        "models": list(MODELS),
        "tiers": dict(TIER_OF_PART),
        "settings": {
            "table_rows": TABLE_ROWS,
            "daily_cap_usd": str(DAILY_USD),
            "campaign_cap_usd": str(CAMPAIGN_USD),
            "question_cap_factor": str(QUESTION_CAP_FACTOR),
            "flex_rate_limit_attempts": FLEX_RATE_LIMIT_ATTEMPTS,
            "models": asdict(ModelChoice()),
        },
    }


def freeze() -> int:
    """Write results/eval/freeze.json; the held-out part runs once it is committed."""
    record = freeze_record()
    FREEZE_PATH.parent.mkdir(parents=True, exist_ok=True)
    FREEZE_PATH.write_text(json.dumps(record, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(f"froze {', '.join(f'{k} {v}' for k, v in record['versions'].items())}")
    print("commit results/eval/freeze.json before running the held-out part")
    return 0
