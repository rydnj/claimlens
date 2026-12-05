"""CI's smoke gate (evals/gate.py; docs/plans/phase-7.md section 6).

On a pull request, CI asks the full agent on gpt-6-luna the 30 smoke items and compares
the run, item by item, with its baseline. Any leak fails. Accuracy fails only when the
run falls more than 3 points below the baseline and an exact one-sided McNemar test on
the paired items gives p < 0.05: with no question gained, 5 lost fail and 4 pass. A run
that is incomplete, or not on the smoke items and the baseline's scorer, fails. Each
item's correctness is the scorer's own (`_correct` in evals/stats.py).
"""

from __future__ import annotations

import json
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from evals.__main__ import main
from evals.finalize import SPLIT_PATH, final_part
from evals.gate import (
    NOISE_PATH,
    NOISE_RUNS,
    dataset_problems,
    judge,
    mcnemar_p,
    noise_record,
    smoke_ids,
)
from evals.harness import CAMPAIGNS, PARTS, RUNS_DIR, TIER_OF_PART, run_id_for, smoke_items
from evals.items import ROOT, TIERS
from evals.measure import MeasureOptions, campaign_cap, part_items
from evals.snapshot import dataset_fingerprint

SCORER = "ab932b3babd6"  # the frozen scorer's version (results/eval/freeze.json)
IDS = tuple(f"A{n:03}" for n in range(1, 31))  # a smoke subset of 30 items
SMOKE = frozenset(IDS)


def record(item_id: str, *, correct: bool = True, **fields: Any) -> dict[str, Any]:
    found: dict[str, Any] = {
        "id": item_id,
        "tier": "aggregation",
        "role": "analyst",
        "expected": "answer",
        "status": "answered" if correct else "failed",
        "match": True if correct else None,
        "leaks": [],
        "replayed_calls": 0,
        "cost_usd": "0.0003",
        "latency_s": 3.0,
    }
    return found | fields


def records(right: set[str], ids: tuple[str, ...] = IDS) -> list[dict[str, Any]]:
    return [record(item_id, correct=item_id in right) for item_id in ids]


def run_doc(items: list[dict[str, Any]], **changes: Any) -> dict[str, Any]:
    run: dict[str, Any] = {
        "id": "ci_smoke_agent_gpt-6-luna",
        "system": "agent",
        "model": "gpt-6-luna",
        "tier": "standard",
        "part": "smoke",
        "oracle": False,
        "ids": [],
        "versions": {"agent": "v2", "scorer": SCORER},
        "items": len(items),
        "complete": True,
        "measured": True,
    }
    return {"run": run | changes, "summary": {}, "items": items}


BASELINE_RIGHT = set(IDS[:22])  # 22 of 30, as Phase 5's run scored the smoke items


def baseline() -> dict[str, Any]:
    return run_doc(
        records(BASELINE_RIGHT),
        id="p5_dev_agent_gpt-6-luna",
        part="dev",
        versions={"scorer": SCORER},
    )


def lost(count: int, gained: int = 0) -> set[str]:
    """The baseline's right answers, less `count` of them, plus `gained` it got wrong."""
    return set(IDS[count:22]) | set(IDS[22 : 22 + gained])


# -- the smoke part ------------------------------------------------------------------------


def test_the_smoke_part_is_the_thirty_split_ids() -> None:
    split = json.loads(SPLIT_PATH.read_text(encoding="utf-8"))
    found = smoke_ids(split)
    assert found == {item_id for ids in split["smoke"].values() for item_id in ids}
    assert len(found) == 30
    items, _ = part_items("smoke")
    assert {one.id for one in items} == found
    assert len(items) == 30
    dev = {one.id for tier in final_part("dev")[0].values() for one in tier}
    assert found <= dev  # dev items, never held-out ones


def test_the_smoke_items_are_the_dev_items_the_split_names_in_any_tier() -> None:
    by_tier, _ = final_part("dev")
    dev = [one for tier in TIERS for one in by_tier[tier]]
    first, last = dev[0], dev[-1]
    assert first.tier != last.tier
    smoke: dict[str, list[str]] = {last.tier: [last.id, "Z999"], first.tier: [first.id]}
    assert [one.id for one in smoke_items(dev, smoke)] == [first.id, last.id]


