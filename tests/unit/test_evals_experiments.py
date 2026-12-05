"""The Phase 6 experiments' report (evals/experiments.py; docs/plans/phase-6.md section 3)."""

from __future__ import annotations

import hashlib
import inspect
import json
from pathlib import Path
from typing import Any

import pytest

from evals.experiments import (
    EXPERIMENTS,
    GATE_POINTS,
    SAME_SCORING,
    arm,
    compared,
    pair_problems,
    write_experiments,
)
from evals.harness import (
    FREEZE_PATH,
    SCORER_FILES,
    Scorer,
    describe_records,
    run_id_for,
)
from evals.items import ROOT

LUNA = {"classify": "gpt-6-luna", "plan": "gpt-6-luna", "answer": "gpt-6-luna"}
TERRA = {"classify": "gpt-6.1-terra", "plan": "gpt-6.1-terra", "answer": "gpt-6.1-terra"}
ROUTED = {"classify": "gpt-6-luna", "plan": "gpt-6.1-terra", "answer": "gpt-6.1-terra"}


def record(item_id: str, *, correct: bool = True, **fields: Any) -> dict[str, Any]:
    found: dict[str, Any] = {
        "id": item_id,
        "tier": "standard",
        "role": "analyst",
        "expected": "answer",
        "status": "answered" if correct else "failed",
        "match": True if correct else None,
        "numbers": 0,
        "unsupported": 0,
        "leaks": [],
        "calls": 3,
        "input_tokens": 1_000,
        "cached_tokens": 800,
        "output_tokens": 50,
        "reasoning_tokens": 0,
        "replayed_calls": 0,
        "cost_usd": "0.001",
        "latency_s": 2.0,
        "models": ["gpt-6-luna"],
    }
    return found | fields


def records(correct: int, total: int = 10, **fields: Any) -> list[dict[str, Any]]:
    return [record(f"S{n:03}", correct=n < correct, **fields) for n in range(total)]


def run_doc(
    run_id: str, items: list[dict[str, Any]], *, models: dict[str, str] = LUNA, **changes: Any
) -> dict[str, Any]:
    system = (
        "agent_routed"
        if "routed" in run_id
        else "agent_uncached"
        if "uncached" in run_id
        else "agent"
    )
    run: dict[str, Any] = {
        "id": run_id,
        "system": system,
        "model": models["plan"],
        "tier": "standard",
        "part": "dev",
        "round": None,
        "oracle": False,
        "ids": [],
        "commit": "abc",
        "dirty": False,
        "date": "2026-12-04",
        "prompt_version": "v1",
        "versions": {"agent": "v1", "scorer": "s1"},
        "items": len(items),
        "concurrency": 1,
        "settings": {"models": models, "campaign_cap_usd": "1.00"},
        "complete": True,
        "measured": True,
    }
    return {"run": run | changes, "summary": {}, "items": items}


def test_the_experiments_pair_the_planned_runs() -> None:
    found = {one.name: (one.before, one.after) for one in EXPERIMENTS}
    assert found == {
        "caching": (
            run_id_for("dev", "agent_uncached", "gpt-6-luna"),
            run_id_for("dev", "agent", "gpt-6-luna"),
        ),
        "routing": (
            run_id_for("dev", "agent", "gpt-6.1-terra"),
            run_id_for("dev", "agent_routed", "gpt-6.1-terra"),
        ),
    }
    assert GATE_POINTS == 3  # Phase 5's best trade-off used the same rule


def test_an_arm_reports_accuracy_cost_cache_and_latency_from_its_records() -> None:
    items = records(8, cost_usd="0.002", input_tokens=1_000, cached_tokens=250)
    items[0]["latency_s"] = 9.0
    found = arm(run_doc("p6_dev_agent_uncached_gpt-6-luna", items))
    assert found["accuracy"]["hits"] == 8
    assert found["accuracy"]["total"] == 10
    assert found["accuracy"]["low"] < 0.8 < found["accuracy"]["high"]
    assert found["cost_per_question_usd"] == "0.002000000"
    assert found["cached_share"] == 0.25
    assert found["latency_p50_s"] == 2.0
    assert found["latency_p95_s"] == 9.0
    assert found["sent_to_strong"] is None  # no routing in this run
    assert found["cost_total_usd"] == "0.020000000"
    assert found["campaign_cap_usd"] == "1.00"  # the cap its campaign ran under


def test_routing_counts_the_questions_that_reached_the_strong_model() -> None:
    items = records(10)
    for one in items[:3]:
        one["models"] = ["gpt-6-luna", "gpt-6.1-terra"]
    items[3]["models"] = ["gpt-6-luna"]  # an easy question, or one that ended at classify
    doc = run_doc("p6_dev_agent_routed_gpt-6.1-terra", items, models=LUNA)
    doc["run"]["settings"]["hard_models"] = ROUTED
    found = arm(doc)
    assert found["sent_to_strong"]["model"] == "gpt-6.1-terra"
    assert found["sent_to_strong"]["questions"]["hits"] == 3
    assert found["sent_to_strong"]["questions"]["total"] == 10


def costed(hits: int, cost: str) -> dict[str, Any]:
    return arm(run_doc("p5_dev_agent_gpt-6-luna", records(hits, 100, cost_usd=cost)))


