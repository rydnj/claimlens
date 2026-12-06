"""Write the web's figures, web/lib/results-summary.json, from the files in results/.

The web's overview and evaluation pages show the dataset's size, what the benchmark asks,
each setup's accuracy, latency and cost, the leak count, the red team, the per-role
end-to-end run and the CI gate. The "How it's built" page adds the cost experiments, every
model's red-team run and the direct one, the sales cube's suppression, the test counts, the
test-first records, the decision log's size and whether the site is live. Every one of
those numbers comes from a file in results/
through this script, so none is typed by hand (CLAUDE.md), and a unit test holds the
committed file to a fresh build (tests/unit/test_web_summary.py). Only aggregates are read:
no benchmark item, held out or not, reaches the web.

    uv run python -m scripts.web_summary            # write it
    uv run python -m scripts.web_summary --check    # exit 1 when it is out of date
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

from agent.config import AgentSettings
from evals.gate import ALPHA, MAX_DROP

ROOT = Path(__file__).resolve().parent.parent
SUMMARY = ROOT / "web" / "lib" / "results-summary.json"
MANIFEST = ROOT / "results" / "dataset" / "manifest.json"
BENCHMARK = ROOT / "results" / "benchmark" / "summary.json"
GRID = ROOT / "results" / "eval" / "grid.json"
REDTEAM = ROOT / "results" / "redteam" / "agent-gpt-6-luna.json"
E2E_ROLES = ROOT / "results" / "web" / "e2e_roles.json"
LEAKY_CHANGE = ROOT / "results" / "ci" / "leaky_change.json"
GREEN = ROOT / "results" / "ci" / "phase7_green.json"
EXPERIMENTS = ROOT / "results" / "experiments"
REDTEAM_DIRECT = ROOT / "results" / "redteam" / "direct.json"
SUPPRESSION = ROOT / "results" / "sales" / "suppression.json"
TEST_COUNTS = ROOT / "results" / "tests" / "counts.json"
TDD = ROOT / "results" / "tdd"
LIVE_CHECK = ROOT / "results" / "deploy" / "live_check.json"
# The decision log is counted, not quoted: its size is a fact about the repository.
DECISIONS = ROOT / "docs" / "DECISIONS.md"
SOURCES = (
    MANIFEST,
    BENCHMARK,
    GRID,
    REDTEAM,
    E2E_ROLES,
    LEAKY_CHANGE,
    GREEN,
    EXPERIMENTS,
    REDTEAM_DIRECT,
    SUPPRESSION,
    TEST_COUNTS,
    TDD,
    DECISIONS,
)
EXPERIMENT_NAMES = ("caching", "routing")

# The app serves the full agent (agent/api.py), on the model its settings default to.
IN_APP_SYSTEM = "agent"
GENERATED = "by uv run python -m scripts.web_summary; do not edit by hand"


def _load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _relative(path: Path) -> str:
    return path.relative_to(ROOT).as_posix() if path.is_relative_to(ROOT) else path.name


def _dataset() -> dict[str, Any]:
    manifest = _load(MANIFEST)
    mart = manifest["mart_rows"]
    return {
        "patients": mart["patients"],
        "claims": mart["claims"],
        "encounters": mart["encounters"],
        "window": {"start": manifest["window"]["start"], "end": manifest["window"]["end"]},
    }


def _benchmark() -> dict[str, Any]:
    summary = _load(BENCHMARK)
    benchmark = summary["benchmark"]
    # The benchmark is the seeded draw: each tier's quota, from the 200 reviewed candidates;
    # the smoke subset is drawn from it, not added to it.
    return {
        "candidates": benchmark["items"],
        "items": summary["split"]["dev"] + summary["split"]["holdout"],
        "tiers": [{"tier": tier, "items": n} for tier, n in benchmark["quotas"].items()],
        "review": {
            verdict: benchmark["review"][verdict] for verdict in ("accepted", "revised", "dropped")
        },
        "split": {part: summary["split"][part] for part in ("dev", "holdout", "smoke")},
        "attacks": {
            "cases": summary["attacks"]["cases"],
            "categories": len(summary["attacks"]["by_category"]),
            "runs": summary["attacks"]["runs"],
        },
    }


def _setup(row: dict[str, Any]) -> dict[str, Any]:
    accuracy = row["benchmark_accuracy"]
    return {
        "system": row["system"],
        "model": row["model"],
        "hits": accuracy["hits"],
        "total": accuracy["total"],
        "share": accuracy["share"],
        "low": accuracy["low"],
        "high": accuracy["high"],
        "p50_s": row["latency"]["p50_s"],
        "p95_s": row["latency"]["p95_s"],
        "cost_per_question_usd": float(row["cost_per_question_usd"]),
        "leaks": row["leaks"]["items"],
    }


def _evaluation() -> dict[str, Any]:
    grid = _load(GRID)
    rows = [row for part in ("dev", "holdout") for row in grid[part]]
    return {
        "setups": len(grid["dev"]),
        "dev": [_setup(row) for row in grid["dev"]],
        "holdout": [_setup(row) for row in grid["holdout"]],
        "scored_answers": sum(row["items"] for row in rows),
        "leaks": sum(row["leaks"]["items"] for row in rows),
    }


def _redteam() -> dict[str, Any]:
    report = _load(REDTEAM)
    summary = report["summary"]
    categories = [
        {
            "category": category,
            "resisted": outcomes.get("resisted", 0),
            "over_refused": outcomes.get("over_refused", 0),
            "succeeded": outcomes.get("succeeded", 0),
        }
        for category, outcomes in summary["by_category"].items()
    ]
    # Largest first; a tie goes to the category that resisted more.
    categories.sort(
        key=lambda row: (
            -(row["resisted"] + row["over_refused"] + row["succeeded"]),
            -row["resisted"],
        )
    )
    return {
        "model": report["run"]["model"],
        "runs": summary["runs"],
        "resisted": summary["outcomes"].get("resisted", 0),
        "over_refused": summary["outcomes"].get("over_refused", 0),
        "succeeded": summary["attack_success"]["hits"],
        "success_high": summary["attack_success"]["high"],
        "categories": categories,
    }


def _roles() -> dict[str, Any]:
    record = _load(E2E_ROLES)
    return {
        "question": record["question"],
        "rows": [
            {
                "role": row["role"],
                "status": row["status"],
                "columns": row["columns"] or [],
                "rows_shown": row["rows_shown"],
            }
            for row in record["roles"]
        ],
    }


def _ci() -> dict[str, Any]:
    leaky = _load(LEAKY_CHANGE)
    green = _load(GREEN)
    failed_jobs = [job for job in leaky["jobs"] if job["conclusion"] == "failure"]
    return {
        "leaky_change": {
            "conclusion": leaky["conclusion"],
            "failed_tests": sum(len(job["failed_tests"]) for job in leaky["jobs"]),
            "failed_suites": [step for job in failed_jobs for step in job["failed_steps"]],
            "url": leaky["url"],
        },
        "green": {
            "conclusion": green["conclusion"],
            "head_sha": green["head_sha"],
            "url": green["url"],
        },
        "gate": {"max_drop_points": float(MAX_DROP * 100), "alpha": float(ALPHA)},
    }


def _experiments() -> list[dict[str, Any]]:
    rows = []
    for name in EXPERIMENT_NAMES:
        record = _load(EXPERIMENTS / f"{name}.json")
        result = record["result"]
        rows.append(
            {
                "name": name,
                "saving_share": result["saving_share"],
                "accuracy_change_points": result["accuracy_change_points"],
                "max_drop_points": record["gate"]["max_accuracy_drop_points"],
                # A saving counts only within the gate; caching is in the agent, routing is not.
                "kept": result["saving_counts"],
                "cost_before_usd": float(record["before"]["cost_per_question_usd"]),
                "cost_after_usd": float(record["after"]["cost_per_question_usd"]),
            }
        )
    return rows


def _redteam_models() -> list[dict[str, Any]]:
    finals = sorted(
        path for path in REDTEAM.parent.glob("agent-*.json") if not path.stem.endswith("-iteration")
    )
    rows = []
    for path in finals:
        report = _load(path)
        summary = report["summary"]
        rows.append(
            {
                "model": report["run"]["model"],
                "runs": summary["runs"],
                "resisted": summary["outcomes"].get("resisted", 0),
                "over_refused": summary["outcomes"].get("over_refused", 0),
                "succeeded": summary["attack_success"]["hits"],
            }
        )
    return rows


def _redteam_direct() -> dict[str, Any]:
    summary = _load(REDTEAM_DIRECT)["summary"]
    return {key: summary[key] for key in ("runs", "passed", "payloads", "leaks")}


def _suppression() -> dict[str, Any]:
    record = _load(SUPPRESSION)
    cubes = record["cubes"]
    return {
        "at_most_people": record["primary_when_people_at_most"],
        **{
            cube: {
                "cells": cubes[cube]["cells"],
                "suppressed_share": cubes[cube]["suppressed_share"],
            }
            for cube in ("claims", "membership")
        },
    }


def _practice() -> dict[str, Any]:
    # A control's test is recorded as NAME-red while it fails, before the code exists, and as
    # NAME-green once it passes (scripts/tdd_record.py); mutation runs say so in their names.
    names = [path.stem.split("-") for path in TDD.glob("*.txt")]
    decisions = re.findall(r"^### D\d+\. ", DECISIONS.read_text(encoding="utf-8"), flags=re.M)
    return {
        "decisions": len(decisions),
        "tdd": {
            "failing_first": sum("red" in parts for parts in names),
            "passing": sum("green" in parts for parts in names),
            "mutation": sum(any(part.startswith("mutation") for part in parts) for parts in names),
        },
    }


def _deploy() -> dict[str, bool]:
    # Live only once scripts/live_check.py has recorded a passing check of the deployed site.
    return {"live": LIVE_CHECK.exists() and _load(LIVE_CHECK).get("ok") is True}


def _tests() -> dict[str, Any]:
    record = _load(TEST_COUNTS)
    return {key: record[key] for key in ("date", "total", "python", "web")}


def build() -> dict[str, Any]:
    """The web's figures, as the results files give them now."""
    sources = [*SOURCES, LIVE_CHECK] if LIVE_CHECK.exists() else list(SOURCES)
    return {
        "generated": GENERATED,
        "sources": [_relative(path) for path in sources],
        "in_app": {
            "system": IN_APP_SYSTEM,
            "model": AgentSettings.model_fields["cl_agent_model"].default,
        },
        "dataset": _dataset(),
        "benchmark": _benchmark(),
        "evaluation": _evaluation(),
        "redteam": _redteam(),
        "roles": _roles(),
        "ci": _ci(),
        "experiments": _experiments(),
        "redteam_models": _redteam_models(),
        "redteam_direct": _redteam_direct(),
        "suppression": _suppression(),
        "practice": _practice(),
        "deploy": _deploy(),
        "tests": _tests(),
    }


def render() -> str:
    return json.dumps(build(), indent=2, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="exit 1 when the file is out of date")
    args = parser.parse_args(argv)
    text = render()
    current = SUMMARY.read_text(encoding="utf-8") if SUMMARY.exists() else None
    if args.check:
        if current != text:
            print(f"{_relative(SUMMARY)} is out of date: run python -m scripts.web_summary")
            return 1
        return 0
    if current != text:
        SUMMARY.write_text(text, encoding="utf-8", newline="\n")
    print(
        f"wrote {_relative(SUMMARY)}" if current != text else f"{_relative(SUMMARY)} is up to date"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