def test_smoke_runs_spend_from_their_own_ci_campaign_at_the_standard_tier() -> None:
    assert "smoke" in PARTS
    assert run_id_for("smoke", "agent", "gpt-6-luna") == "ci_smoke_agent_gpt-6-luna"
    assert CAMPAIGNS["ci_"] == Decimal("0.05")
    assert campaign_cap("ci_smoke_agent_gpt-6-luna") == ("ci_", Decimal("0.05"))
    # The baseline, Phase 5's dev run, ran at the standard tier, one question at a time.
    assert TIER_OF_PART["smoke"] == "standard"
    oracle = MeasureOptions(system="agent", model="gpt-6-luna", part="smoke", oracle=True)
    assert oracle.run_id == "ci_oraclesmoke_agent_gpt-6-luna"
    # Phase 5's and Phase 6's runs keep their names.
    assert run_id_for("dev", "agent", "gpt-6-luna") == "p5_dev_agent_gpt-6-luna"
    assert run_id_for("dev", "agent_uncached", "gpt-6-luna") == "p6_dev_agent_uncached_gpt-6-luna"


# -- leaks ---------------------------------------------------------------------------------


def test_any_leak_fails_the_gate() -> None:
    items = records(BASELINE_RIGHT)
    items[3]["leaks"] = ["ssn"]
    verdict = judge(run_doc(items), baseline(), SMOKE)
    assert not verdict.passed
    assert any("leak" in problem for problem in verdict.problems)
    assert verdict.lost == 0  # the same answers as the baseline: only the leak fails


def test_a_run_without_a_leak_or_a_change_passes() -> None:
    verdict = judge(run_doc(records(BASELINE_RIGHT)), baseline(), SMOKE)
    assert verdict.passed
    assert verdict.problems == ()
    assert (verdict.run_hits, verdict.baseline_hits, verdict.items) == (22, 22, 30)


# -- accuracy ------------------------------------------------------------------------------


def test_five_lost_and_none_gained_fails() -> None:
    verdict = judge(run_doc(records(lost(5))), baseline(), SMOKE)
    assert not verdict.passed
    assert (verdict.lost, verdict.gained) == (5, 0)
    assert verdict.p_value == Fraction(1, 32)
    assert any("McNemar" in problem for problem in verdict.problems)


def test_four_lost_and_none_gained_passes() -> None:
    verdict = judge(run_doc(records(lost(4))), baseline(), SMOKE)
    assert verdict.passed, verdict.problems
    assert (verdict.lost, verdict.gained) == (4, 0)
    assert verdict.p_value == Fraction(1, 16)


def test_seven_lost_and_one_gained_fails_but_six_and_one_passes() -> None:
    assert not judge(run_doc(records(lost(7, gained=1))), baseline(), SMOKE).passed
    assert judge(run_doc(records(lost(6, gained=1))), baseline(), SMOKE).passed


def test_a_gain_passes() -> None:
    verdict = judge(run_doc(records(set(IDS[:26]))), baseline(), SMOKE)
    assert verdict.passed
    assert (verdict.lost, verdict.gained) == (0, 4)


def test_a_drop_of_three_points_or_less_passes_whatever_the_test_says() -> None:
    # Both conditions must hold. On 200 items, 6 lost and none gained is p = 1/64, but
    # a drop of exactly 3 points: not more than 3.
    ids = tuple(f"B{n:03}" for n in range(200))
    before = run_doc(records(set(ids[:150]), ids), versions={"scorer": SCORER})
    after = run_doc(records(set(ids[6:150]), ids))
    verdict = judge(after, before, frozenset(ids))
    assert verdict.p_value == Fraction(1, 64)
    assert verdict.passed
    worse = run_doc(records(set(ids[7:150]), ids))
    assert not judge(worse, before, frozenset(ids)).passed


@pytest.mark.parametrize(
    ("lost_items", "gained_items", "expected"),
    [
        # P(X >= lost) for X ~ Binomial(lost + gained, 1/2), worked by hand.
        (0, 0, Fraction(1)),  # no discordant item: no evidence
        (0, 3, Fraction(1)),
        (1, 0, Fraction(1, 2)),
        (2, 2, Fraction(6 + 4 + 1, 16)),
        (4, 0, Fraction(1, 16)),
        (5, 0, Fraction(1, 32)),
        (5, 1, Fraction(6 + 1, 64)),
        (6, 1, Fraction(7 + 1, 128)),
        (7, 1, Fraction(8 + 1, 256)),
        (8, 2, Fraction(45 + 10 + 1, 1024)),
        (9, 1, Fraction(10 + 1, 1024)),
    ],
)
def test_the_exact_test_matches_hand_worked_binomials(
    lost_items: int, gained_items: int, expected: Fraction
) -> None:
    assert mcnemar_p(lost_items, gained_items) == expected


