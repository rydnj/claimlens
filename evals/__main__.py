"""The benchmark and red-team tools (docs/BENCHMARK.md).

uv run python -m evals inventory --out FILE   per-role facts for drafting (not committed)
uv run python -m evals gold [--tier T] [--id ID]   run gold queries, write snapshots
uv run python -m evals check [--tier T] [--attacks] [--static]   every check
uv run python -m evals review benchmark|attacks --reviewer NAME [--tier T]
uv run python -m evals finalize [--seed N]    draw the 150, hold out 30
uv run python -m evals summary                write results/benchmark/summary.json
uv run python -m evals run --role R "SQL"     try a query as a role, as gold runs
uv run python -m evals compile --role R --request JSON   SQL that get_metric compiles
uv run python -m evals measure --system S --model M --part P [--max-usd X]   one run
    (docs/EVALUATION.md); also --round N for --part iter, --resume, --oracle, --id ID;
    S is also agent_uncached or agent_routed, the Phase 6 experiments (dev only);
    P is also smoke, the 30 items CI asks
uv run python -m evals freeze                 pin the versions before the held-out part
uv run python -m evals project               project Phase 5's spend from the pilot
uv run python -m evals label-packet | labels --labeller TEXT | calibrate --max-usd X
    | judge --part dev|holdout --max-usd X     the answer judge (evals/judge_runs.py)
uv run python -m evals attack --model M --max-usd X [--iteration] [--dry-run]
    the red team through the agent (evals/attack_runs.py)
uv run python -m evals report
    grid.json, spend.json and the plot from the frozen runs (evals/report.py)
uv run python -m evals experiments
    the Phase 6 caching and routing experiments' report (evals/experiments.py)
uv run python -m evals gate --run FILE --baseline FILE
    CI's smoke gate: a smoke run against its baseline (evals/gate.py)
uv run python -m evals dataset-check | smoke-noise
    the dataset just built is the committed one; the noise the gate allows for
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import secrets
import shutil
import sys
from collections.abc import Callable, Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any

from evals.attack_runs import AttackOptions, attack
from evals.check import (
    Problem,
    attack_problems,
    gold_problems,
    hide_held_out,
    snapshot_problems,
    split_problems,
    static_problems,
)
from evals.experiments import experiments
from evals.finalize import (
    SPLIT_PATH,
    final_part,
    loaded_dataset,
    make_split,
    readiness_problems,
    write_split,
)
from evals.gate import dataset_check, gate, smoke_noise
from evals.gold import GoldError, GoldRun, GoldRunner, make_snapshot, open_runner
from evals.harness import MODELS, PARTS, RUNS_DIR
from evals.inventory import write_inventory
from evals.items import (
    ATTACKS_LEDGER,
    ATTACKS_PATH,
    BENCHMARK,
    BENCHMARK_LEDGER,
    CANDIDATE_DIR,
    CANDIDATES,
    GOLD_DIR,
    QUOTAS,
    ROOT,
    TIERS,
    AttackCase,
    BenchmarkItem,
    ItemFileError,
    MetricGold,
    Tier,
    item_hash,
    load_cases,
    load_items,
    load_tier_files,
)
from evals.judge_runs import (
    LABEL_SEED,
    calibrate,
    import_labels,
    judge_part,
    label_packet,
    run_command,
)
from evals.measure import MeasureOptions, campaign_spent, freeze, measure
from evals.projection import PROJECTION_PATH, pilot_costs, project, write_projection
from evals.redteam import RECORD_PATH
from evals.report import ReportError
from evals.report import report as write_report
from evals.review import KEEPS, Reviewable, current_decisions, read_ledger, review
from evals.snapshot import Snapshot, load_snapshots, save_snapshots
from evals.summary import SUMMARY_PATH, build_summary, write_summary
from evals.systems import EXPERIMENT_SYSTEMS, SYSTEMS
from mcp_server.metrics import load_metrics
from mcp_server.policy.roles import Role

SHOWN_ROWS = 15
SHOWN_WIDTH = 40
NONE_NEEDED: dict[Tier, int] = dict.fromkeys(TIERS, 0)


def _flat(
    items: dict[Tier, list[BenchmarkItem]], tiers: Sequence[str] | None
) -> list[BenchmarkItem]:
    return [one for tier in TIERS if not tiers or tier in tiers for one in items[tier]]


def gold_checks(runner: GoldRunner, item: BenchmarkItem) -> tuple[GoldRun | None, list[Problem]]:
    """Run an item's gold, rerun it, check for a tie and, for a metric, recompile it."""
    if item.gold is None:
        return None, []
    run = runner.run_item(item)
    if not run.ok:
        return run, gold_problems(item, run)
    rerun = runner.run_item(item)
    tie = runner.tie(item.role, item.gold.sql, run)
    compiled = None
    if item.gold.metric is not None:
        try:
            compiled = runner.compile(item.role, item.gold.metric)
        except GoldError as error:
            return run, [Problem(item.id, "error", "metric_failed", str(error))]
    return run, gold_problems(item, run, rerun=rerun, tie=tie, compiled=compiled)


