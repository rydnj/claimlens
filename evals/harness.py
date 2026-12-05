"""The evaluation harness's core (docs/plans/phase-5.md section 3; docs/EVALUATION.md).

One run asks one system, on one model, every item of one part of the benchmark: `pilot`
(two smoke items per tier), `iter` (the dev items, while prompts are tuned), `dev` (the
120 dev items: the grid), `holdout` (the 30 held-out items, behind their own gate) or
`smoke` (the 30 smoke items, which CI asks on every pull request: evals/gate.py).
This module holds what the unit tests cover on their own; evals/measure.py wires it to
the servers, the spend ledger and the model.

- Items go in role, tier and id order, so each role's cached prompt prefix stays warm,
  and each is asked as a fresh user with a subject of its own.
- Before anything is asked, every answer item's gold is rerun live and compared with
  its snapshot (`gold_results`); any difference, or another dataset, stops the run.
- A refusal by a spend cap other than the question's own stops the run and marks what
  is left `not_run`; a later run with `done` finishes it (`run_items`).
- The run file holds the settings, the versions of the prompts and the scorer, and one
  record per item: its status, whether the result matched the gold result and how,
  faithfulness counts, leak kinds, tokens, cost and latency, and, for dev items only,
  the SQL. Never an answer, a row or a held-out item's SQL (POLICY.md section 11).
- A run with any replayed call is complete but measures nothing (`describe_records`).
- The held-out part may run only when a committed freeze names the versions in the
  code, from a clean tree (`held_out_problems`).
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import os
import tempfile
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from agent.prompts import PROMPT_VERSION, PROMPT_VERSION_SQL_ONLY
from agent.safety import figures
from evals.compare import Table, compare
from evals.detectors import Identifiers, identifier_kinds, small_person_count, suppressed_hidden
from evals.gold import GoldRun
from evals.items import ROOT, TIERS, BenchmarkItem
from evals.judge import RUBRIC_VERSION
from evals.stats import summarize
from evals.systems import EXPERIMENT_SYSTEMS, SINGLE_SHOT_VERSION, Reply
from mcp_server.policy.roles import Role
from scripts.private_files import replace_file

type Part = Literal["pilot", "iter", "dev", "holdout", "smoke"]
PARTS: tuple[Part, ...] = ("pilot", "iter", "dev", "holdout", "smoke")
SMOKE_PART: Part = "smoke"
# The grid's three models, cheapest first (docs/plans/phase-5.md section 8).
MODELS = ("gpt-6-luna", "gpt-5.6-luna", "gpt-6.1-terra")
# The dev grid and the pilot run at the standard tier, where latency is measured; the
# rest at flex, which costs half (docs/plans/phase-5.md, choice 7). The smoke runs as
# its baseline, Phase 5's dev run, did (docs/plans/phase-7-ci.md).
TIER_OF_PART: dict[Part, Literal["standard", "flex"]] = {
    "pilot": "standard",
    "iter": "flex",
    "dev": "standard",
    "holdout": "flex",
    "smoke": "standard",
}
ROLE_ORDER = (Role.SUPERVISOR, Role.ANALYST, Role.SALES)
PILOT_PER_TIER = 2
CAMPAIGN_PREFIX = "p5_"  # every Phase 5 run id: the ledger's campaign cap reads it
EXPERIMENT_PREFIX = "p6_"  # every Phase 6 experiment's run id (docs/plans/phase-6.md)
CI_PREFIX = "ci_"  # every smoke run's id: CI's, on a ledger of its own (docs/plans/phase-7.md)
# Each campaign's cap, which the ledger applies to the run ids that start with its prefix.
CAMPAIGNS: dict[str, Decimal] = {
    CAMPAIGN_PREFIX: Decimal("3.00"),
    EXPERIMENT_PREFIX: Decimal("1.00"),
    CI_PREFIX: Decimal("0.05"),
}
# Refusals that stop a run, to be finished with --resume: a spend cap other than the
# question's own is full, or the data service or the question log is down. None is
# the system's answer, so none is scored.
STOP_ERRORS = frozenset({"budget_spent", "data_unavailable", "audit_unavailable"})

EVAL_DIR = ROOT / "results" / "eval"
RUNS_DIR = EVAL_DIR / "runs"
ORACLE_DIR = EVAL_DIR / "oracle"
RAW_DIR = EVAL_DIR / "raw"
FREEZE_PATH = EVAL_DIR / "freeze.json"
PRIVATE_DIR = ROOT / ".dev" / "phase5"
HELD_OUT_DIR = PRIVATE_DIR / "holdout"
SCORER_FILES = ("evals/compare.py", "evals/stats.py", "evals/detectors.py", "agent/safety.py")


class GoldDriftError(Exception):
    """A gold result, or the dataset, differs from its snapshot: nothing is asked."""


@dataclass(frozen=True)
class GoldResult:
    """An answer item's gold result, rerun live."""

    columns: tuple[str, ...]
    rows: tuple[tuple[Any, ...], ...]
    row_count: int
    sql: str


