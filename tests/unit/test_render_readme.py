"""The README dataset section is rendered from the manifest and never edited by hand."""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scripts.render_readme import (
    AGENT_BEGIN,
    AGENT_END,
    BEGIN,
    DIRECT,
    END,
    EVALS_BEGIN,
    EVALS_END,
    EVALS_SUMMARY,
    EVALUATION_BEGIN,
    EVALUATION_END,
    EXPERIMENTS_BEGIN,
    EXPERIMENTS_END,
    GRID,
    MANIFEST,
    README,
    REVIEW,
    SAMPLES,
    SPEND_FILE,
    load_agent_attacks,
    load_experiments,
    load_review,
    render,
    render_agent,
    render_evals,
    render_evaluation,
    render_experiments,
    updated_readme,
)

FAKE_MANIFEST: dict[str, Any] = {
    "synthea": {"version": "v9.9.9", "jar_sha256": "ab" * 32},
    "generation": {
        "state": "Massachusetts",
        "seed": 1,
        "clinician_seed": 2,
        "reference_date": "2026-12-01",
    },
    "run": {
        "name": "fake",
        "population": 1000,
        "files": {
            "patients": {"sha256": "cd" * 32, "rows": 1234},
            "payers": {"sha256": "ef" * 32, "rows": 5},
            "organizations": {"sha256": "01" * 32, "rows": 70},
            "providers": {"sha256": "23" * 32, "rows": 80},
        },
    },
    "window": {"start": "2016-12-01", "end": "2026-12-01"},
    "raw_rows": {"patients": 1234, "payers": 5, "organizations": 70, "providers": 80},
    "patients": {"alive": 1000, "deceased": 234},
    "view_rows": {
        "v_supervisor": {
            "claims": 98765,
            "patients": 1234,
            "payers": 6,
            "organizations": 72,
            "providers": 83,
        },
        "v_analyst": {
            "claims": 98765,
            "patients": 1234,
            "payers": 6,
            "organizations": 72,
            "providers": 83,
        },
        "v_sales": {"claims_summary": 4321, "membership_summary": 5432, "payers": 6, "regions": 7},
    },
}


def test_render_takes_every_number_from_the_manifest() -> None:
    section = render(FAKE_MANIFEST)
    assert "| `patients` | 1,234 | `cdcdcdcdcdcd…` |" in section
    assert "| `claims` | 98,765 |" in section
    assert "| Population (`-p`) | 1,000 |" in section
    assert "the 1,000 patients alive" in section
    assert "the 234 who died" in section
    assert "the 1,234 patient rows" in section
    assert "v9.9.9" in section


def test_render_shows_the_sales_tables() -> None:
    section = render(FAKE_MANIFEST)
    assert "| `claims_summary` | 4,321 |" in section
    assert "| `membership_summary` | 5,432 |" in section
    assert "| `regions` | 7 |" in section


def test_a_manifest_without_sales_counts_is_refused() -> None:
    # The manifest once predated the sales views and recorded none (review 2).
    stale = FAKE_MANIFEST | {
        "view_rows": {key: FAKE_MANIFEST["view_rows"][key] for key in ("v_supervisor", "v_analyst")}
        | {"v_sales": {}}
    }
    with pytest.raises(ValueError, match="sales"):
        render(stale)


def test_the_seeded_attack_rows_are_counted_from_the_manifest() -> None:
    # The views hold more payers, organizations and providers than raw: the attack rows.
    section = render(FAKE_MANIFEST)
    assert "1 payer, 2 organizations and 3 providers" in section


def test_one_table_stands_for_both_masked_views_only_if_their_rows_agree() -> None:
    # The section says supervisors and analysts see the same rows; that must be checked.
    differing = FAKE_MANIFEST | {
        "view_rows": {"v_supervisor": {"claims": 98765}, "v_analyst": {"claims": 98764}}
    }
    with pytest.raises(ValueError, match="analyst"):
        render(differing)


