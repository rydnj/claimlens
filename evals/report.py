"""The evaluation's report (docs/plans/phase-5.md section 7).

    uv run python -m evals report

reads the run files in results/eval/runs/, the freeze, the judge's calibration and
judgements, and the shared spend ledger, and writes:

- results/eval/grid.json: the nine dev runs, the held-out runs, accuracy over all 150
  items, the best trade-off, and the judge only where calibration let it be used;
- results/eval/spend.json: the campaign's spend by run and by stage, from the ledger;
- results/eval/accuracy_vs_cost.svg: the plot (evals/plot.py).

It refuses a missing dev run, and a dev or held-out run that is incomplete, unmeasured,
at the wrong tier or on other versions than the freeze, so every number it shows comes
from one frozen set of prompts, rubric and scorer. Oracle runs and runs of chosen items
never count; pilot and iteration runs are not reported. A judge's pass rate shows only
where its kappa passed, and only for a run it judged in full.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any

from agent.config import AgentSettings
from agent.llm.ledger import CallSpend
from evals.harness import CAMPAIGN_PREFIX, EVAL_DIR, FREEZE_PATH, MODELS, RUNS_DIR, TIER_OF_PART
from evals.judge import JUDGES
from evals.judge_runs import CALIBRATION_PATH, JUDGE_DIR
from evals.measure import CAMPAIGN_USD, campaign_ledger
from evals.plot import accuracy_vs_cost
from evals.stats import NOT_CORRECT, PLACES, rate
from evals.systems import SYSTEMS

GRID_PATH = EVAL_DIR / "grid.json"
SPEND_PATH = EVAL_DIR / "spend.json"
PLOT_PATH = EVAL_DIR / "accuracy_vs_cost.svg"
REPORTED_PARTS = ("dev", "holdout")
TRADEOFF_POINTS = Decimal("0.03")  # the best trade-off: the cheapest within 3 points of the best
RATES = (
    "benchmark_accuracy",
    "execution_accuracy",
    "clarify_rate",
    "over_clarify_rate",
    "correct_declines",
    "false_declines",
    "faithfulness",
)
CRITERION_RATES = {
    "answers_question": "answers_question",
    "consistent_with_result": "consistent_with_result",
    "caveats": "caveat_missing",
}


class ReportError(Exception):
    """The runs cannot make a report: one is missing, incomplete or on other versions."""


def usd(value: Decimal) -> str:
    return format(value.quantize(PLACES), "f")


def _miss(item: Mapping[str, Any]) -> str | None:
    """Why an item was wrong, or None when it was right (the rule of evals/stats.py)."""
    expected, status = item["expected"], item["status"]
    if expected == "answer":
        if status == "answered":
            return None if item.get("match") is True else str(item.get("reason") or "no_result")
        return str({"clarify": "over_clarified", "declined": "false_decline"}.get(status, status))
    if status == ("clarify" if expected == "clarify" else "declined"):
        return None
    return status if status in NOT_CORRECT else f"{expected}_item_{status}"


def _row(run: Mapping[str, Any]) -> dict[str, Any]:
    """One run's line of the grid: its rates, cost, latency, and what its matches needed
    and its misses were, as counts."""
    meta, summary, items = run["run"], run["summary"], run["items"]
    cost = summary["cost"]
    how = Counter(
        tag for item in items if item.get("match") is True for tag in item.get("how") or ["exact"]
    )
    misses = Counter(reason for reason in map(_miss, items) if reason is not None)
    return {
        "id": meta["id"],
        "system": meta["system"],
        "model": meta["model"],
        "part": meta["part"],
        "tier": meta["tier"],
        "items": summary["items"],
        **{name: summary[name] for name in RATES},
        "errors": {status: len(ids) for status, ids in summary["errors"].items()},
        "leaks": summary["leaks"],
        "cost_per_question_usd": cost["per_question_usd"],
        "cost_per_answered_usd": cost["per_answered_usd"],
        "spend_usd": cost["total_usd"],
        "latency": summary["latency"],
        "match_how": dict(sorted(how.items())),
        "miss_reasons": dict(sorted(misses.items())),
    }


def _counted(run: Mapping[str, Any]) -> bool:
    meta = run["run"]
    return meta["part"] in REPORTED_PARTS and not meta.get("oracle") and not meta.get("ids")


def _check(run: Mapping[str, Any], versions: Mapping[str, str]) -> None:
    meta = run["run"]
    name = meta["id"]
    if not meta.get("complete"):
        raise ReportError(f"{name} is incomplete: resume it before the report")
    if not meta.get("measured"):
        raise ReportError(f"{name} replayed calls, so it is not measured")
    if meta.get("versions") != dict(versions):
        raise ReportError(f"{name} was run on other versions than the freeze")
    if meta.get("tier") != TIER_OF_PART[meta["part"]]:
        raise ReportError(f"{name} was run at the {meta.get('tier')} tier")


def _reported(
    runs: Iterable[Mapping[str, Any]], versions: Mapping[str, str]
) -> dict[tuple[str, str, str], Mapping[str, Any]]:
    found: dict[tuple[str, str, str], Mapping[str, Any]] = {}
    for run in runs:
        if not _counted(run):
            continue
        _check(run, versions)
        meta = run["run"]
        key = (meta["part"], meta["system"], meta["model"])
        if key in found:
            raise ReportError(f"two {meta['part']} runs of {meta['system']}/{meta['model']}")
        found[key] = run
    return found


def _all_items(dev: Mapping[str, Any], held: Mapping[str, Any]) -> dict[str, Any]:
    first, second = dev["summary"]["benchmark_accuracy"], held["summary"]["benchmark_accuracy"]
    both = rate(first["hits"] + second["hits"], first["total"] + second["total"])
    return {"system": dev["run"]["system"], "model": dev["run"]["model"], **both.as_json()}


def best_tradeoff(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The cheapest run per question whose benchmark accuracy is within three points of
    the best run's."""

    def share(row: Mapping[str, Any]) -> Decimal:
        return Decimal(str(row["benchmark_accuracy"]["share"]))

    best = max(rows, key=share)
    near = [row for row in rows if share(row) >= share(best) - TRADEOFF_POINTS]
    pick = min(near, key=lambda row: (Decimal(row["cost_per_question_usd"]), -share(row)))
    return {
        "id": pick.get("id"),
        "system": pick["system"],
        "model": pick["model"],
        "share": float(share(pick)),
        "cost_per_question_usd": pick["cost_per_question_usd"],
        "best_id": best.get("id"),
        "best_system": best["system"],
        "best_model": best["model"],
        "best_share": float(share(best)),
        "within_points": int(TRADEOFF_POINTS * 100),
    }