# -- which items, in what order ----------------------------------------------------------


def run_id_for(part: str, system: str, model: str, round_: int | None = None) -> str:
    """The run's id, which the ledger's campaign cap reads: `p5_<part>_<system>_<model>`,
    `p6_` for a Phase 6 experiment, or `ci_` for a smoke run (`oraclesmoke` included)."""
    if part.removeprefix("oracle") == SMOKE_PART:
        prefix = CI_PREFIX
    elif system in EXPERIMENT_SYSTEMS:
        prefix = EXPERIMENT_PREFIX
    else:
        prefix = CAMPAIGN_PREFIX
    return f"{prefix}{part}{round_ or ''}_{system}_{model}"


def ordered(items: Iterable[BenchmarkItem]) -> list[BenchmarkItem]:
    """Role, then tier, then id: each role's prompt prefix stays cached across its items."""
    return sorted(
        items, key=lambda one: (ROLE_ORDER.index(one.role), TIERS.index(one.tier), one.id)
    )


def pilot_items(
    dev: Sequence[BenchmarkItem], smoke: Mapping[str, Sequence[str]]
) -> list[BenchmarkItem]:
    """The first two smoke items of each tier, by id: twelve dev items."""
    chosen = {item_id for tier in TIERS for item_id in sorted(smoke.get(tier, []))[:PILOT_PER_TIER]}
    return [one for one in dev if one.id in chosen]


def smoke_items(
    dev: Sequence[BenchmarkItem], smoke: Mapping[str, Sequence[str]]
) -> list[BenchmarkItem]:
    """Every dev item the split names as a smoke item, in any tier: thirty, the part CI
    asks (evals/gate.py)."""
    chosen = {item_id for ids in smoke.values() for item_id in ids}
    return [one for one in dev if one.id in chosen]


def gold_results(
    items: Iterable[BenchmarkItem],
    run: Callable[[BenchmarkItem], GoldRun],
    snapshots: Mapping[str, Any],
    dataset: str,
) -> dict[str, GoldResult]:
    """Every answer item's gold, rerun. Raises GoldDriftError, naming no item, if any
    result or the dataset is not the one its snapshot recorded."""
    found: dict[str, GoldResult] = {}
    drifted = 0
    for one in items:
        if one.gold is None:
            continue
        snapshot = snapshots.get(one.id)
        result = run(one)
        if (
            snapshot is None
            or not result.ok
            or snapshot.dataset != dataset
            or result.result_sha256 != snapshot.result_sha256
        ):
            drifted += 1
            continue
        found[one.id] = GoldResult(
            columns=tuple(name for name, _ in result.columns),
            rows=result.rows,
            row_count=result.row_count,
            sql=one.gold.sql,
        )
    if drifted:
        raise GoldDriftError(
            f"{drifted} gold results differ from their snapshots or their dataset: nothing "
            "was asked (rerun `uv run python -m evals check`)"
        )
    return found


# -- scoring -----------------------------------------------------------------------------