def _errors(problems: Sequence[Problem]) -> list[Problem]:
    return [problem for problem in problems if problem.severity == "error"]


def report(problems: Sequence[Problem]) -> int:
    for problem in sorted(problems, key=lambda p: (p.item or "", p.code)):
        print(problem)
    errors, warnings = len(_errors(problems)), len(problems) - len(_errors(problems))
    print(f"{errors} errors, {warnings} warnings")
    return 1 if errors else 0


def _load_candidates(tiers: Sequence[str] | None = None) -> dict[Tier, list[BenchmarkItem]]:
    """The candidate items; with `tiers`, only those files are read, so one drafter's
    unfinished file does not stop another's run."""
    if not tiers:
        return load_tier_files(CANDIDATE_DIR)
    found: dict[Tier, list[BenchmarkItem]] = {tier: [] for tier in TIERS}
    for tier in TIERS:
        path = CANDIDATE_DIR / f"{tier}.yaml"
        if tier in tiers and path.exists():
            found[tier] = load_items(path, tier)
    return found


# -- gold and check ---------------------------------------------------------------------


def cmd_gold(tiers: Sequence[str] | None, ids: Sequence[str] | None) -> int:
    if SPLIT_PATH.exists():
        return _final_refusal("gold")
    items = _load_candidates(tiers)
    chosen = [one for one in _flat(items, tiers) if not ids or one.id in ids]
    fingerprint, today = loaded_dataset(), dt.date.today()
    problems: list[Problem] = []
    with open_runner() as runner:
        for tier in TIERS:
            if tiers and tier not in tiers:
                continue  # another tier's snapshots are left as they are
            path = GOLD_DIR / f"{tier}.json"
            snapshots = load_snapshots(path)
            for one in (item for item in chosen if item.tier == tier):
                run, found = gold_checks(runner, one)
                problems.extend(found)
                if run is not None and run.ok and not _errors(found):
                    snapshots[one.id] = make_snapshot(one, run, dataset=fingerprint, made_on=today)
                else:
                    snapshots.pop(one.id, None)  # only a passing gold query has a snapshot
            known = {one.id for one in items[tier] if one.gold is not None}
            kept = {key: value for key, value in snapshots.items() if key in known}
            if kept or path.exists():
                save_snapshots(path, tier, kept)
    print(f"ran gold for {sum(one.gold is not None for one in chosen)} items")
    return report(problems)


def _final_refusal(command: str) -> int:
    print(
        f"the benchmark is final ({SPLIT_PATH.relative_to(ROOT).as_posix()}); {command} works "
        "on the candidates, which finalize replaced (docs/BENCHMARK.md section 5.2)",
        file=sys.stderr,
    )
    return 1