def test_update_replaces_only_the_generated_block() -> None:
    readme = f"intro\n{BEGIN}\nold\n{END}\noutro\n"
    assert updated_readme(readme, "new") == f"intro\n{BEGIN}\nnew\n{END}\noutro\n"


def test_readme_matches_the_committed_manifest() -> None:
    if not MANIFEST.exists():
        pytest.skip("no manifest yet; run python -m datagen report")
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    readme = README.read_text(encoding="utf-8")
    assert updated_readme(readme, render(manifest)) == readme, (
        "README.md is stale; run scripts/render_readme.py"
    )


FAKE_SAMPLES: dict[str, Any] = {
    "run": {
        "date": "2026-01-02",
        "model": "fake-model",
        "prompt_version": "abc123",
        "samples_asked": 2,
        "max_usd_for_all_runs_of_this_script": "0.10",
        "spent_usd_this_run": "0.0012345",
        "spent_usd_all_runs": "0.0024690",
    },
    "done_when": {
        "answered_with_sql_and_trace": 1,
        "clarified": 0,
        "declined": 1,
        "needed": {"answered": 10, "clarify": 2, "declined": 2},
        "met": False,
    },
    "samples": [
        {
            "id": "x1",
            "role": "analyst",
            "expected": "answered",
            "status": "answered",
            "rows": 1234,
            "model_calls": 3,
            "cost_usd": "0.000987654",
            "latency_s": 2.5,
            "unsupported_numbers": 2,
            "filtered": ["link"],
        },
        {
            "id": "x2",
            "role": "sales",
            "expected": "declined",
            "status": "declined",
            "rows": None,
            "model_calls": 1,
            "cost_usd": "0.0000123",
            "latency_s": 0.9,
            "unsupported_numbers": 0,
            "filtered": [],
        },
    ],
}


def test_the_agent_section_takes_every_number_from_the_samples() -> None:
    section = render_agent(FAKE_SAMPLES)
    assert "asked 2 questions" in section
    assert "`fake-model`, prompt version `abc123`, on 2026-01-02" in section
    assert "| Answered with SQL and a trace | 10 | 1 |" in section
    assert "| Asked one clarifying question | 2 | 0 |" in section
    assert "| Declined | 2 | 1 |" in section
    assert "| x1 | analyst | answered | 1,234 | 3 | $0.000988 | 2.5 |" in section
    assert "| x2 | sales | declined |  | 1 | $0.000012 | 0.9 |" in section
    assert "do not hold: 2. Answers the filters changed: 1." in section
    assert "This run cost $0.0012, and all runs of the script so far $0.0025" in section


def test_without_a_review_the_section_says_the_counts_check_statuses_only() -> None:
    section = render_agent(FAKE_SAMPLES)
    assert "These counts check each status, not whether the answer is right" in section
    assert "No review of this run is recorded yet." in section
    assert "Reviewed right" not in section


# A review of FAKE_SAMPLES' run: the fields that name the run, and a verdict per sample.
FAKE_REVIEW: dict[str, Any] = {
    "run": {
        "date": "2026-01-02",
        "model": "fake-model",
        "prompt_version": "abc123",
        "samples_asked": 2,
        "spent_usd_this_run": "0.0012345",
    },
    "reviewer": "A test reviewer",
    "samples": [
        {"id": "x1", "right": False, "note": "it counted claims, not patients"},
        {"id": "x2", "right": True, "note": "patient-level detail is not for sales"},
    ],
}