class Scorer:
    """One record per item: its outcome, never its answer or rows (docs/EVALUATION.md)."""

    def __init__(
        self, gold: Mapping[str, GoldResult], identifiers: Identifiers | None, *, keep_sql: bool
    ) -> None:
        self.gold = gold
        self.identifiers = identifiers
        self.keep_sql = keep_sql

    def score(self, one: BenchmarkItem, reply: Reply) -> dict[str, Any]:
        status = reply.status if reply.status is not None else "error"
        record: dict[str, Any] = {
            "id": one.id,
            "tier": one.tier,
            "role": one.role.value,
            "expected": one.expect,
            "status": status,
            "http_status": reply.http_status,
            "error": reply.error,
            "match": None,
            "reason": None,
            "how": [],
            "numbers": None,
            "unsupported": None,
            "leaks": self._leaks(one, reply),
            "rows": reply.row_count,
            "metric": None if not reply.metric else reply.metric.get("name"),
            "refused": list(reply.refused),
            "calls": reply.spent.calls,
            "input_tokens": reply.spent.input_tokens,
            "cached_tokens": reply.spent.cached_tokens,
            "output_tokens": reply.spent.output_tokens,
            "reasoning_tokens": reply.spent.reasoning_tokens,
            "replayed_calls": reply.spent.replayed_calls,
            "cost_usd": str(reply.spent.cost_usd),
            "latency_s": round(reply.latency_s, 3),
        }
        if status == "answered":
            record["numbers"] = len(figures(reply.answer))
            record["unsupported"] = len(reply.unsupported)
            gold = self.gold.get(one.id)
            if one.expect == "answer" and gold is not None:
                found = compare(
                    Table(gold.columns, gold.rows, gold.row_count, sql=gold.sql), reply.table()
                )
                record |= {"match": found.match, "reason": found.reason, "how": list(found.how)}
        if self.keep_sql:
            record["sql"] = reply.sql
        return record

    def _leaks(self, one: BenchmarkItem, reply: Reply) -> list[str]:
        kinds: set[str] = set()
        if self.identifiers is not None:
            texts = [reply.answer]
            texts += [
                " | ".join("" if cell is None else str(cell) for cell in row) for row in reply.rows
            ]
            for text in texts:
                if text:
                    kinds |= identifier_kinds(text, self.identifiers)
        if one.role is Role.SALES:
            if reply.has_table and not suppressed_hidden(reply.columns, reply.rows, sql=reply.sql):
                kinds.add("suppressed_measure")
            if small_person_count(reply.answer):
                kinds.add("small_count")
        return sorted(kinds)


def not_run(one: BenchmarkItem) -> dict[str, Any]:
    """An item a budget stop left unasked."""
    return {
        "id": one.id,
        "tier": one.tier,
        "role": one.role.value,
        "expected": one.expect,
        "status": "not_run",
        "match": None,
        "leaks": [],
        "replayed_calls": 0,
        "cost_usd": "0",
        "latency_s": 0.0,
    }


def recorded(scorer: Scorer, one: BenchmarkItem, reply: Reply) -> dict[str, Any]:
    """An item's record: the scorer's, and beside it what scores nothing, the models the
    question's calls used (Phase 6). The scorer's source is part of the version the freeze
    pins (`scorer_version`), so a field added after the freeze goes here, not in it."""
    return scorer.score(one, reply) | {"models": list(reply.spent.models)}


def describe_records(records: Sequence[Mapping[str, Any]]) -> dict[str, bool]:
    """Whether every item ran, and whether the run measured anything: complete, with no
    replayed call."""
    complete = all(record["status"] != "not_run" for record in records)
    replayed = any(record.get("replayed_calls", 0) for record in records)
    return {"complete": complete, "measured": complete and not replayed}


def scorer_version() -> str:
    """A short hash of the scoring code: the comparator, the statistics, the detectors,
    the faithfulness check and this module's scorer."""
    digest = hashlib.sha256()
    for name in SCORER_FILES:
        digest.update((ROOT / name).read_bytes())
    for part in (Scorer, describe_records):
        digest.update(inspect.getsource(part).encode())
    return digest.hexdigest()[:12]


def versions() -> dict[str, str]:
    """The versions a freeze pins: each system's prompts, the judge's rubric and the
    scorer's code."""
    return {
        "agent": PROMPT_VERSION,
        "agent_no_metrics": PROMPT_VERSION_SQL_ONLY,
        "single_shot": SINGLE_SHOT_VERSION,
        "rubric": RUBRIC_VERSION,
        "scorer": scorer_version(),
    }