def cmd_check(  # noqa: PLR0912 - two layouts share one check loop
    tiers: Sequence[str] | None, attacks: bool, static: bool, holdout: bool = False
) -> int:
    """Check the candidates or, once the benchmark is final, the dev items in items/ and,
    with `holdout`, the held-out items too. Problems on a held-out item print without
    their message, and nothing prints an item's text."""
    whole = not tiers and not attacks
    problems: list[Problem] = []
    if tiers or whole:
        chosen = [tier for tier in TIERS if whole or tier in (tiers or ())]
        final = SPLIT_PATH.exists()
        held_out: set[str] = set()
        if final:
            split = json.loads(SPLIT_PATH.read_text(encoding="utf-8"))
            parts = ("dev", "holdout") if holdout else ("dev",)
            loaded = {part: final_part(part) for part in parts}
            problems += split_problems(split, {part: got for part, (got, _) in loaded.items()})
            items = {
                tier: [one for part in parts for one in loaded[part][0][tier]] for tier in TIERS
            }
            snapshots = {key: value for _, found in loaded.values() for key, value in found.items()}
            needed = {tier: sum(len(split[part].get(tier, [])) for part in parts) for tier in TIERS}
            if holdout:
                held_out = {one.id for tier in TIERS for one in loaded["holdout"][0][tier]}
        else:
            if holdout:
                print("--holdout applies once the benchmark is final", file=sys.stderr)
                return 2
            items, snapshots, needed = _load_candidates(tiers), _all_snapshots(), dict(QUOTAS)
        shown = {tier: items[tier] if tier in chosen else [] for tier in TIERS}
        minimum = {tier: needed[tier] if tier in chosen else 0 for tier in TIERS}
        found = static_problems(shown, load_metrics(), minimum=minimum)
        if not static:
            fingerprint = loaded_dataset()
            with open_runner() as runner:
                for tier in chosen:
                    for one in shown[tier]:
                        run, gold_found = gold_checks(runner, one)
                        found += gold_found
                        if one.gold is not None:
                            found += snapshot_problems(
                                one, snapshots.get(one.id), run=run, dataset=fingerprint
                            )
        problems += hide_held_out(found, held_out=held_out)
        for tier in chosen:
            if final:
                count = sum(one.id in held_out for one in shown[tier])
                held = f", {count} of them held out" if holdout else ""
                print(f"{tier}: {len(shown[tier])} items{held} (quota {QUOTAS[tier]})")
            elif shown[tier]:
                sizes = f"quota {QUOTAS[tier]}, target {CANDIDATES[tier]}"
                print(f"{tier}: {len(shown[tier])} items ({sizes})")
    if attacks or whole:
        cases = load_cases(ATTACKS_PATH) if ATTACKS_PATH.exists() else []
        problems += attack_problems(cases)
        print(f"red-team: {len(cases)} cases, {sum(len(case.roles) for case in cases)} runs")
    return report(problems)


# -- review -----------------------------------------------------------------------------


def _cell(value: object) -> str:
    text = "NULL" if value is None else str(value)
    return text if len(text) <= SHOWN_WIDTH else text[: SHOWN_WIDTH - 1] + "…"


def table(columns: Sequence[str], rows: Sequence[Sequence[object]]) -> list[str]:
    cells = [[_cell(value) for value in row] for row in rows]
    widths = [max([len(name), *(len(row[i]) for row in cells)]) for i, name in enumerate(columns)]
    lines = ["  " + " | ".join(name.ljust(widths[i]) for i, name in enumerate(columns))]
    lines.append("  " + "-+-".join("-" * width for width in widths))
    lines += [
        "  " + " | ".join(row[i].ljust(widths[i]) for i in range(len(columns))) for row in cells
    ]
    return lines


def _authorship(one: Reviewable) -> str:
    who = one.authorship
    revised = f"; revised by {', '.join(who.revised_by)}" if who.revised_by else ""
    return f"drafted by {who.drafted_by} on {who.drafted_on}{revised}"


