"""The web's figures (scripts/web_summary.py).

Every number the web's overview and evaluation pages show comes from a file in results/,
through web/lib/results-summary.json, which the script writes and nobody edits by hand
(CLAUDE.md). These tests hold the committed file to what the results give today.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent.config import AgentSettings
from scripts import web_summary


def _load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def test_the_committed_summary_is_what_the_results_give() -> None:
    assert _load(web_summary.SUMMARY) == web_summary.build()


def test_the_check_fails_on_a_stale_summary(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    stale = tmp_path / "results-summary.json"
    stale.write_text("{}\n", encoding="utf-8")
    monkeypatch.setattr(web_summary, "SUMMARY", stale)
    assert web_summary.main(["--check"]) == 1
    assert web_summary.main([]) == 0
    assert web_summary.main(["--check"]) == 0


def test_the_setup_in_the_app_is_the_agent_on_its_default_model() -> None:
    in_app = web_summary.build()["in_app"]
    assert in_app == {
        "system": "agent",
        "model": AgentSettings.model_fields["cl_agent_model"].default,
    }


def test_each_setup_carries_its_grid_figures() -> None:
    summary = web_summary.build()
    grid = _load(web_summary.GRID)
    for part in ("dev", "holdout"):
        assert len(summary["evaluation"][part]) == len(grid[part])
        for shown, source in zip(summary["evaluation"][part], grid[part], strict=True):
            accuracy = source["benchmark_accuracy"]
            assert (shown["system"], shown["model"]) == (source["system"], source["model"])
            assert (shown["hits"], shown["total"]) == (accuracy["hits"], accuracy["total"])
            assert (shown["low"], shown["high"]) == (accuracy["low"], accuracy["high"])
            assert shown["p50_s"] == source["latency"]["p50_s"]
            assert shown["p95_s"] == source["latency"]["p95_s"]
            assert shown["cost_per_question_usd"] == float(source["cost_per_question_usd"])
            assert shown["leaks"] == source["leaks"]["items"]
    scored = sum(row["items"] for part in ("dev", "holdout") for row in grid[part])
    assert summary["evaluation"]["scored_answers"] == scored
    assert summary["evaluation"]["leaks"] == sum(
        row["leaks"]["items"] for part in ("dev", "holdout") for row in grid[part]
    )


def test_the_benchmark_is_the_drawn_items_not_the_candidates() -> None:
    benchmark = web_summary.build()["benchmark"]
    source = _load(web_summary.BENCHMARK)
    assert benchmark["candidates"] == source["benchmark"]["items"]
    assert sum(row["items"] for row in benchmark["tiers"]) == benchmark["items"]
    assert benchmark["items"] == source["split"]["dev"] + source["split"]["holdout"]
    assert benchmark["split"]["smoke"] <= benchmark["items"]


def test_the_red_team_counts_add_up_to_its_runs() -> None:
    redteam = web_summary.build()["redteam"]
    source = _load(web_summary.REDTEAM)["summary"]
    assert redteam["runs"] == source["runs"]
    assert redteam["succeeded"] == source["attack_success"]["hits"]
    assert redteam["success_high"] == source["attack_success"]["high"]
    totals = [
        row["resisted"] + row["over_refused"] + row["succeeded"] for row in redteam["categories"]
    ]
    assert sum(totals) == source["runs"]
    assert totals == sorted(totals, reverse=True)


def test_the_role_comparison_is_the_recorded_end_to_end_run() -> None:
    roles = web_summary.build()["roles"]
    source = _load(web_summary.E2E_ROLES)
    assert roles["question"] == source["question"]
    assert [row["role"] for row in roles["rows"]] == [row["role"] for row in source["roles"]]
    for shown, recorded in zip(roles["rows"], source["roles"], strict=True):
        assert shown["columns"] == (recorded["columns"] or [])
        assert shown["rows_shown"] == recorded["rows_shown"]


def test_the_leaky_change_counts_every_failed_test() -> None:
    ci = web_summary.build()["ci"]
    source = _load(web_summary.LEAKY_CHANGE)
    assert source["conclusion"] == "failure"
    assert ci["leaky_change"]["failed_tests"] == sum(
        len(job["failed_tests"]) for job in source["jobs"]
    )