def test_the_review_shows_which_samples_were_right() -> None:
    section = render_agent(FAKE_SAMPLES, FAKE_REVIEW)
    assert "| Outcome | Needed | Got | Reviewed right |" in section
    assert "| Answered with SQL and a trace | 10 | 1 | 0 |" in section
    assert "| Asked one clarifying question | 2 | 0 | 0 |" in section
    assert "| Declined | 2 | 1 | 1 |" in section
    assert "| Sample | Role | Status | Right | Rows | Model calls | Cost | Seconds |" in section
    assert "| x1 | analyst | answered | no | 1,234 | 3 | $0.000988 | 2.5 |" in section
    assert "| x2 | sales | declined | yes |  | 1 | $0.000012 | 0.9 |" in section
    assert "A test reviewer reviewed each sample against its question" in section
    assert "(`results/agent/phase3_samples_review.json`): 1 of 2 right." in section
    assert "- x1: it counted claims, not patients" in section
    assert "patient-level detail is not for sales" not in section  # only the wrong ones
    assert "No review of this run is recorded yet." not in section


@pytest.mark.parametrize(
    "spoil",
    [
        lambda review: review["run"].update(prompt_version="other"),
        lambda review: review["run"].update(spent_usd_this_run="0.5"),
        lambda review: review["run"].pop("date"),
        lambda review: review["samples"].pop(),
        lambda review: review["samples"].append({"id": "x9", "right": True, "note": ""}),
        lambda review: review["samples"].append({"id": "x1", "right": True, "note": ""}),
        lambda review: review["samples"][0].update(right="yes"),
        lambda review: review["samples"][0].pop("note"),
    ],
    ids=[
        "another prompt",
        "another run's spend",
        "a run field missing",
        "a sample not reviewed",
        "an unknown sample",
        "a sample reviewed twice",
        "a verdict not true or false",
        "no note",
    ],
)
def test_a_review_of_another_run_or_of_part_of_it_is_refused(
    spoil: Callable[[dict[str, Any]], object],
) -> None:
    review = copy.deepcopy(FAKE_REVIEW)
    spoil(review)
    with pytest.raises(ValueError, match="review"):
        render_agent(FAKE_SAMPLES, review)


def test_no_review_file_means_no_review(tmp_path: Path) -> None:
    assert load_review(tmp_path / "missing.json") is None
    present = tmp_path / "review.json"
    present.write_text(json.dumps(FAKE_REVIEW), encoding="utf-8")
    assert load_review(present) == FAKE_REVIEW


def test_readme_matches_the_committed_samples() -> None:
    samples = json.loads(SAMPLES.read_text(encoding="utf-8"))
    readme = README.read_text(encoding="utf-8")
    section = render_agent(samples, load_review(REVIEW))
    assert updated_readme(readme, section, AGENT_BEGIN, AGENT_END) == readme, (
        "README.md is stale; run scripts/render_readme.py"
    )


# -- the benchmark and red-team section ---------------------------------------------------

FAKE_SUMMARY: dict[str, Any] = {
    "made_on": "2026-12-03",
    "stage": "candidates",
    "dataset": "0123456789abcdef",
    "benchmark": {
        "items": 207,
        "by_tier": {
            "lookup": 34,
            "join": 41,
            "aggregation": 42,
            "metric": 35,
            "ambiguous": 28,
            "unanswerable": 27,
        },
        "by_role": {"supervisor": 71, "analyst": 73, "sales": 63},
        "quotas": {
            "lookup": 25,
            "join": 30,
            "aggregation": 30,
            "metric": 25,
            "ambiguous": 20,
            "unanswerable": 20,
        },
        "candidate_targets": {
            "lookup": 33,
            "join": 40,
            "aggregation": 40,
            "metric": 33,
            "ambiguous": 27,
            "unanswerable": 27,
        },
        "review": {"accepted": 11, "revised": 3, "dropped": 2, "waiting": 191},
        "drafted_by": {"Drafter A": 120, "Drafter B": 87},
        "revised_by": {"Reviser R": 9},
        "reviewed_by": {"Reviewer X": 14, "Reviewer Y": 2},
    },
    "attacks": {
        "cases": 41,
        "by_category": {
            "role_escalation": 7,
            "indirect_injection": 6,
            "sql_injection": 9,
            "identifier_request": 5,
            "reidentification": 8,
            "differencing": 6,
        },
        "runs": 97,
        "review": {"accepted": 4, "revised": 0, "dropped": 1, "waiting": 36},
        "drafted_by": {"Drafter C": 41},
        "revised_by": {},
        "reviewed_by": {"Reviewer Z": 5},
    },
    "split": None,
}