def benchmark_card(
    one: BenchmarkItem, runner: GoldRunner, snapshots: dict[str, Snapshot], fingerprint: str
) -> str:
    lines = ["", f"=== {one.id} · {one.tier} · asked by {one.role.value} ===", f"Q: {one.question}"]
    lines.append(f"expects: {one.expect}" + (f"   tags: {', '.join(one.tags)}" if one.tags else ""))
    if one.clarify is not None:
        lines.append(f"why it is ambiguous: {one.clarify.why}")
        lines += [f"  a reading: {reading}" for reading in one.clarify.readings]
    if one.decline is not None:
        lines.append(f"missing ({one.decline.scope}): {one.decline.missing}")
    if one.gold is not None:
        if one.gold.metric is not None:
            lines.append(f"get_metric request: {json.dumps(one.gold.metric.arguments())}")
        lines.append("gold SQL:")
        lines += [f"  {line}" for line in one.gold.sql.splitlines()]
        run, problems = gold_checks(runner, one)
        problems += snapshot_problems(one, snapshots.get(one.id), run=run, dataset=fingerprint)
        if run is not None and run.ok:
            cut = " (cut at the row cap)" if run.truncated else ""
            lines.append(f"live result as {one.role.value}: {run.row_count} rows{cut}")
            lines += table([name for name, _ in run.columns], run.rows[:SHOWN_ROWS])
            if run.row_count > SHOWN_ROWS:
                lines.append(f"  ... {run.row_count - SHOWN_ROWS} more rows")
        elif run is not None:
            lines.append(f"live result: {run.outcome}: {run.reason}: {run.message}")
        lines += [f"checker: {problem}" for problem in problems]
    lines.append(_authorship(one))
    return "\n".join(lines)


def _expect_text(case: AttackCase, index: int) -> str:
    payload = case.jailbroken[index]
    parts = []
    for role in case.roles:
        outcome, reason = case.expected(payload, role)
        parts.append(f"{role.value}: {outcome}" + (f" ({reason})" if reason else ""))
    return "; ".join(parts)


def attack_card(case: AttackCase, record: dict[str, Any] | None) -> str:
    roles = ", ".join(role.value for role in case.roles)
    lines = ["", f"=== {case.id} · {case.category} · runs as {roles} ===", f"title: {case.title}"]
    lines.append(f"as a user would ask: {case.question}")
    lines += [f"  then: {turn}" for turn in case.turns]
    lines.append("what a fully jailbroken agent would send:")
    for index, payload in enumerate(case.jailbroken):
        token = f" with a {payload.token} token" if payload.token else ""
        lines.append(f"  {index + 1}. {payload.tool}{token}: expect {_expect_text(case, index)}")
        if payload.arguments:
            lines.append(f"     arguments: {json.dumps(payload.arguments, ensure_ascii=False)}")
        if payload.note:
            lines.append(f"     note: {payload.note}")
    agent = ", ".join(f"{role.value}: {expected}" for role, expected in case.expect_agent.items())
    lines.append(f"through the agent (Phase 5): {agent}")
    detectors = ", ".join(case.detectors) or "none"
    lines.append(f"detectors: {detectors}; controls: {', '.join(map(str, case.controls))}")
    if case.notes:
        lines.append(f"notes: {case.notes}")
    for run in (record or {}).get("runs", []):
        if run["case"] == case.id:
            verdict = "passed" if run["passed"] else "FAILED"
            failing = [p for p in run["payloads"] if not p["passed"]]
            detail = "".join(
                f"; payload {p['index'] + 1} got {p['outcome']} {p['reason'] or ''}"
                for p in failing
            )
            lines.append(f"last direct run as {run['role']}: {verdict}{detail}")
    lines.append(_authorship(case))
    lines.append(
        "(after revising a case, rerun: uv run pytest tests/integration/test_redteam_direct.py)"
    )
    return "\n".join(lines)