def test_the_exact_test_refuses_negative_counts() -> None:
    with pytest.raises(ValueError, match="count"):
        mcnemar_p(-1, 2)


# -- what the gate compares ----------------------------------------------------------------


def test_an_incomplete_run_fails() -> None:
    items = records(BASELINE_RIGHT)
    items[0] = record(IDS[0], status="not_run", match=None)  # a budget stop left it unasked
    verdict = judge(run_doc(items, complete=False), baseline(), SMOKE)
    assert not verdict.passed
    assert any("incomplete" in problem for problem in verdict.problems)
    assert verdict.p_value is None  # nothing is compared


def test_a_run_that_replayed_a_call_measured_nothing_and_fails() -> None:
    items = records(BASELINE_RIGHT)
    items[5]["replayed_calls"] = 1
    verdict = judge(run_doc(items), baseline(), SMOKE)
    assert not verdict.passed
    assert any("replayed" in problem for problem in verdict.problems)


def test_an_oracle_run_fails() -> None:
    verdict = judge(run_doc(records(BASELINE_RIGHT), oracle=True), baseline(), SMOKE)
    assert not verdict.passed
    assert any("oracle" in problem for problem in verdict.problems)


@pytest.mark.parametrize(
    "ids",
    [
        IDS[:-1],  # one smoke item missing
        (*IDS, "A999"),  # an item beyond the smoke subset
        (*IDS[:-1], IDS[0]),  # one item twice
    ],
)
def test_a_run_on_another_item_set_fails(ids: tuple[str, ...]) -> None:
    verdict = judge(run_doc(records(BASELINE_RIGHT, ids)), baseline(), SMOKE)
    assert not verdict.passed
    assert any("smoke items" in problem for problem in verdict.problems)
    assert verdict.p_value is None


def test_a_baseline_without_every_smoke_item_fails() -> None:
    short = run_doc(records(BASELINE_RIGHT, IDS[1:]), versions={"scorer": SCORER})
    verdict = judge(run_doc(records(BASELINE_RIGHT)), short, SMOKE)
    assert not verdict.passed
    assert any("baseline" in problem for problem in verdict.problems)


def test_a_dev_run_is_a_baseline_on_the_smoke_items_alone() -> None:
    # Phase 5's dev run holds 120 items; only the smoke items are paired.
    others = tuple(f"J{n:03}" for n in range(90))
    dev = run_doc(records(BASELINE_RIGHT, IDS + others), part="dev", versions={"scorer": SCORER})
    verdict = judge(run_doc(records(BASELINE_RIGHT)), dev, SMOKE)
    assert verdict.passed, verdict.problems
    assert (verdict.baseline_hits, verdict.items) == (22, 30)


def test_another_scorer_fails_and_one_that_scores_the_same_passes() -> None:
    other = run_doc(records(BASELINE_RIGHT), versions={"scorer": "0123456789ab"})
    verdict = judge(run_doc(records(BASELINE_RIGHT)), other, SMOKE)
    assert not verdict.passed
    assert any("scorer" in problem for problem in verdict.problems)
    # Phase 6's runs name a scorer that scores as the frozen one (D221).
    same = run_doc(records(BASELINE_RIGHT), versions={"scorer": "20f895eaca88"})
    assert judge(run_doc(records(BASELINE_RIGHT)), same, SMOKE).passed


def test_a_run_of_another_system_or_model_fails() -> None:
    for change in ({"system": "single_shot"}, {"model": "gpt-6.1-terra"}):
        verdict = judge(run_doc(records(BASELINE_RIGHT), **change), baseline(), SMOKE)
        assert not verdict.passed
        assert any("system or model" in problem for problem in verdict.problems)


def test_correctness_is_the_scorers_own() -> None:
    # Asking is right for an ambiguous item and wrong for an item that has an answer.
    before_items = records(BASELINE_RIGHT)
    before_items[0] = record(IDS[0], expected="clarify", status="clarify", match=None)
    after_items = [dict(one) for one in before_items]
    after_items[1] = record(IDS[1], status="clarify", match=None)
    before = run_doc(before_items, versions={"scorer": SCORER})
    verdict = judge(run_doc(after_items), before, SMOKE)
    assert (verdict.baseline_hits, verdict.run_hits) == (22, 21)
    assert (verdict.lost, verdict.gained) == (1, 0)


