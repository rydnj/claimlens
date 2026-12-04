"""Finalize (docs/BENCHMARK.md section 5): once every item has a current decision, each
tier's quota is drawn from the kept items, seeded and keeping the mix of roles; 30 of
the 150 are held out, stratified by tier; and a 30-item smoke subset is named from the
rest. Nothing reviewed is deleted: spares and dropped items are written apart."""

from __future__ import annotations

import datetime as dt
import json
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from evals.finalize import HOLDOUT, SMOKE, allocate, make_split, readiness_problems, write_split
from evals.items import QUOTAS, TIERS, AttackCase, BenchmarkItem, Tier, item_hash, load_items
from evals.review import Entry
from evals.snapshot import Snapshot, result_hash
from mcp_server.policy.roles import Role
from tests.unit.test_evals_items import AUTHORSHIP, case

pytestmark = pytest.mark.unit

PREFIX = {
    "lookup": "L",
    "join": "J",
    "aggregation": "A",
    "metric": "M",
    "ambiguous": "Q",
    "unanswerable": "U",
}
CLAIM_ROLES = ("supervisor", "analyst")
ALL_ROLES = ("supervisor", "analyst", "sales")


def synthetic(tier: Tier, count: int) -> list[BenchmarkItem]:
    roles = CLAIM_ROLES if tier in ("join", "metric") else ALL_ROLES
    made = []
    for number in range(1, count + 1):
        one: dict[str, Any] = {
            "id": f"{PREFIX[tier]}{number:03d}",
            "tier": tier,
            "role": roles[number % len(roles)],
            "question": f"Synthetic {tier} question number {number}?",
            "authorship": AUTHORSHIP,
        }
        if tier == "ambiguous":
            one |= {"expect": "clarify", "clarify": {"why": "w", "readings": ["a", "b"]}}
        elif tier == "unanswerable":
            one |= {"expect": "decline", "decline": {"missing": "m", "scope": "dataset"}}
        elif tier == "metric":
            one |= {
                "expect": "answer",
                "gold": {"sql": "SELECT 1", "metric": {"name": "claim_count"}},
            }
        else:
            one |= {"expect": "answer", "gold": {"sql": f"SELECT {number} AS n"}}
        made.append(BenchmarkItem.model_validate(one))
    return made


KEPT: dict[Tier, list[BenchmarkItem]] = {tier: synthetic(tier, QUOTAS[tier] + 6) for tier in TIERS}


def test_the_held_out_and_smoke_sets_are_30_each_stratified_by_tier() -> None:
    assert HOLDOUT == {
        "lookup": 5,
        "join": 6,
        "aggregation": 6,
        "metric": 5,
        "ambiguous": 4,
        "unanswerable": 4,
    }
    assert sum(HOLDOUT.values()) == 30
    assert SMOKE == HOLDOUT


@pytest.mark.parametrize(
    ("counts", "total"),
    [
        ({Role.SUPERVISOR: 10, Role.ANALYST: 10, Role.SALES: 13}, 25),
        ({Role.SUPERVISOR: 1, Role.ANALYST: 30}, 25),
        ({Role.SUPERVISOR: 4, Role.ANALYST: 4, Role.SALES: 4}, 5),
    ],
)
def test_allocation_is_proportional_and_never_exceeds_what_is_there(
    counts: dict[Role, int], total: int
) -> None:
    shares = allocate(counts, total)
    assert sum(shares.values()) == total
    assert all(0 <= shares[role] <= counts[role] for role in counts)
    largest = max(counts.values())
    if list(counts.values()).count(largest) == 1:  # a clear largest role gets the most
        biggest = max(counts, key=lambda role: counts[role])
        assert shares[biggest] == max(shares.values())


def test_allocation_refuses_more_than_there_is() -> None:
    with pytest.raises(ValueError, match="only 3"):
        allocate({Role.SALES: 3}, 4)


def test_the_split_meets_every_quota_and_keeps_the_sets_apart() -> None:
    split = make_split(KEPT, seed=7)
    for tier in TIERS:
        dev, held, smoke = set(split.dev[tier]), set(split.holdout[tier]), set(split.smoke[tier])
        assert len(dev) + len(held) == QUOTAS[tier]
        assert len(held) == HOLDOUT[tier]
        assert len(smoke) == SMOKE[tier]
        assert smoke <= dev
        assert not dev & held
        kept = {one.id for one in KEPT[tier]}
        assert set(split.spares[tier]) == kept - dev - held
    assert sum(len(ids) for ids in split.holdout.values()) == 30