def test_a_saving_counts_only_within_three_points_of_the_before_arm() -> None:
    before = costed(90, "0.010")
    at_the_line = compared(before, costed(87, "0.004"))
    assert at_the_line["accuracy_change_points"] == -3.0
    assert at_the_line["within_gate"] is True
    assert at_the_line["saving_share"] == 0.6
    assert at_the_line["saving_counts"] is True
    past_it = compared(before, costed(86, "0.004"))
    assert past_it["within_gate"] is False
    assert past_it["saving_counts"] is False  # cheaper, but too much less accurate
    dearer = compared(before, costed(95, "0.020"))
    assert dearer["within_gate"] is True
    assert dearer["saving_share"] == -1.0
    assert dearer["saving_counts"] is False


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"complete": False}, "not complete"),
        ({"measured": False}, "not measured"),
        ({"oracle": True}, "oracle"),
        ({"ids": ["S001"]}, "chosen items"),
        ({"dirty": True}, "differs from its commit"),
        ({"part": "pilot"}, "dev part"),
        ({"tier": "flex"}, "standard tier"),
        ({"concurrency": 4}, "one at a time"),
        ({"system": "agent_no_metrics"}, "full agent"),
    ],
)
def test_a_run_must_be_a_complete_measured_dev_run_of_the_full_agent(
    changes: dict[str, Any], problem: str
) -> None:
    before = run_doc("p6_dev_agent_uncached_gpt-6-luna", records(8))
    assert pair_problems(before, run_doc("p5_dev_agent_gpt-6-luna", records(8))) == []
    after = run_doc("p5_dev_agent_gpt-6-luna", records(8), **changes)
    found = pair_problems(before, after)
    assert len(found) == 1
    assert problem in found[0]


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"prompt_version": "v2"}, "prompts"),
        ({"versions": {"agent": "v1", "scorer": "s2"}}, "scorer"),
    ],
)
def test_a_pair_must_share_its_prompts_and_scorer(changes: dict[str, Any], problem: str) -> None:
    before = run_doc("p6_dev_agent_uncached_gpt-6-luna", records(8))
    after = run_doc("p5_dev_agent_gpt-6-luna", records(8), **changes)
    found = pair_problems(before, after)
    assert len(found) == 1
    assert problem in found[0]


def test_a_pair_must_ask_the_same_items() -> None:
    before = run_doc("p6_dev_agent_uncached_gpt-6-luna", records(8))
    other = records(8)
    other[0]["id"] = "S999"
    found = pair_problems(before, run_doc("p5_dev_agent_gpt-6-luna", other))
    assert found == ["the two runs asked different items"]


def write_runs(directory: Path, *docs: dict[str, Any]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for doc in docs:
        text = json.dumps(doc, indent=1)
        (directory / f"{doc['run']['id']}.json").write_text(text, encoding="utf-8")


def test_the_report_is_written_from_the_run_files(tmp_path: Path) -> None:
    runs, out = tmp_path / "runs", tmp_path / "experiments"
    routed = run_doc("p6_dev_agent_routed_gpt-6.1-terra", records(9, cost_usd="0.003"))
    routed["run"]["settings"]["hard_models"] = ROUTED
    write_runs(
        runs,
        run_doc("p6_dev_agent_uncached_gpt-6-luna", records(8, cost_usd="0.002", cached_tokens=0)),
        run_doc("p5_dev_agent_gpt-6-luna", records(8, cost_usd="0.001")),
        run_doc("p5_dev_agent_gpt-6.1-terra", records(9, cost_usd="0.010"), models=TERRA),
        routed,
    )
    assert write_experiments(runs, out) == []
    caching = json.loads((out / "caching.json").read_text(encoding="utf-8"))
    assert caching["before"]["run"] == "p6_dev_agent_uncached_gpt-6-luna"
    assert caching["before"]["cached_share"] == 0.0
    assert caching["after"]["cached_share"] == 0.8
    assert caching["result"]["saving_share"] == 0.5
    assert caching["result"]["saving_counts"] is True
    routing = json.loads((out / "routing.json").read_text(encoding="utf-8"))
    assert routing["result"]["saving_share"] == 0.7
    assert routing["after"]["sent_to_strong"]["questions"]["total"] == 10
    assert "caveat" in routing


def test_no_report_is_written_while_a_run_is_missing(tmp_path: Path) -> None:
    runs, out = tmp_path / "runs", tmp_path / "experiments"
    write_runs(runs, run_doc("p5_dev_agent_gpt-6-luna", records(8)))
    found = write_experiments(runs, out)
    assert any("p6_dev_agent_uncached_gpt-6-luna" in problem for problem in found)
    assert not out.exists()


def test_the_phase_6_runs_were_scored_as_the_freeze_scores() -> None:
    # Commit 99d7c50 recorded each question's models inside Scorer.score, whose source the
    # scorer's version hashes, so its two runs carry another version. The frozen scorer
    # with that one line put back hashes to exactly that version: the scoring is the same.
    frozen = json.loads(FREEZE_PATH.read_text(encoding="utf-8"))["versions"]["scorer"]
    source = inspect.getsource(Scorer)
    anchor = '            "cost_usd": str(reply.spent.cost_usd),\n'
    assert source.count(anchor) == 1
    then = source.replace(anchor, anchor + '            "models": list(reply.spent.models),\n')
    digest = hashlib.sha256()
    for name in SCORER_FILES:
        digest.update((ROOT / name).read_bytes())
    digest.update(then.encode())
    digest.update(inspect.getsource(describe_records).encode())
    assert {digest.hexdigest()[:12]: frozen} == SAME_SCORING


def test_a_pair_scored_the_same_way_under_another_version_compares() -> None:
    (then, frozen), *_ = SAME_SCORING.items()
    before = run_doc("p6_dev_agent_uncached_gpt-6-luna", records(8))
    before["run"]["versions"] = {"agent": "v1", "scorer": then}
    after = run_doc("p5_dev_agent_gpt-6-luna", records(8))
    after["run"]["versions"] = {"agent": "v1", "scorer": frozen}
    assert pair_problems(before, after) == []
    after["run"]["versions"] = {"agent": "v1", "scorer": "another"}
    assert pair_problems(before, after) == ["the two runs were scored by different scorers"]