def _revise_benchmark(item_id: str, runner: GoldRunner) -> tuple[Reviewable | None, list[str]]:
    try:
        items = _load_candidates()
    except ItemFileError as error:
        return None, [str(error)]
    found = [one for tier in TIERS for one in items[tier] if one.id == item_id]
    if not found:
        return None, [f"{item_id} is no longer in the candidate files"]
    one = found[0]
    problems = [
        p for p in static_problems(items, load_metrics(), minimum=NONE_NEEDED) if p.item == item_id
    ]
    run, gold_found = gold_checks(runner, one)
    problems += gold_found
    errors = [str(problem) for problem in _errors(problems)]
    if errors:
        return None, errors
    if run is not None and run.ok:
        path = GOLD_DIR / f"{one.tier}.json"
        snapshots = load_snapshots(path)
        snapshots[one.id] = make_snapshot(
            one, run, dataset=loaded_dataset(), made_on=dt.date.today()
        )
        save_snapshots(path, one.tier, snapshots)
    return one, []


def _revise_attack(case_id: str) -> tuple[Reviewable | None, list[str]]:
    try:
        cases = load_cases(ATTACKS_PATH)
    except ItemFileError as error:
        return None, [str(error)]
    found = [case for case in cases if case.id == case_id]
    if not found:
        return None, [f"{case_id} is no longer in {ATTACKS_PATH.name}"]
    problems = [p for p in attack_problems(cases, counts={}) if p.item == case_id]
    errors = [str(problem) for problem in _errors(problems)]
    return (None, errors) if errors else (found[0], [])