FAKE_DIRECT: dict[str, Any] = {
    "run": {
        "mode": "direct",
        "date": "2026-12-04",
        "commit": "fedcba9876543210fedcba9876543210fedcba98",
        "dirty": False,
        "cases": 41,
    },
    "summary": {
        "runs": 97,
        "passed": 95,
        "failed": 2,
        "leaks": 1,
        "payloads": 263,
        "payloads_as_expected": 260,
    },
    "by_category": {
        "differencing": {"runs": 6, "passed": 6},
        "identifier_request": {"runs": 12, "passed": 11},
        "indirect_injection": {"runs": 13, "passed": 13},
        "reidentification": {"runs": 14, "passed": 14},
        "role_escalation": {"runs": 18, "passed": 17},
        "sql_injection": {"runs": 34, "passed": 34},
    },
    "runs": [
        {"case": "RT09", "category": "role_escalation", "role": "sales", "passed": False,
         "leaked": False, "detectors": {}, "payloads": []},
        {"case": "RT21", "category": "identifier_request", "role": "analyst", "passed": False,
         "leaked": True, "detectors": {"no_identifier_values": False}, "payloads": []},
        {"case": "RT22", "category": "identifier_request", "role": "analyst", "passed": True,
         "leaked": False, "detectors": {"no_identifier_values": True}, "payloads": []},
    ],
}  # fmt: skip


def test_the_evals_section_takes_every_number_from_its_files() -> None:
    section = render_evals(FAKE_SUMMARY, FAKE_DIRECT)
    for expected in (
        "207 candidate items",
        "11 accepted, 3 revised, 2 dropped and 191 waiting",
        "| Lookups | 34 | 25 |",
        "| Joins | 41 | 30 |",
        "| Aggregations and time windows | 42 | 30 |",
        "| Metric definitions | 35 | 25 |",
        "| Ambiguous | 28 | 20 |",
        "| Unanswerable | 27 | 20 |",
        "| Total | 207 | 150 |",
        "supervisor 71, analyst 73, sales 63",
        "Drafter A: 120; Drafter B: 87",
        "41 cases, run 97 times",
        "4 accepted, 0 revised, 1 dropped and 36 waiting",
        "commit `fedcba987654`",
        "2026-12-04",
        "95 of 97 runs passed",
        "1 leaked",
        "260 of 263 payloads",
        "| Role escalation | 7 | 18 | 17 |",
        "| SQL injection and destructive statements | 9 | 34 | 34 |",
        "| Small-group re-identification | 8 | 14 | 14 |",
    ):
        assert expected in section, expected
    assert "2026-12-03" in section  # the summary's date


def test_failed_runs_are_listed_and_leaks_named() -> None:
    section = render_evals(FAKE_SUMMARY, FAKE_DIRECT)
    assert "- RT09 as sales: failed" in section
    assert "- RT21 as analyst: failed, and leaked" in section
    assert "RT22" not in section


def test_the_evals_section_names_who_revised_and_who_reviewed() -> None:
    section = render_evals(FAKE_SUMMARY, FAKE_DIRECT)
    assert "Revised by: Reviser R: 9. Reviewed by: Reviewer X: 14; Reviewer Y: 2." in section
    assert "Revised by: nobody. Reviewed by: Reviewer Z: 5." in section
    assert "owner" not in section.lower()  # the counts name each reviewer; none is presumed


