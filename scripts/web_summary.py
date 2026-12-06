"""Write the web's figures, web/lib/results-summary.json, from the files in results/.

The web's overview and evaluation pages show the dataset's size, what the benchmark asks,
each setup's accuracy, latency and cost, the leak count, the red team, the per-role
end-to-end run and the CI gate. Every one of those numbers comes from a file in results/
through this script, so none is typed by hand (CLAUDE.md), and a unit test holds the
committed file to a fresh build (tests/unit/test_web_summary.py). Only aggregates are read:
no benchmark item, held out or not, reaches the web.

    uv run python -m scripts.web_summary            # write it
    uv run python -m scripts.web_summary --check    # exit 1 when it is out of date
"""

from __future__ import annotations

import argparse
import json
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
SOURCES = (MANIFEST, BENCHMARK, GRID, REDTEAM, E2E_ROLES, LEAKY_CHANGE, GREEN)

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


def build() -> dict[str, Any]:
    """The web's figures, as the results files give them now."""
    return {
        "generated": GENERATED,
        "sources": [_relative(path) for path in SOURCES],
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
