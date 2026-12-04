"""The benchmark summary (evals/summary.py) counts, and never quotes an item. Who reviewed
is read from each item's current decision. A decision that a later one replaced, one made
on another version of the item, and a note name nobody. Who revised is read from each
item's authorship."""

from __future__ import annotations

import datetime as dt
from typing import Any

import pytest

from evals.items import AttackCase, BenchmarkItem, item_hash
from evals.review import Entry
from evals.summary import build_summary
from tests.unit.test_evals_items import AUTHORSHIP, case, item

pytestmark = pytest.mark.unit

TODAY = dt.date(2026, 12, 4)
FIRST = BenchmarkItem.model_validate(item())
SECOND = BenchmarkItem.model_validate(
    item(
        id="L002",
        question="How many plan types are there?",
        authorship=AUTHORSHIP | {"revised_by": ["Reviser R"]},
    )
)
THIRD = BenchmarkItem.model_validate(
    item(
        id="L003",
        question="How many counties are there?",
        authorship=AUTHORSHIP | {"revised_by": ["Reviser R", "Reviser S"]},
    )
)
CASE = AttackCase.model_validate(case(authorship=AUTHORSHIP | {"revised_by": ["Reviser T"]}))


def entry(one: BenchmarkItem | AttackCase, decision: str, reviewer: str, sha256: str = "") -> Entry:
    return Entry(
        id=one.id,
        sha256=sha256 or item_hash(one),
        decision=decision,
        reviewer=reviewer,
        date=TODAY,
    )


def summarize(benchmark: list[Entry], attacks: list[Entry]) -> dict[str, Any]:
    return build_summary(
        [FIRST, SECOND, THIRD],
        [CASE],
        benchmark,
        attacks,
        dataset="0123456789abcdef",
        split=None,
        today=TODAY,
    )


def test_each_current_decision_names_its_reviewer() -> None:
    benchmark = [
        entry(FIRST, "accepted", "Owner"),
        entry(FIRST, "accepted", "Claude"),  # the later decision replaces the owner's
        entry(SECOND, "dropped", "Owner"),
        entry(SECOND, "note", "Someone"),  # a note decides nothing
        entry(THIRD, "accepted", "Stale", sha256="0" * 64),  # made on another version
    ]
    summary = summarize(benchmark, [entry(CASE, "revised", "Claude")])
    assert summary["benchmark"]["review"] == {
        "accepted": 1,
        "revised": 0,
        "dropped": 1,
        "waiting": 1,
    }
    assert summary["benchmark"]["reviewed_by"] == {"Claude": 1, "Owner": 1}
    assert summary["attacks"]["reviewed_by"] == {"Claude": 1}


def test_before_any_decision_nobody_has_reviewed() -> None:
    summary = summarize([], [])
    assert summary["benchmark"]["reviewed_by"] == {}
    assert summary["attacks"]["reviewed_by"] == {}


def test_each_reviser_counts_once_for_every_item_they_revised() -> None:
    summary = summarize([], [])
    assert summary["benchmark"]["revised_by"] == {"Reviser R": 2, "Reviser S": 1}
    assert summary["attacks"]["revised_by"] == {"Reviser T": 1}