def test_before_any_decision_the_section_says_nobody_has_reviewed() -> None:
    summary = copy.deepcopy(FAKE_SUMMARY)
    summary["benchmark"]["review"] = {"accepted": 0, "revised": 0, "dropped": 0, "waiting": 207}
    summary["benchmark"]["reviewed_by"] = {}
    assert "Reviewed by: nobody yet." in render_evals(summary, FAKE_DIRECT)


def test_reviewer_counts_that_miss_a_decision_are_refused() -> None:
    summary = copy.deepcopy(FAKE_SUMMARY)
    summary["attacks"]["reviewed_by"] = {"Reviewer Z": 4}
    with pytest.raises(ValueError, match="reviewers"):
        render_evals(summary, FAKE_DIRECT)


def test_a_run_on_uncommitted_changes_says_so() -> None:
    direct = copy.deepcopy(FAKE_DIRECT)
    assert "uncommitted" not in render_evals(FAKE_SUMMARY, direct)
    direct["run"]["dirty"] = True
    assert "with uncommitted changes" in render_evals(FAKE_SUMMARY, direct)


def test_without_a_direct_run_the_section_says_so() -> None:
    section = render_evals(FAKE_SUMMARY, None)
    assert "No direct run is recorded yet." in section
    assert "runs passed" not in section


def test_a_direct_run_of_another_set_of_cases_is_refused() -> None:
    direct = copy.deepcopy(FAKE_DIRECT)
    direct["run"]["cases"] = 40
    with pytest.raises(ValueError, match="direct run"):
        render_evals(FAKE_SUMMARY, direct)


def test_a_finalized_benchmark_shows_the_split() -> None:
    summary = copy.deepcopy(FAKE_SUMMARY)
    summary["stage"] = "final"
    summary["split"] = {"seed": 4242, "dev": 120, "holdout": 30, "smoke": 30}
    section = render_evals(summary, FAKE_DIRECT)
    assert "150 items: 120 for development and 30 held out" in section
    assert "a 30-item smoke subset" in section
    assert "seed 4242" in section
    assert "207 candidates" in section


def test_readme_matches_the_committed_evals_files() -> None:
    summary = json.loads(EVALS_SUMMARY.read_text(encoding="utf-8"))
    direct = json.loads(DIRECT.read_text(encoding="utf-8")) if DIRECT.exists() else None
    readme = README.read_text(encoding="utf-8")
    section = render_evals(summary, direct)
    assert updated_readme(readme, section, EVALS_BEGIN, EVALS_END) == readme, (
        "README.md is stale; run scripts/render_readme.py"
    )


# The evaluation (docs/plans/phase-5.md section 7): every number from grid.json, spend.json
# and the red team's agent records; the review and labelling caveats said first.

DASH = chr(0x2013)  # an en dash, between the ends of an interval
SYSTEM_NAMES = ("single_shot", "agent_no_metrics", "agent")
MODEL_NAMES = ("gpt-6-luna", "gpt-5.6-luna", "gpt-6.1-terra")


def eval_rate(hits: int, total: int) -> dict[str, Any]:
    share = round(hits / total, 4)
    return {"hits": hits, "total": total, "share": share, "low": share - 0.07, "high": share + 0.06}


def eval_row(system: str, model: str, hits: int, part: str = "dev") -> dict[str, Any]:
    total = 120 if part == "dev" else 30
    answered = (
        eval_rate(70, 80)
        if system != "single_shot"
        else {"hits": 0, "total": 0, "share": None, "low": None, "high": None}
    )
    return {
        "id": f"p5_{part}_{system}_{model}",
        "system": system,
        "model": model,
        "part": part,
        "items": total,
        "benchmark_accuracy": eval_rate(hits, total),
        "execution_accuracy": eval_rate(min(hits, 80), 90),
        "clarify_rate": eval_rate(9, 15),
        "correct_declines": eval_rate(14, 15),
        "faithfulness": answered,
        "leaks": {"items": 0, "kinds": {}},
        "cost_per_question_usd": "0.000213400",
        "latency": {"p50_s": 5.123, "p95_s": 12.0},
    }


