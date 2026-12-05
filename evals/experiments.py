"""The Phase 6 experiments' report (docs/plans/phase-6.md section 3; docs/OBSERVABILITY.md).

    uv run python -m evals experiments

Each experiment compares two runs of the full agent on the 120 dev items, at the standard
tier, one question at a time, on Phase 5's frozen prompts. One arm of each is a Phase 5
run, as Phase 3's plan said:

- caching: before, `agent_uncached` on gpt-6-luna, whose prompts never match the
  provider's cache; after, Phase 5's full agent on gpt-6-luna.
- routing: before, Phase 5's full agent on gpt-6.1-terra; after, `agent_routed`, which
  classifies on gpt-6-luna and sends only the questions it labels hard to gpt-6.1-terra.

Every figure comes from the two run files (results/eval/runs/): accuracy with its Wilson
interval, cost per question, the cached share of input tokens, latency, and for routing
the questions that reached the strong model. A saving counts only when the after arm's
accuracy is at most three points below the before arm's, the rule Phase 5's best
trade-off used. Nothing is written while a run is missing, incomplete or unmeasured, or
while the two runs differ in prompts, scorer or items.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any

from evals.harness import RUNS_DIR, run_id_for
from evals.items import ROOT
from evals.stats import rate, summarize
from evals.systems import FULL_AGENT

EXPERIMENTS_DIR = ROOT / "results" / "experiments"
GATE_POINTS = 3
CAVEAT = (
    "Each experiment's Phase 5 arm ran before its new partner, and before Langfuse was set "
    "up; results/experiments/ gives each run's date and commit. Cost and accuracy compare "
    "well across that gap. Latency less so: the provider's speed varies over a day, and "
    "the new runs shared the machine with Langfuse."
)
GATE_RULE = (
    f"A saving counts only when the after arm's benchmark accuracy is at most {GATE_POINTS} "
    "points below the before arm's, the rule Phase 5's best trade-off used "
    "(docs/plans/phase-6.md section 3)."
)


# Scorer versions that score as another does. Commit 99d7c50 recorded each question's
# models inside Scorer.score, whose source the version hashes, and changed nothing else,
# so its two runs score as the freeze's scorer (D221; the proof is
# tests/unit/test_evals_experiments.py). Later code records the models beside the scorer.
SAME_SCORING: dict[str, str] = {"20f895eaca88": "ab932b3babd6"}


def _scoring(run: Mapping[str, Any]) -> str | None:
    version = (run.get("versions") or {}).get("scorer")
    return SAME_SCORING.get(version, version) if version else None


@dataclass(frozen=True)
class Experiment:
    """One change measured: the run without it and the run with it."""

    name: str
    change: str
    before: str
    after: str


EXPERIMENTS: tuple[Experiment, ...] = (
    Experiment(
        name="caching",
        change="OpenAI's prompt caching of each role's fixed prompt prefix, against prompts "
        "that start with a line of their own so the cache never matches",
        before=run_id_for("dev", "agent_uncached", "gpt-6-luna"),
        after=run_id_for("dev", "agent", "gpt-6-luna"),
    ),
    Experiment(
        name="routing",
        change="routing by the classify step's own difficulty label: classify on "
        "gpt-6-luna, then plan and answer hard questions with gpt-6.1-terra and easy ones "
        "with gpt-6-luna, against gpt-6.1-terra for every call",
        before=run_id_for("dev", "agent", "gpt-6.1-terra"),
        after=run_id_for("dev", "agent_routed", "gpt-6.1-terra"),
    ),
)


def run_problems(doc: Mapping[str, Any]) -> list[str]:
    """Why a run file cannot be an arm: it must be a complete, measured run of the full
    agent on the whole dev part, at the standard tier, one question at a time, from a
    tree that matched its commit."""
    run = doc["run"]
    checks = (
        (run.get("complete") is True, "is not complete"),
        (run.get("measured") is True, "is not measured"),
        (not run.get("oracle"), "is an oracle run"),
        (not run.get("ids"), "is a run of chosen items"),
        (run.get("dirty") is False, "ran from a tree that differs from its commit"),
        (run.get("part") == "dev", "is not on the dev part"),
        (run.get("tier") == "standard", "is not at the standard tier"),
        (run.get("concurrency") == 1, "did not ask one at a time"),
        (run.get("system") in FULL_AGENT, "is not the full agent"),
    )
    return [f"{run['id']} {problem}" for ok, problem in checks if not ok]


def pair_problems(before: Mapping[str, Any], after: Mapping[str, Any]) -> list[str]:
    """Why two runs cannot be compared: either is no arm, or they differ in prompts,
    scorer or items."""
    problems = run_problems(before) + run_problems(after)
    first, second = before["run"], after["run"]
    if first.get("prompt_version") != second.get("prompt_version"):
        problems.append("the two runs ran different prompts")
    if _scoring(first) != _scoring(second):
        problems.append("the two runs were scored by different scorers")
    if sorted(one["id"] for one in before["items"]) != sorted(one["id"] for one in after["items"]):
        problems.append("the two runs asked different items")
    return problems


def _strong(records: Sequence[Mapping[str, Any]], hard: Mapping[str, str] | None) -> Any:
    """For a routed run, how many questions reached its model for hard questions."""
    if hard is None:
        return None
    model = hard["plan"]
    reached = sum(1 for one in records if model in (one.get("models") or ()))
    return {"model": model, "questions": rate(reached, len(records)).as_json()}


def arm(doc: Mapping[str, Any]) -> dict[str, Any]:
    """One run's figures, from its records."""
    run = doc["run"]
    asked = [one for one in doc["items"] if one["status"] != "not_run"]
    summary = summarize(doc["items"])
    input_tokens = sum(int(one.get("input_tokens") or 0) for one in asked)
    cached = sum(int(one.get("cached_tokens") or 0) for one in asked)
    settings = run.get("settings") or {}
    hard = settings.get("hard_models")
    return {
        "run": run["id"],
        "system": run["system"],
        "models": settings.get("models"),
        "hard_models": hard,
        "date": run["date"],
        "commit": run["commit"],
        "campaign_cap_usd": settings.get("campaign_cap_usd"),
        "accuracy": summary["benchmark_accuracy"],
        "cost_total_usd": summary["cost"]["total_usd"],
        "cost_per_question_usd": summary["cost"]["per_question_usd"],
        "input_tokens": input_tokens,
        "cached_tokens": cached,
        "cached_share": round(cached / input_tokens, 4) if input_tokens else None,
        "latency_p50_s": summary["latency"]["p50_s"],
        "latency_p95_s": summary["latency"]["p95_s"],
        "sent_to_strong": _strong(asked, hard),
    }