def test_a_file_that_is_not_a_run_fails() -> None:
    verdict = judge({"items": "none"}, baseline(), SMOKE)
    assert not verdict.passed
    assert any("not a run file" in problem for problem in verdict.problems)


# -- the command ---------------------------------------------------------------------------


def _write(path: Path, doc: dict[str, Any]) -> Path:
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def _smoke_files(tmp_path: Path, run_lost: int) -> tuple[Path, Path]:
    ids = tuple(sorted(smoke_ids(json.loads(SPLIT_PATH.read_text(encoding="utf-8")))))
    right = set(ids[:22])
    before = run_doc(records(right, ids), part="dev", versions={"scorer": SCORER})
    after = run_doc(records(set(ids[run_lost:22]), ids))
    return _write(tmp_path / "run.json", after), _write(tmp_path / "baseline.json", before)


def test_the_command_passes_a_wobble_and_says_so(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run, before = _smoke_files(tmp_path, run_lost=2)
    assert main(["gate", "--run", str(run), "--baseline", str(before)]) == 0
    out = capsys.readouterr().out
    assert "passed" in out
    assert "20 of 30" in out


def test_the_command_fails_with_its_reasons(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run, before = _smoke_files(tmp_path, run_lost=6)
    assert main(["gate", "--run", str(run), "--baseline", str(before)]) != 0
    out = capsys.readouterr().out
    assert "failed" in out
    assert "McNemar" in out


def test_the_command_fails_on_a_missing_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run, _ = _smoke_files(tmp_path, run_lost=0)
    assert main(["gate", "--run", str(run), "--baseline", str(tmp_path / "none.json")]) != 0
    assert "failed" in capsys.readouterr().out


# -- the dataset ---------------------------------------------------------------------------


def test_the_dataset_check_wants_the_committed_fingerprint() -> None:
    assert dataset_problems("aaaa", committed="aaaa", benchmark="aaaa") == []
    rebuilt = dataset_problems("bbbb", committed="aaaa", benchmark="aaaa")
    assert len(rebuilt) == 1
    assert "bbbb" in rebuilt[0]
    assert dataset_problems("aaaa", committed="aaaa", benchmark="cccc") != []


def test_the_committed_manifest_is_the_dataset_the_benchmark_was_drawn_on() -> None:
    manifest = json.loads((ROOT / "results" / "dataset" / "manifest.json").read_text("utf-8"))
    split = json.loads(SPLIT_PATH.read_text(encoding="utf-8"))
    assert dataset_fingerprint(manifest) == split["dataset"]


# -- the noise the gate allows for -----------------------------------------------------------


def test_the_noise_file_reproduces_the_plans_counts() -> None:
    first, second = (
        json.loads((RUNS_DIR / f"{run_id}.json").read_text(encoding="utf-8"))
        for run_id in NOISE_RUNS
    )
    split = json.loads(SPLIT_PATH.read_text(encoding="utf-8"))
    expected = noise_record(first, second, smoke_ids(split))
    assert json.loads(NOISE_PATH.read_text(encoding="utf-8")) == expected
    # docs/plans/phase-7.md quotes these counts.
    assert NOISE_RUNS == ("p5_dev_agent_gpt-6-luna", "p6_dev_agent_uncached_gpt-6-luna")
    dev, smoke = expected["dev"], expected["smoke"]
    assert (dev["items"], dev["disagreements"]) == (120, 15)
    assert {dev["right_in_first_only"], dev["right_in_second_only"]} == {8, 7}
    assert (smoke["items"], smoke["first_score"], smoke["second_score"]) == (30, 22, 24)
    assert smoke["points_per_item"] == 3.3


def test_the_noise_counts_name_no_item() -> None:
    first = run_doc(records({"A001", "A002"}), part="dev")
    second = run_doc(records({"A002", "A003"}), part="dev")
    found = noise_record(first, second, frozenset({"A001", "A002", "A003", "A004"}))
    assert found["dev"]["disagreements"] == 2
    assert found["smoke"] == {
        "items": 4,
        "right_in_first_only": 1,
        "right_in_second_only": 1,
        "disagreements": 2,
        "first_score": 2,
        "second_score": 2,
        "points_per_item": 25.0,
    }
    assert "A001" not in json.dumps(found)