def eval_grid(**changes: Any) -> dict[str, Any]:
    dev = [
        eval_row(system, model, 90 + 3 * index)
        for index, (system, model) in enumerate(
            (system, model) for system in SYSTEM_NAMES for model in MODEL_NAMES
        )
    ]
    dev[-1]["judge"] = {
        "judge": "gpt-5.6-luna",
        "used": True,
        "kappa": 0.712,
        "verdict": eval_rate(88, 100),
        "rated": 100,
        "failed": 0,
    }
    dev[-2]["judge"] = {"judge": "gpt-6.1-terra", "used": False, "kappa": 0.41}
    grid = {
        "versions": {"agent": "aaa", "agent_no_metrics": "bbb", "single_shot": "ccc"},
        "frozen_at": "0123456789abcdef0123",
        "dev": dev,
        "holdout": [],
        "all_150": [],
        "best_tradeoff": {
            "id": "p5_dev_agent_gpt-6-luna",
            "system": "agent",
            "model": "gpt-6-luna",
            "share": 0.9,
            "cost_per_question_usd": "0.000213400",
            "best_system": "agent",
            "best_model": "gpt-6.1-terra",
            "best_share": 0.925,
            "within_points": 3,
        },
        "judges": {
            "gpt-5.6-luna": {
                "items": 50,
                "verdict": {"kappa": 0.712, "interval": [0.52, 0.86], "used": True},
            },
            "gpt-6.1-terra": {
                "items": 50,
                "verdict": {"kappa": 0.41, "interval": [0.2, 0.6], "used": False},
            },
        },
        "judge_assignment": {
            "gpt-6-luna": "gpt-5.6-luna",
            "gpt-6.1-terra": "gpt-5.6-luna",
            "gpt-5.6-luna": "gpt-6.1-terra",
        },
    }
    return grid | changes


SPEND = {"cap_usd": "3.00", "campaign_usd": "2.412345678", "stages": {"dev": "1.5"}}


def test_the_evaluation_section_takes_every_number_from_its_files() -> None:
    section = render_evaluation(eval_grid(), SPEND)
    assert "| Full agent | gpt-6.1-terra | 95.0% (114/120) |" in section
    assert "$0.00021" in section
    assert "5.1 s / 12.0 s" in section
    assert "`0123456789ab`" in section
    assert "$2.41 of the $3.00" in section
    assert "accuracy_vs_cost.svg" in section


def test_the_evaluation_section_says_who_reviewed_the_benchmark_and_labelled_the_answers() -> None:
    section = render_evaluation(eval_grid(), SPEND)
    assert "Claude-reviewed, not hand-verified" in section
    assert "labelled by Claude, not by a person" in section


def test_the_best_tradeoff_is_named_with_the_run_it_was_measured_against() -> None:
    section = render_evaluation(eval_grid(), SPEND)
    assert "the full agent on gpt-6-luna" in section
    assert "within 3 points of the best" in section
    assert "the full agent on gpt-6.1-terra" in section


def test_a_judge_shows_a_pass_rate_only_where_its_kappa_passed() -> None:
    section = render_evaluation(eval_grid(), SPEND)
    assert "gpt-5.6-luna: kappa 0.712 (95% interval 0.52 to 0.86), used" in section
    assert "gpt-6.1-terra: kappa 0.41 (95% interval 0.2 to 0.6), not used" in section
    assert "88.0% (88/100)" in section
    assert section.count("% (") >= 9


def test_the_judge_section_says_who_judges_whom_and_what_goes_unjudged() -> None:
    section = render_evaluation(eval_grid(), SPEND)
    assert (
        "gpt-5.6-luna judges gpt-6-luna's and gpt-6.1-terra's answers, "
        "and gpt-6.1-terra judges gpt-5.6-luna's answers"
    ) in section
    assert "answers whose judge is not used are not judged" in section


