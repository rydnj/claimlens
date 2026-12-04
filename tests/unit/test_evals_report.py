"""The evaluation's report (evals/report.py; docs/plans/phase-5.md section 7): the grid
of the nine dev runs and the held-out runs, all on the frozen versions, the best
trade-off, accuracy over all 150 items, and the judge only where calibration passed it.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import Any

import pytest

from agent.llm.ledger import CallSpend
from evals.harness import MODELS
from evals.judge import JUDGES
from evals.report import ReportError, best_tradeoff, build_grid, spend_summary
from evals.systems import SYSTEMS

VERSIONS = {"agent": "a", "agent_no_metrics": "b", "single_shot": "c", "rubric": "r", "scorer": "s"}


def summary(hits: int, total: int, cost: str) -> dict[str, Any]:
    share = round(hits / total, 4)
    rate = {"hits": hits, "total": total, "share": share, "low": share - 0.05, "high": share + 0.05}
    return {
        "items": total,
        "benchmark_accuracy": rate,
        "execution_accuracy": rate,
        "clarify_rate": rate,
        "over_clarify_rate": rate,
        "correct_declines": rate,
        "false_declines": rate,
        "faithfulness": rate,
        "errors": {},
        "leaks": {"items": 0, "kinds": {}},
        "cost": {"total_usd": "1", "per_question_usd": cost, "per_answered_usd": cost},
        "latency": {"p50_s": 3.0, "p95_s": 6.0},
    }


def run(
    system: str, model: str, *, part: str = "dev", hits: int = 90, cost: str = "0.001", **meta: Any
) -> dict[str, Any]:
    total = 120 if part == "dev" else 30
    found: dict[str, Any] = {
        "id": f"p5_{part}_{system}_{model}",
        "system": system,
        "model": model,
        "part": part,
        "tier": "standard" if part == "dev" else "flex",
        "complete": True,
        "measured": True,
        "versions": dict(VERSIONS),
        "oracle": False,
        "ids": [],
    }
    items = [
        {
            "id": "L001",
            "expected": "answer",
            "status": "answered",
            "match": True,
            "how": ["tolerance"],
            "reason": "match",
        },
        {
            "id": "L002",
            "expected": "answer",
            "status": "answered",
            "match": False,
            "how": [],
            "reason": "values",
        },
    ]
    return {"run": found | meta, "summary": summary(hits, total, cost), "items": items}


def grid_runs(**changes: Any) -> list[dict[str, Any]]:
    return [run(system, model) for system in SYSTEMS for model in MODELS]


FREEZE = {"versions": dict(VERSIONS), "made_from": {"commit": "abc"}}


def test_the_grid_holds_the_nine_dev_runs_with_their_measures() -> None:
    grid = build_grid(grid_runs(), FREEZE)
    assert len(grid["dev"]) == 9
    first = grid["dev"][0]
    assert first["benchmark_accuracy"]["hits"] == 90
    assert first["cost_per_question_usd"] == "0.001"
    assert first["match_how"] == {"tolerance": 1}
    assert first["miss_reasons"] == {"values": 1}
    assert grid["holdout"] == []
    assert grid["all_150"] == []


def test_the_grid_records_who_judges_whom() -> None:
    assert build_grid(grid_runs(), FREEZE)["judge_assignment"] == JUDGES


def test_a_missing_dev_run_is_refused_by_name() -> None:
    runs = grid_runs()[1:]
    with pytest.raises(ReportError, match="single_shot/gpt-6-luna"):
        build_grid(runs, FREEZE)


@pytest.mark.parametrize(
    "meta",
    [{"complete": False}, {"measured": False}, {"versions": {**VERSIONS, "agent": "z"}}],
)
def test_an_incomplete_unmeasured_or_unfrozen_run_is_refused(meta: dict[str, Any]) -> None:
    runs = grid_runs()
    runs[0] = run("single_shot", "gpt-6-luna", **meta)
    with pytest.raises(ReportError):
        build_grid(runs, FREEZE)


def test_oracle_and_chosen_item_runs_never_count() -> None:
    runs = [
        *grid_runs(),
        run("agent", "gpt-6-luna", oracle=True),
        run("agent", "gpt-6-luna", ids=["L001"]),
    ]
    assert len(build_grid(runs, FREEZE)["dev"]) == 9


def test_held_out_runs_add_all_150_accuracy() -> None:
    held = run("agent", "gpt-6-luna", part="holdout", hits=24)
    grid = build_grid([*grid_runs(), held], FREEZE)
    assert len(grid["holdout"]) == 1
    (both,) = grid["all_150"]
    assert (both["system"], both["model"]) == ("agent", "gpt-6-luna")
    assert (both["hits"], both["total"]) == (90 + 24, 150)
    assert both["low"] < both["share"] < both["high"]


def test_the_best_tradeoff_is_the_cheapest_run_within_three_points_of_the_best() -> None:
    rows = [
        {
            "system": "agent",
            "model": "a",
            "benchmark_accuracy": {"share": 0.80},
            "cost_per_question_usd": "0.010",
        },
        {
            "system": "agent",
            "model": "b",
            "benchmark_accuracy": {"share": 0.78},
            "cost_per_question_usd": "0.002",
        },
        {
            "system": "agent",
            "model": "c",
            "benchmark_accuracy": {"share": 0.76},
            "cost_per_question_usd": "0.001",
        },
    ]
    found = best_tradeoff(rows)
    assert (found["model"], found["best_model"]) == ("b", "a")


def judged_doc(judge: str, *, hits: int, rated: int = 2) -> dict[str, Any]:
    """A judge's record of a run whose two items were both answered."""
    verdict = {"hits": hits, "total": rated, "share": hits / rated, "low": 0.1, "high": 0.9}
    return {
        "judge": judge,
        "rubric": "r",
        "summary": {"rated": rated, "failed": 0, "verdict": verdict},
    }


