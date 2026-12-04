"""The review ledger and the review tool (docs/BENCHMARK.md section 5). Every decision
is bound to the hash of the item it was made on, so an edit after the review makes the
item unreviewed again; notes never count as decisions."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest
from evals.items import BenchmarkItem, item_hash
from evals.review import (
    Entry,
    append_entry,
    current_decisions,
    pending_ids,
    read_ledger,
    review,
)

from tests.unit.test_evals_items import item

pytestmark = pytest.mark.unit

TODAY = dt.date(2026, 12, 4)
FIRST = BenchmarkItem.model_validate(item())
SECOND = BenchmarkItem.model_validate(item(id="L002", question="How many plan types are there?"))
THIRD = BenchmarkItem.model_validate(item(id="L003", question="How many counties are there?"))


def entry(one: BenchmarkItem, decision: str, note: str = "") -> Entry:
    return Entry(
        id=one.id,
        sha256=item_hash(one),
        decision=decision,  # type: ignore[arg-type]  # the literal is checked at runtime
        reviewer="Owner",
        date=TODAY,
        note=note,
    )


def test_the_ledger_round_trips_and_only_appends(tmp_path: Path) -> None:
    ledger = tmp_path / "review.jsonl"
    assert read_ledger(ledger) == []
    append_entry(ledger, entry(FIRST, "accepted"))
    append_entry(ledger, entry(SECOND, "dropped", "too vague"))
    first_line = ledger.read_text(encoding="utf-8").splitlines()[0]
    append_entry(ledger, entry(FIRST, "note", "check the year"))
    assert ledger.read_text(encoding="utf-8").splitlines()[0] == first_line
    assert [e.decision for e in read_ledger(ledger)] == ["accepted", "dropped", "note"]


def test_a_decision_counts_only_for_the_item_it_was_made_on() -> None:
    hashes = {FIRST.id: item_hash(FIRST), SECOND.id: item_hash(SECOND)}
    entries = [entry(FIRST, "accepted"), entry(SECOND, "accepted")]
    assert set(current_decisions(entries, hashes)) == {FIRST.id, SECOND.id}
    edited = BenchmarkItem.model_validate(item(question="How many payers are there in all?"))
    hashes[FIRST.id] = item_hash(edited)
    assert set(current_decisions(entries, hashes)) == {SECOND.id}


def test_notes_do_not_count_and_the_latest_decision_wins() -> None:
    hashes = {FIRST.id: item_hash(FIRST)}
    assert current_decisions([entry(FIRST, "note", "hm")], hashes) == {}
    entries = [
        entry(FIRST, "accepted"),
        entry(FIRST, "dropped", "on reflection"),
        entry(FIRST, "note"),
    ]
    assert current_decisions(entries, hashes)[FIRST.id].decision == "dropped"


def test_pending_items_keep_their_order() -> None:
    hashes = {one.id: item_hash(one) for one in (FIRST, SECOND, THIRD)}
    assert pending_ids([FIRST.id, SECOND.id, THIRD.id], hashes, [entry(SECOND, "accepted")]) == [
        FIRST.id,
        THIRD.id,
    ]


class Console:
    """Scripted answers in, printed lines out."""

    def __init__(self, answers: Sequence[str]) -> None:
        self._answers: Iterator[str] = iter(answers)
        self.lines: list[str] = []

    def ask(self, prompt: str) -> str:
        self.lines.append(prompt)
        return next(self._answers)

    def say(self, text: str) -> None:
        self.lines.append(text)


def run_review(
    tmp_path: Path,
    answers: Sequence[str],
    revise: Any = None,
    items: Sequence[BenchmarkItem] = (FIRST, SECOND, THIRD),
) -> tuple[list[Entry], Console, dict[str, int]]:
    ledger = tmp_path / "review.jsonl"
    console = Console(answers)
    counts = review(
        list(items),
        ledger=ledger,
        reviewer="Owner",
        show=lambda one: f"CARD {one.id}",
        revise=revise or (lambda _: (None, ["no revise in this test"])),
        ask=console.ask,
        say=console.say,
        today=lambda: TODAY,
    )
    return read_ledger(ledger), console, counts


def test_accept_drop_and_quit(tmp_path: Path) -> None:
    entries, console, counts = run_review(tmp_path, ["a", "", "d", "too vague", "q"])
    assert [(e.id, e.decision, e.note) for e in entries] == [
        ("L001", "accepted", ""),
        ("L002", "dropped", "too vague"),
    ]
    assert all(e.reviewer == "Owner" and e.date == TODAY for e in entries)
    assert counts == {"accepted": 1, "dropped": 1}
    assert "CARD L001" in console.lines
    assert "CARD L003" in console.lines  # shown before the quit


def test_a_drop_needs_a_reason(tmp_path: Path) -> None:
    entries, _, _ = run_review(tmp_path, ["d", "", "", "not a real question", "q"], items=(FIRST,))
    assert [(e.decision, e.note) for e in entries] == [("dropped", "not a real question")]


def test_a_note_is_kept_and_the_same_item_comes_back(tmp_path: Path) -> None:
    entries, console, _ = run_review(
        tmp_path, ["n", "check the year", "a", "", "q"], items=(FIRST,)
    )
    assert [(e.decision, e.note) for e in entries] == [("note", "check the year"), ("accepted", "")]
    assert console.lines.count("CARD L001") == 2


def test_skip_leaves_an_item_for_later_and_a_rerun_resumes(tmp_path: Path) -> None:
    run_review(tmp_path, ["s", "a", "", "q"])
    entries, console, _ = run_review(tmp_path, ["a", "", "a", "", "a", ""])  # runs to the end
    assert [e.id for e in entries] == ["L002", "L001", "L003"]
    assert "CARD L002" not in console.lines


def test_a_revision_records_the_new_hash(tmp_path: Path) -> None:
    edited = BenchmarkItem.model_validate(item(question="How many payers are there in all?"))
    entries, _, counts = run_review(
        tmp_path, ["r", "fixed the wording", "q"], revise=lambda _: (edited, []), items=(FIRST,)
    )
    assert [(e.decision, e.sha256, e.note) for e in entries] == [
        ("revised", item_hash(edited), "fixed the wording")
    ]
    assert counts == {"revised": 1}


def test_a_revision_with_problems_is_not_recorded(tmp_path: Path) -> None:
    entries, console, _ = run_review(
        tmp_path,
        ["r", "q"],
        revise=lambda _: (None, ["gold_failed: no such table"]),
        items=(FIRST,),
    )
    assert entries == []
    assert any("gold_failed: no such table" in line for line in console.lines)


def test_an_unknown_answer_asks_again(tmp_path: Path) -> None:
    entries, _, _ = run_review(tmp_path, ["x", "accept", "a", "", "q"], items=(FIRST,))
    assert [e.decision for e in entries] == ["accepted"]


def test_the_reviewer_must_be_named(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="reviewer"):
        review(
            [FIRST],
            ledger=tmp_path / "review.jsonl",
            reviewer="  ",
            show=str,
            revise=lambda _: (None, []),
            ask=input,
            say=print,
        )