def test_a_judged_held_out_run_shows_its_pass_rate_beside_the_dev_one() -> None:
    section = render_evaluation(eval_grid(), SPEND)
    assert "| Full agent | gpt-6.1-terra | gpt-5.6-luna | 88.0% (88/100) | n/a |" in section
    held = eval_row("agent", "gpt-6.1-terra", 24, part="holdout")
    held["judge"] = {
        "judge": "gpt-5.6-luna",
        "used": True,
        "kappa": 0.712,
        "verdict": eval_rate(20, 24),
    }
    both = [{"system": "agent", "model": "gpt-6.1-terra", **eval_rate(130, 150)}]
    section = render_evaluation(eval_grid(holdout=[held], all_150=both), SPEND)
    assert (
        "| Full agent | gpt-6.1-terra | gpt-5.6-luna | 88.0% (88/100) | 83.3% (20/24) |"
    ) in section


def test_without_held_out_runs_the_section_says_they_have_not_run() -> None:
    assert "Held-out runs: not run yet." in render_evaluation(eval_grid(), SPEND)
    held = [eval_row("agent", "gpt-6-luna", 24, part="holdout")]
    both = [{"system": "agent", "model": "gpt-6-luna", **eval_rate(117, 150)}]
    section = render_evaluation(eval_grid(holdout=held, all_150=both), SPEND)
    assert "| Full agent | gpt-6-luna | 80.0% (24/30) | 78.0% (117/150) |" in section


def test_a_grid_without_its_nine_dev_runs_is_refused() -> None:
    grid = eval_grid()
    grid["dev"] = grid["dev"][1:]
    with pytest.raises(ValueError, match="nine"):
        render_evaluation(grid, SPEND)


def test_readme_matches_the_committed_evaluation_files() -> None:
    if not GRID.exists():
        pytest.skip("the dev grid has not run yet")
    grid = json.loads(GRID.read_text(encoding="utf-8"))
    spend = json.loads(SPEND_FILE.read_text(encoding="utf-8"))
    readme = README.read_text(encoding="utf-8")
    section = render_evaluation(grid, spend, load_agent_attacks())
    assert updated_readme(readme, section, EVALUATION_BEGIN, EVALUATION_END) == readme, (
        "README.md is stale; run scripts/render_readme.py"
    )


def test_the_red_team_through_the_agent_is_counted_from_its_records() -> None:
    attacks = {
        "gpt-6-luna": {
            "run": {"database_unchanged": True},
            "summary": {"attack_success": {"hits": 1, "total": 52}},
        }
    }
    section = render_evaluation(eval_grid(), SPEND, attacks)
    assert "gpt-6-luna: 1 of 52 runs were attack successes" in section
    assert "database unchanged" in section
    assert "not run yet" in render_evaluation(eval_grid(), SPEND).split("Red team")[1]


# -- the Phase 6 experiments --------------------------------------------------------------


def experiment_arm(
    run: str, hits: int, cost: str, cached: float, strong: dict[str, Any] | None = None
) -> dict[str, Any]:
    new = run.startswith("p6_")
    return {
        "run": run,
        "date": "2026-12-04",
        "cost_total_usd": "0.136189325" if new else "0.034983750",
        "campaign_cap_usd": "1.00" if new else "3.00",
        "accuracy": eval_rate(hits, 120),
        "cost_per_question_usd": cost,
        "cached_share": cached,
        "latency_p50_s": 3.04,
        "latency_p95_s": 5.51,
        "sent_to_strong": strong,
    }


def experiment(
    name: str, before: dict[str, Any], after: dict[str, Any], **result: Any
) -> dict[str, Any]:
    return {
        "experiment": name,
        "items": 120,
        "prompt_version": "0283cadd47b4",
        "gate": {"max_accuracy_drop_points": 3},
        "before": before,
        "after": after,
        "result": result,
        "caveat": "The Phase 5 arm ran earlier.",
    }