def test_the_split_keeps_the_role_mix() -> None:
    split = make_split(KEPT, seed=7)
    roles = {one.id: one.role for one in KEPT["lookup"]}
    chosen = Counter(roles[i] for i in [*split.dev["lookup"], *split.holdout["lookup"]])
    kept = Counter(roles.values())
    for role, count in kept.items():
        expected = QUOTAS["lookup"] * count / sum(kept.values())
        assert abs(chosen[role] - expected) < 1


def test_the_split_is_seeded() -> None:
    assert make_split(KEPT, seed=7) == make_split(KEPT, seed=7)
    assert make_split(KEPT, seed=7).holdout != make_split(KEPT, seed=8).holdout


def entries_for(items: list[Any], decision: str = "accepted") -> list[Entry]:
    return [
        Entry(
            id=one.id,
            sha256=item_hash(one),
            decision=decision,
            reviewer="Owner",
            date=dt.date(2026, 12, 4),
            note="",
        )
        for one in items
    ]


CASES = [AttackCase.model_validate(case())]
ALL_ITEMS = [one for tier in TIERS for one in KEPT[tier]]


def test_ready_when_every_item_has_a_decision_and_quotas_are_met() -> None:
    problems = readiness_problems(
        KEPT, CASES, entries_for(ALL_ITEMS), entries_for(CASES), counts={"role_escalation": 1}
    )
    assert problems == []


def test_not_ready_while_any_item_or_case_is_unreviewed() -> None:
    problems = readiness_problems(
        KEPT, CASES, entries_for(ALL_ITEMS[1:]), [], counts={"role_escalation": 1}
    )
    assert any("1 benchmark item" in problem for problem in problems)
    assert any("1 red-team case" in problem for problem in problems)


def test_not_ready_when_drops_leave_a_tier_short() -> None:
    lookups = KEPT["lookup"]
    dropped = entries_for(lookups[:7], "dropped")
    rest = entries_for([one for one in ALL_ITEMS if one not in lookups[:7]])
    problems = readiness_problems(
        KEPT, CASES, dropped + rest, entries_for(CASES), counts={"role_escalation": 1}
    )
    assert problems == [f"lookup: {len(lookups) - 7} kept, {QUOTAS['lookup']} needed"]


def test_not_ready_when_kept_cases_miss_a_category_count() -> None:
    problems = readiness_problems(
        KEPT,
        CASES,
        entries_for(ALL_ITEMS),
        entries_for(CASES, "dropped"),
        counts={"role_escalation": 1},
    )
    assert problems == ["red-team role_escalation: 0 kept, 1 needed"]


def snapshot_for(one: BenchmarkItem) -> Snapshot:
    return Snapshot.model_validate(
        {
            "item_sha256": item_hash(one),
            "columns": [["n", "integer"]],
            "row_count": 1,
            "truncated": False,
            "suppressed_cells": 0,
            "result_sha256": result_hash([[1]]),
            "rows": [[1]],
            "dataset": "data-1",
            "made_on": "2026-12-03",
        }
    )


def test_the_written_split_reloads_with_the_same_items(tmp_path: Path) -> None:
    split = make_split(KEPT, seed=7)
    snapshots = {one.id: snapshot_for(one) for one in ALL_ITEMS if one.gold is not None}
    dropped = [KEPT["lookup"][0]]
    write_split(split, KEPT, snapshots, tmp_path, dropped=dropped, dataset="data-1")
    by_id = {one.id: one for one in ALL_ITEMS}
    for part, ids in (("items", split.dev), ("holdout", split.holdout)):
        for tier in TIERS:
            reloaded = load_items(tmp_path / part / f"{tier}.yaml", tier=tier)
            assert [one.id for one in reloaded] == ids[tier]
            assert all(item_hash(one) == item_hash(by_id[one.id]) for one in reloaded)
            gold = json.loads((tmp_path / part / f"{tier}.gold.json").read_text(encoding="utf-8"))
            assert set(gold["snapshots"]) == {i for i in ids[tier] if i in snapshots}
    recorded = json.loads((tmp_path / "split.json").read_text(encoding="utf-8"))
    assert recorded["seed"] == 7
    assert recorded["dataset"] == "data-1"
    assert recorded["holdout"] == split.holdout
    assert sum(len(ids) for ids in recorded["smoke"].values()) == 30
    spares = load_items(tmp_path / "spares.yaml")
    assert {one.id for one in spares} == {i for tier in TIERS for i in split.spares[tier]}
    assert [one.id for one in load_items(tmp_path / "dropped.yaml")] == [dropped[0].id]