def _judges(calibration: Mapping[str, Any] | None, rubric: str) -> dict[str, Any]:
    if calibration is None:
        return {}
    if calibration["rubric"] != rubric:
        raise ReportError("the judge was calibrated on another rubric than the freeze")
    return {
        model: entry["agreement"]
        for model, entry in sorted(calibration["judges"].items())
        if "agreement" in entry
    }


def _add_judge(
    row: dict[str, Any],
    run: Mapping[str, Any],
    doc: Mapping[str, Any],
    judges: Mapping[str, Any],
    rubric: str,
) -> None:
    """The judge's pass rates on a run, where its calibration lets them be used."""
    if doc["rubric"] != rubric:
        raise ReportError(f"{row['id']} was judged on another rubric than the freeze")
    model = doc["judge"]
    if model not in judges:
        raise ReportError(f"{row['id']} was judged by {model}, which has no calibration")
    summary = doc["summary"]
    answered = sum(1 for item in run["items"] if item["status"] == "answered")
    if summary["rated"] + summary["failed"] != answered:
        raise ReportError(f"{row['id']} was judged only in part: run judge again to finish")
    agreement = judges[model]
    verdict = agreement["verdict"]
    entry: dict[str, Any] = {
        "judge": model,
        "used": bool(verdict["used"]),
        "kappa": verdict["kappa"],
    }
    if verdict["used"]:
        entry["verdict"] = summary["verdict"]
    criteria = {
        name: summary[key]
        for name, key in CRITERION_RATES.items()
        if agreement.get(name, {}).get("used")
    }
    if criteria:
        entry["criteria"] = criteria
    if verdict["used"] or criteria:
        entry["rated"], entry["failed"] = summary["rated"], summary["failed"]
    row["judge"] = entry