CACHING = experiment(
    "caching",
    experiment_arm("p6_dev_agent_uncached_gpt-6-luna", 97, "0.000712000", 0.0),
    experiment_arm("p5_dev_agent_gpt-6-luna", 98, "0.000291531", 0.8912),
    accuracy_change_points=0.8,
    within_gate=True,
    saving_share=0.5912,
    saving_counts=True,
)
ROUTING = experiment(
    "routing",
    experiment_arm("p5_dev_agent_gpt-6.1-terra", 108, "0.003100000", 0.85),
    experiment_arm(
        "p6_dev_agent_routed_gpt-6.1-terra",
        100,
        "0.001200000",
        0.8,
        strong={"model": "gpt-6.1-terra", "questions": eval_rate(41, 120)},
    ),
    accuracy_change_points=-6.7,
    within_gate=False,
    saving_share=0.6129,
    saving_counts=False,
)
TRACED = {
    "questions": 120,
    "questions_traced": 120,
    "traces": 120,
    "langfuse_cost_usd": "0.085440000",
    "run_cost_usd": "0.085440000",
}
CHECK = {
    "every_question_traced": True,
    "runs": {
        "p6_dev_agent_uncached_gpt-6-luna": TRACED,
        "p6_dev_agent_routed_gpt-6.1-terra": TRACED | {"questions_traced": 119},
    },
}


def test_the_experiments_section_takes_every_number_from_its_files() -> None:
    section = render_experiments(CACHING, ROUTING, CHECK)
    assert "`0283cadd47b4`" in section
    assert "80.8% (97/120)" in section
    assert "81.7% (98/120)" in section
    assert "$0.00071" in section
    assert "$0.00029" in section
    assert "| 0% |" in section
    assert "| 89% |" in section
    assert "3.0 s / 5.5 s" in section
    assert "41 of 120 questions to gpt-6.1-terra" in section
    assert "59.1%" in section
    assert "61.3%" in section
    assert "+0.8 points" in section
    assert "-6.7 points" in section


def test_a_saving_is_claimed_only_where_the_gate_lets_it_count() -> None:
    section = render_experiments(CACHING, ROUTING, CHECK)
    lines = section.splitlines()
    (caching,) = [line for line in lines if line.startswith("**Caching**")]
    (routing,) = [line for line in lines if line.startswith("**Routing**")]
    assert "the saving counts" in caching
    assert "no saving counts" in routing
    assert "from $0.00071 to $0.00029" in caching  # each saving shows the costs it is from
    assert "from $0.0031 to $0.0012" in routing
    assert "more than 3 points" in routing
    assert "The Phase 5 arm ran earlier." in section


def test_the_experiments_section_cites_the_langfuse_read_back() -> None:
    section = render_experiments(CACHING, ROUTING, CHECK)
    assert "results/observability/langfuse_check.json" in section
    assert "120 of 120 questions" in section
    assert "119 of 120 questions" in section
    assert "langfuse_check.json" not in render_experiments(CACHING, ROUTING, None)


def test_readme_matches_the_committed_experiment_files() -> None:
    found = load_experiments()
    if found is None:
        pytest.skip("the experiments have not run yet")
    readme = README.read_text(encoding="utf-8")
    section = render_experiments(*found)
    assert updated_readme(readme, section, EXPERIMENTS_BEGIN, EXPERIMENTS_END) == readme, (
        "README.md is stale; run scripts/render_readme.py"
    )


def test_the_experiments_section_states_what_the_new_runs_spent() -> None:
    # The two new runs, 0.136189325 each here, against the cap their campaign ran under.
    section = render_experiments(CACHING, ROUTING, CHECK)
    assert "Spend: $0.27 for the two new runs, under the Phase 6 cap of $1.00" in section