CALIBRATION = {
    "rubric": "r",
    "judges": {
        "gpt-5.6-luna": {
            "agreement": {
                "items": 50,
                "verdict": {"kappa": 0.71, "interval": [0.5, 0.85], "used": True},
            }
        },
        "gpt-6.1-terra": {
            "agreement": {
                "items": 50,
                "verdict": {"kappa": 0.41, "interval": [0.2, 0.6], "used": False},
            }
        },
    },
}


def test_the_judge_shows_only_where_calibration_passed() -> None:
    calibration = CALIBRATION
    judged = {
        "p5_dev_agent_gpt-6-luna": judged_doc("gpt-5.6-luna", hits=1),
        "p5_dev_agent_gpt-5.6-luna": judged_doc("gpt-6.1-terra", hits=2),
    }
    grid = build_grid(grid_runs(), FREEZE, calibration=calibration, judged=judged)
    rows = {row["id"]: row for row in grid["dev"]}
    assert rows["p5_dev_agent_gpt-6-luna"]["judge"]["verdict"]["hits"] == 1
    assert rows["p5_dev_agent_gpt-5.6-luna"]["judge"] == {
        "judge": "gpt-6.1-terra",
        "used": False,
        "kappa": 0.41,
    }
    assert "judge" not in rows["p5_dev_single_shot_gpt-6-luna"]
    assert grid["judges"]["gpt-6.1-terra"]["verdict"]["used"] is False


def test_spend_is_summed_by_run_and_stage_from_the_ledger() -> None:
    day = dt.date(2026, 12, 1)
    calls = [
        CallSpend(
            "a", "p5_pilot_agent_gpt-6-luna", day, "gpt-6-luna", "plan", Decimal("0.010"), True
        ),
        CallSpend(
            "b", "p5_pilot_agent_gpt-6-luna", day, "gpt-6-luna", "answer", Decimal("0.020"), True
        ),
        CallSpend(
            "c",
            "p5_judge_dev_agent_gpt-6-luna",
            day,
            "gpt-5.6-luna",
            "judge",
            Decimal("0.005"),
            False,
        ),
        CallSpend("d", "phase3_samples", day, "gpt-6-luna", "plan", Decimal("1.000"), True),
    ]
    spend = spend_summary(calls, spent_before=Decimal("0.02"), cap=Decimal("3.00"))
    assert spend["campaign_usd"] == "0.035000000"
    assert spend["cap_usd"] == "3.00"
    assert spend["stages"] == {"judge": "0.005000000", "pilot": "0.030000000"}
    assert {one["run"]: (one["calls"], one["usd"]) for one in spend["runs"]} == {
        "p5_judge_dev_agent_gpt-6-luna": (1, "0.005000000"),
        "p5_pilot_agent_gpt-6-luna": (2, "0.030000000"),
    }
    assert spend["unsettled_calls"] == 1
    assert spend["wallet_usd"] == "1.055000000"


def test_a_run_judged_only_in_part_is_refused() -> None:
    judged = {"p5_dev_agent_gpt-6-luna": judged_doc("gpt-5.6-luna", hits=1, rated=1)}
    with pytest.raises(ReportError, match="judged"):
        build_grid(grid_runs(), FREEZE, calibration=CALIBRATION, judged=judged)