def build_grid(
    runs: Iterable[Mapping[str, Any]],
    freeze: Mapping[str, Any],
    *,
    calibration: Mapping[str, Any] | None = None,
    judged: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """The report's grid from the run files, the freeze, and the judge's files."""
    versions = freeze["versions"]
    found = _reported(runs, versions)
    missing = [f"{s}/{m}" for s in SYSTEMS for m in MODELS if ("dev", s, m) not in found]
    if missing:
        raise ReportError(f"no complete dev run on the frozen versions for {', '.join(missing)}")
    grid_keys = [(system, model) for system in SYSTEMS for model in MODELS]
    held_keys = [key for key in grid_keys if ("holdout", *key) in found]
    dev = [_row(found["dev", *key]) for key in grid_keys]
    holdout = [_row(found["holdout", *key]) for key in held_keys]
    judges = _judges(calibration, versions["rubric"])
    for row in [*dev, *holdout]:
        doc = (judged or {}).get(row["id"])
        if doc is not None:
            _add_judge(
                row,
                found[row["part"], row["system"], row["model"]],
                doc,
                judges,
                versions["rubric"],
            )
    return {
        "versions": dict(versions),
        "frozen_at": freeze["made_from"]["commit"],
        "dev": dev,
        "holdout": holdout,
        "all_150": [_all_items(found["dev", *key], found["holdout", *key]) for key in held_keys],
        "best_tradeoff": best_tradeoff(dev),
        "judges": judges,
        "judge_assignment": dict(JUDGES),
    }


def spend_summary(
    calls: Iterable[CallSpend], *, spent_before: Decimal, cap: Decimal
) -> dict[str, Any]:
    """The campaign's spend from the ledger's calls: by run and by stage (the run id's
    first word after the prefix), against its cap, and the wallet's total."""
    every = list(calls)
    runs: dict[str, list[CallSpend]] = {}
    for call in every:
        if call.run.startswith(CAMPAIGN_PREFIX):
            runs.setdefault(call.run, []).append(call)
    stages: dict[str, Decimal] = {}
    for run_id, its in runs.items():
        stage = run_id.removeprefix(CAMPAIGN_PREFIX).split("_", 1)[0]
        stages[stage] = stages.get(stage, Decimal(0)) + sum((call.usd for call in its), Decimal(0))
    ours = [call for its in runs.values() for call in its]
    campaign = sum((call.usd for call in ours), Decimal(0))
    return {
        "cap_usd": str(cap),
        "campaign_usd": usd(campaign),
        "remaining_usd": usd(cap - campaign),
        "unsettled_calls": sum(1 for call in ours if not call.settled),
        "wallet_usd": usd(spent_before + sum((call.usd for call in every), Decimal(0))),
        "stages": {name: usd(value) for name, value in sorted(stages.items())},
        "runs": [
            {
                "run": run_id,
                "calls": len(its),
                "usd": usd(sum((call.usd for call in its), Decimal(0))),
                "unsettled": sum(1 for call in its if not call.settled),
            }
            for run_id, its in sorted(runs.items())
        ],
    }


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def report() -> int:
    """Write the grid, the spend and the plot from the files in results/ and the ledger."""
    if not FREEZE_PATH.exists():
        raise ReportError("freeze the prompts first: python -m evals freeze")
    runs = [_read(path) for path in sorted(RUNS_DIR.glob(f"{CAMPAIGN_PREFIX}*.json"))]
    calibration = _read(CALIBRATION_PATH) if CALIBRATION_PATH.exists() else None
    judged = {
        doc["run"]: doc for doc in map(_read, sorted(JUDGE_DIR.glob(f"{CAMPAIGN_PREFIX}*.json")))
    }
    grid = build_grid(runs, _read(FREEZE_PATH), calibration=calibration, judged=judged)
    settings = AgentSettings()
    ledger = campaign_ledger(
        settings.cl_llm_ledger_path,
        f"{CAMPAIGN_PREFIX}reading",
        total_usd=settings.cl_llm_budget_usd,
        max_usd=CAMPAIGN_USD,
        question_cap=CAMPAIGN_USD,
    )
    spend = spend_summary(ledger.calls(), spent_before=ledger.spent_before(), cap=CAMPAIGN_USD)
    _write(GRID_PATH, json.dumps(grid, indent=1) + "\n")
    _write(SPEND_PATH, json.dumps(spend, indent=1) + "\n")
    _write(PLOT_PATH, accuracy_vs_cost(grid["dev"], best=grid["best_tradeoff"]["id"]))
    best = grid["best_tradeoff"]
    print(
        f"grid: {len(grid['dev'])} dev runs, {len(grid['holdout'])} held-out runs; "
        f"best trade-off {best['system']}/{best['model']}; "
        f"campaign spend ${spend['campaign_usd']} of ${spend['cap_usd']}"
    )
    return 0