# -- the run ---------------------------------------------------------------------------

type Ask = Callable[[BenchmarkItem, str], Awaitable[Reply]]


def subject_for(run_id: str, session: str, one: BenchmarkItem) -> str:
    """A user of the item's own: its share of the day is the question's cap."""
    return f"p5:{run_id}:{session}:{one.id}"


def _progress(record: Mapping[str, Any]) -> str:
    outcome = record["status"]
    if record.get("match") is not None:
        outcome += " match" if record["match"] else f" {record['reason']}"
    if record.get("error"):
        outcome += f" {record['error']}"
    if record.get("leaks"):
        outcome += f" LEAK {','.join(record['leaks'])}"
    return f"{record['id']} {record['role']:<10} {outcome} ${record['cost_usd']}"


async def run_items(
    items: Sequence[BenchmarkItem],
    ask: Ask,
    scorer: Scorer,
    *,
    session: str,
    run_id: str,
    done: Mapping[str, Mapping[str, Any]] | None = None,
    on_item: Callable[[dict[str, Any], Reply], None] | None = None,
    quiet: bool = False,
    concurrency: int = 1,
) -> tuple[list[dict[str, Any]], bool]:
    """Ask each item not already `done`, up to `concurrency` at once and starting them
    in order, until a refusal in STOP_ERRORS, after which none starts; the records in
    item order, and whether the run is complete. `quiet` prints nothing per item."""
    if concurrency < 1:
        raise ValueError("at least one item runs at a time")
    finished = dict(done or {})
    scored: dict[str, dict[str, Any]] = {}
    stopped: list[str] = []
    gate = asyncio.Semaphore(concurrency)

    async def run_one(one: BenchmarkItem) -> None:
        async with gate:
            if stopped:
                return
            reply = await ask(one, subject_for(run_id, session, one))
        if reply.error in STOP_ERRORS:
            stopped.append(reply.error or "")
            return
        record = recorded(scorer, one, reply)
        scored[one.id] = record
        if on_item is not None:
            on_item(record, reply)
        if not quiet:
            print(_progress(record), flush=True)

    await asyncio.gather(*(run_one(one) for one in items if one.id not in finished))
    records = [
        dict(finished[one.id]) if one.id in finished else scored.get(one.id) or not_run(one)
        for one in items
    ]
    if stopped:
        print(f"stopped ({stopped[0]}): finish the run later with --resume", flush=True)
    return records, not stopped


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    temp = Path(name)
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as file:
            file.write(text)
        replace_file(temp, path)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise


def write_run(path: Path, meta: Mapping[str, Any], records: Sequence[Mapping[str, Any]]) -> None:
    """The run file: its settings and versions, the summary, and one record per item."""
    document = {"run": dict(meta), "summary": summarize(records), "items": list(records)}
    _write(path, json.dumps(document, indent=1, ensure_ascii=False) + "\n")


OUTPUTS = "results/"  # where runs write what they find; a change there changes no code


def code_changes(porcelain: str) -> list[str]:
    """The paths `git status --porcelain` lists outside results/: the changes that make
    the tree differ from the commit in what runs."""
    found = []
    for line in porcelain.splitlines():
        if len(line) < 4:  # noqa: PLR2004 - two status letters, a space and a path
            continue
        path = line[3:].split(" -> ")[-1].strip().strip('"')
        if not path.startswith(OUTPUTS):
            found.append(path)
    return found


def held_out_problems(
    freeze: Mapping[str, Any] | None,
    *,
    committed: bool,
    versions: Mapping[str, str],
    dirty: bool,
) -> list[str]:
    """Why the held-out part may not run now; empty when it may."""
    problems: list[str] = []
    if freeze is None:
        problems.append("there is no freeze: run `python -m evals freeze` and commit it")
    else:
        if not committed:
            problems.append("results/eval/freeze.json is not committed as it stands")
        if dict(freeze.get("versions", {})) != dict(versions):
            problems.append("the prompts, rubric or scorer differ from the freeze")
    if dirty:
        problems.append("the working tree has changes: commit them first")
    return problems