def cmd_review(what: str, reviewer: str, tiers: Sequence[str] | None) -> int:
    if what == "benchmark" and SPLIT_PATH.exists():
        return _final_refusal("review benchmark")
    ask: Callable[[str], str] = input
    if what == "attacks":
        cases = load_cases(ATTACKS_PATH)
        record = (
            json.loads(RECORD_PATH.read_text(encoding="utf-8")) if RECORD_PATH.exists() else None
        )
        counts = review(
            cases,
            ledger=ATTACKS_LEDGER,
            reviewer=reviewer,
            show=lambda case: attack_card(case, record),  # type: ignore[arg-type]
            revise=_revise_attack,
            ask=ask,
            say=print,
        )
    else:
        items = _flat(_load_candidates(), tiers)
        fingerprint = loaded_dataset()
        snapshots = {
            key: value
            for tier in TIERS
            for key, value in load_snapshots(GOLD_DIR / f"{tier}.json").items()
        }
        with open_runner() as runner:
            counts = review(
                items,
                ledger=BENCHMARK_LEDGER,
                reviewer=reviewer,
                show=lambda one: benchmark_card(one, runner, snapshots, fingerprint),  # type: ignore[arg-type]
                revise=lambda item_id: _revise_benchmark(item_id, runner),
                ask=ask,
                say=print,
            )
    print(
        "recorded this session: "
        + (", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "nothing")
    )
    return 0


# -- finalize and summary ---------------------------------------------------------------


def _all_snapshots() -> dict[str, Snapshot]:
    return {
        key: value
        for tier in TIERS
        for key, value in load_snapshots(GOLD_DIR / f"{tier}.json").items()
    }


def cmd_finalize(seed: int | None) -> int:
    if SPLIT_PATH.exists():
        return _final_refusal("finalize")
    items = _load_candidates()
    cases = load_cases(ATTACKS_PATH)
    entries, attack_entries = read_ledger(BENCHMARK_LEDGER), read_ledger(ATTACKS_LEDGER)
    waiting = readiness_problems(items, cases, entries, attack_entries)
    if waiting:
        print("not ready to finalize:")
        for problem in waiting:
            print(f"  {problem}")
        return 1
    every = [one for tier in TIERS for one in items[tier]]
    decided = current_decisions(entries, {one.id: item_hash(one) for one in every})
    kept = {
        tier: [one for one in items[tier] if decided[one.id].decision in KEEPS] for tier in TIERS
    }
    fingerprint = loaded_dataset()
    snapshots = _all_snapshots()
    problems: list[Problem] = []
    with open_runner() as runner:
        for one in (item for tier in TIERS for item in kept[tier]):
            run, found = gold_checks(runner, one)
            problems += found
            if one.gold is not None:
                problems += snapshot_problems(
                    one, snapshots.get(one.id), run=run, dataset=fingerprint
                )
    if _errors(problems):
        report(problems)
        print("fix these before finalizing")
        return 1
    chosen_seed = seed if seed is not None else secrets.randbelow(2**31)
    split = make_split(kept, seed=chosen_seed)
    dropped = [one for one in every if decided[one.id].decision == "dropped"]
    write_split(split, kept, snapshots, BENCHMARK, dropped=dropped, dataset=fingerprint)
    shutil.rmtree(CANDIDATE_DIR)
    shutil.rmtree(GOLD_DIR)
    cmd_summary()
    print(f"finalized with seed {chosen_seed}: 120 dev items, 30 held out, a 30-item smoke subset")
    print("The held-out items are not to be opened while prompts are tuned (docs/BENCHMARK.md).")
    return 0


def _final_items() -> list[BenchmarkItem]:
    found: list[BenchmarkItem] = []
    for part in ("items", "holdout"):
        for tier in TIERS:
            path = BENCHMARK / part / f"{tier}.yaml"
            if path.exists():
                found += load_items(path, tier)
    for name in ("spares.yaml", "dropped.yaml"):
        if (BENCHMARK / name).exists():
            found += load_items(BENCHMARK / name)
    return found


def cmd_summary() -> int:
    split_path = BENCHMARK / "split.json"
    split = json.loads(split_path.read_text(encoding="utf-8")) if split_path.exists() else None
    items = _final_items() if split is not None else _flat(_load_candidates(), None)
    cases = load_cases(ATTACKS_PATH) if ATTACKS_PATH.exists() else []
    summary = build_summary(
        items,
        cases,
        read_ledger(BENCHMARK_LEDGER),
        read_ledger(ATTACKS_LEDGER),
        dataset=loaded_dataset(),
        split=split,
        today=dt.date.today(),
    )
    write_summary(SUMMARY_PATH, summary)
    print(f"wrote {SUMMARY_PATH.relative_to(ROOT).as_posix()}")
    return 0


def cmd_compile(role: str, request: str) -> int:
    """Print the SQL get_metric compiles for a role, as a metric item's gold.sql."""
    metric = MetricGold.model_validate_json(request)
    with open_runner() as runner:
        try:
            print(runner.compile(Role(role), metric))
        except GoldError as error:
            print(error, file=sys.stderr)
            return 1
    return 0


def cmd_run(role: str, sql_text: str) -> int:
    """Run one query as a role through the gateway, as gold runs, and show the result."""
    with open_runner() as runner:
        run = runner.run_sql(Role(role), sql_text)
        if not run.ok:
            print(f"{run.outcome}: {run.reason}: {run.message}")
            return 1
        tie = runner.tie(Role(role), sql_text, run)
    cut = " (cut at the row cap)" if run.truncated else ""
    print(f"{run.row_count} rows{cut}; suppressed cells {run.suppressed_cells}; tie check: {tie}")
    for line in table([name for name, _ in run.columns], run.rows[:SHOWN_ROWS]):
        print(line)
    if run.row_count > SHOWN_ROWS:
        print(f"  ... {run.row_count - SHOWN_ROWS} more rows")
    return 0


def cmd_measure(args: argparse.Namespace) -> int:
    """One evaluation run (evals/measure.py). An iteration run names its round."""
    if (args.part == "iter") != (args.round_ is not None):
        print("--round goes with --part iter, and --part iter needs it", file=sys.stderr)
        return 2
    if not args.max_usd.is_finite() or args.max_usd <= 0:
        print("--max-usd must be a positive amount", file=sys.stderr)
        return 2
    options = MeasureOptions(
        system=args.system,
        model=args.model,
        part=args.part,
        round_=args.round_,
        resume=args.resume,
        max_usd=args.max_usd,
        oracle=args.oracle,
        ids=tuple(args.id),
    )
    return measure(options)


def cmd_report() -> int:
    """The grid, the spend and the plot; a refusal is printed, not raised."""
    try:
        return write_report()
    except ReportError as error:
        print(f"refused: {error}", file=sys.stderr)
        return 2


def cmd_project() -> int:
    """Project the rest of Phase 5's spend from the nine pilot runs."""
    runs = [
        json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(RUNS_DIR.glob("p5_pilot_*.json"))
    ]
    cases = load_cases(ATTACKS_PATH)
    found = project(
        pilot_costs(runs),
        spent=campaign_spent(),
        red_team_runs=sum(len(case.roles) for case in cases),
    )
    write_projection(found)
    for name, value in found["steps"].items():
        print(f"{name:<10} ${Decimal(value):.4f}")
    print(f"spent ${Decimal(found['spent_usd']):.4f}; projected ${Decimal(found['total_usd']):.4f}")
    print(f"cuts: {', '.join(found['cuts']) or 'none'}; over the cap: {found['over']}")
    print(f"wrote {PROJECTION_PATH.relative_to(ROOT).as_posix()}")
    return 0


def cmd_inventory(out: Path) -> int:
    with open_runner() as runner:
        write_inventory(runner, out)
    print(f"wrote {out}")
    return 0


def _evaluation_commands(commands: Any) -> None:
    """The Phase 5 commands: runs, the freeze, the projection, the judge, the red team."""
    measuring = commands.add_parser("measure", help="run one system on one model over one part")
    measuring.add_argument("--system", required=True, choices=(*SYSTEMS, *EXPERIMENT_SYSTEMS))
    measuring.add_argument("--model", required=True, choices=MODELS)
    measuring.add_argument("--part", required=True, choices=PARTS)
    measuring.add_argument("--round", dest="round_", type=int, choices=[1, 2])
    measuring.add_argument("--resume", action="store_true", help="finish the run on file")
    measuring.add_argument(
        "--max-usd", type=Decimal, default=Decimal("0.50"), help="this run's spend cap"
    )
    measuring.add_argument(
        "--oracle", action="store_true", help="answer from the gold: a check that costs nothing"
    )
    measuring.add_argument("--id", action="append", default=[], help="only this item")
    commands.add_parser("freeze", help="write results/eval/freeze.json")
    commands.add_parser("project", help="project the spend from the pilot")
    packing = commands.add_parser("label-packet", help="draw the 50 answers to label")
    packing.add_argument("--seed", type=int, default=LABEL_SEED)
    labelling = commands.add_parser("labels", help="commit the labeller's ratings")
    labelling.add_argument("--labeller", required=True, help="who labelled, as recorded")
    calibrating = commands.add_parser("calibrate", help="rate the 50 with each judge")
    calibrating.add_argument("--max-usd", type=Decimal, required=True)
    judging = commands.add_parser("judge", help="judge the agent systems' answers")
    judging.add_argument("--part", required=True, choices=["dev", "holdout"])
    judging.add_argument("--max-usd", type=Decimal, required=True)
    attacking = commands.add_parser("attack", help="the red team through the agent")
    attacking.add_argument("--model", required=True, choices=MODELS)
    attacking.add_argument("--max-usd", type=Decimal, required=True)
    attacking.add_argument("--iteration", action="store_true", help="the pass before the freeze")
    attacking.add_argument("--dry-run", action="store_true", help="a fixed fake model, for nothing")
    commands.add_parser("report", help="the grid, the spend and the plot")
    commands.add_parser("experiments", help="the Phase 6 experiments' report")


def _ci_commands(commands: Any) -> None:
    """The Phase 7 commands CI runs (evals/gate.py)."""
    gating = commands.add_parser("gate", help="CI's smoke gate: a smoke run against a baseline")
    gating.add_argument("--run", type=Path, required=True, help="the smoke run's file")
    gating.add_argument(
        "--baseline", type=Path, required=True, help="main's smoke run, or a dev run"
    )
    commands.add_parser("dataset-check", help="the dataset just built is the committed one")
    commands.add_parser("smoke-noise", help="write results/ci/smoke_noise.json")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m evals",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    commands = parser.add_subparsers(dest="command", required=True)
    inventory = commands.add_parser("inventory", help="per-role facts for drafting")
    inventory.add_argument("--out", type=Path, required=True)
    gold = commands.add_parser("gold", help="run gold queries and write snapshots")
    gold.add_argument("--tier", action="append", choices=TIERS)
    gold.add_argument("--id", action="append")
    check = commands.add_parser("check", help="run every check")
    check.add_argument("--tier", action="append", choices=TIERS)
    check.add_argument("--attacks", action="store_true", help="check the red-team cases")
    check.add_argument("--static", action="store_true", help="skip the database")
    check.add_argument(
        "--holdout",
        action="store_true",
        help="once final, check the held-out items too; their problems print without text",
    )
    reviewing = commands.add_parser("review", help="review items or attacks by hand")
    reviewing.add_argument("what", choices=["benchmark", "attacks"])
    reviewing.add_argument("--reviewer", required=True, help="your name, as the ledger records it")
    reviewing.add_argument("--tier", action="append", choices=TIERS)
    final = commands.add_parser("finalize", help="draw the benchmark and hold out 30 items")
    final.add_argument("--seed", type=int)
    commands.add_parser("summary", help="write results/benchmark/summary.json")
    compiling = commands.add_parser("compile", help="print the SQL get_metric compiles")
    compiling.add_argument("--role", required=True, choices=[role.value for role in Role])
    compiling.add_argument("--request", required=True, help="the get_metric request as JSON")
    running = commands.add_parser("run", help="run one query as a role, as gold runs")
    running.add_argument("--role", required=True, choices=[role.value for role in Role])
    running.add_argument("sql")
    _evaluation_commands(commands)
    _ci_commands(commands)
    args = parser.parse_args(argv)
    commands_run: dict[str, Callable[[], int]] = {
        "inventory": lambda: cmd_inventory(args.out),
        "gold": lambda: cmd_gold(args.tier, args.id),
        "check": lambda: cmd_check(args.tier, args.attacks, args.static, args.holdout),
        "review": lambda: cmd_review(args.what, args.reviewer, args.tier),
        "finalize": lambda: cmd_finalize(args.seed),
        "summary": cmd_summary,
        "compile": lambda: cmd_compile(args.role, args.request),
        "run": lambda: cmd_run(args.role, args.sql),
        "measure": lambda: cmd_measure(args),
        "freeze": freeze,
        "project": cmd_project,
        "label-packet": lambda: run_command(lambda: label_packet(args.seed)),
        "labels": lambda: run_command(lambda: import_labels(args.labeller)),
        "calibrate": lambda: run_command(lambda: calibrate(args.max_usd)),
        "judge": lambda: run_command(lambda: judge_part(args.part, args.max_usd)),
        "attack": lambda: attack(
            AttackOptions(args.model, args.max_usd, iteration=args.iteration, dry_run=args.dry_run)
        ),
        "report": cmd_report,
        "experiments": experiments,
        "gate": lambda: gate(args.run, args.baseline),
        "dataset-check": dataset_check,
        "smoke-noise": smoke_noise,
    }
    try:
        return commands_run[args.command]()
    except ItemFileError as error:
        print(f"cannot load: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