def _seconds(after: float | None, before: float | None) -> float | None:
    return None if after is None or before is None else round(after - before, 3)


def compared(before: Mapping[str, Any], after: Mapping[str, Any]) -> dict[str, Any]:
    """The change from the before arm to the after arm, and whether its saving counts."""
    old, new = before["accuracy"], after["accuracy"]
    change = Fraction(new["hits"], new["total"]) - Fraction(old["hits"], old["total"])
    within = change >= -Fraction(GATE_POINTS, 100)
    old_cost = Decimal(before["cost_per_question_usd"])
    new_cost = Decimal(after["cost_per_question_usd"])
    saving = (old_cost - new_cost) / old_cost
    return {
        "accuracy_change_points": round(float(change) * 100, 1),
        "within_gate": within,
        "saving_share": round(float(saving), 4),
        "saving_counts": within and saving > 0,
        "latency_p50_change_s": _seconds(after["latency_p50_s"], before["latency_p50_s"]),
        "latency_p95_change_s": _seconds(after["latency_p95_s"], before["latency_p95_s"]),
    }


def experiment_record(
    experiment: Experiment, before: Mapping[str, Any], after: Mapping[str, Any]
) -> dict[str, Any]:
    first, second = arm(before), arm(after)
    return {
        "experiment": experiment.name,
        "change": experiment.change,
        "part": "dev",
        "tier": "standard",
        "items": len(before["items"]),
        "prompt_version": before["run"]["prompt_version"],
        "gate": {"max_accuracy_drop_points": GATE_POINTS, "rule": GATE_RULE},
        "before": first,
        "after": second,
        "result": compared(first, second),
        "caveat": CAVEAT,
    }


def _load(runs_dir: Path, run_id: str) -> dict[str, Any] | None:
    path = runs_dir / f"{run_id}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def write_experiments(runs_dir: Path = RUNS_DIR, out_dir: Path = EXPERIMENTS_DIR) -> list[str]:
    """Write each experiment's file; the problems instead, and nothing written, when a
    pair cannot be compared."""
    problems: list[str] = []
    found: list[dict[str, Any]] = []
    for experiment in EXPERIMENTS:
        before, after = _load(runs_dir, experiment.before), _load(runs_dir, experiment.after)
        missing = [
            f"{run_id} has no run file"
            for run_id, doc in ((experiment.before, before), (experiment.after, after))
            if doc is None
        ]
        if before is None or after is None:
            problems += missing
            continue
        pair = pair_problems(before, after)
        problems += [f"{experiment.name}: {problem}" for problem in pair]
        if not pair:
            found.append(experiment_record(experiment, before, after))
    if problems:
        return problems
    out_dir.mkdir(parents=True, exist_ok=True)
    for record in found:
        text = json.dumps(record, indent=1) + "\n"
        (out_dir / f"{record['experiment']}.json").write_text(text, encoding="utf-8", newline="\n")
    return []


def _line(record: Mapping[str, Any]) -> str:
    before, after, result = record["before"], record["after"], record["result"]
    verdict = "the saving counts" if result["saving_counts"] else "no saving counts"
    return (
        f"{record['experiment']}: accuracy {before['accuracy']['share']:.3f} -> "
        f"{after['accuracy']['share']:.3f} ({result['accuracy_change_points']:+.1f} points); "
        f"cost per question ${before['cost_per_question_usd']} -> "
        f"${after['cost_per_question_usd']} ({result['saving_share']:.1%} saved); {verdict}"
    )


def experiments(runs_dir: Path = RUNS_DIR, out_dir: Path = EXPERIMENTS_DIR) -> int:
    """`python -m evals experiments`: 0 when both files are written, 2 when a pair
    cannot be compared."""
    problems = write_experiments(runs_dir, out_dir)
    if problems:
        for problem in problems:
            print(f"cannot compare: {problem}")
        return 2
    for experiment in EXPERIMENTS:
        path = out_dir / f"{experiment.name}.json"
        print(f"{_line(json.loads(path.read_text(encoding='utf-8')))}; wrote {path.name}")
    return 0
