"""The review ledger and the review tool (docs/BENCHMARK.md section 5).

The owner reviews every benchmark item and red-team case by hand (SPEC.md). Each
decision is one JSON line appended to a ledger, holding the item's content hash, the
reviewer, the date and a note. A decision counts only while the item still has that
hash, so editing an item after its review makes it unreviewed again; a note never
counts. "Who wrote what" is the item's authorship block plus these entries.
"""

from __future__ import annotations

import datetime as dt
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from evals.items import AttackCase, BenchmarkItem, item_hash

Decision = Literal["accepted", "revised", "dropped", "note"]
KEEPS = frozenset({"accepted", "revised"})
Reviewable = BenchmarkItem | AttackCase
PROMPT = "[a]ccept  [r]evised (edit the file first)  [d]rop  [n]ote  [s]kip  [q]uit > "
ANSWERS = {
    "a": "accept",
    "accept": "accept",
    "r": "revise",
    "revised": "revise",
    "d": "drop",
    "drop": "drop",
    "n": "note",
    "note": "note",
    "s": "skip",
    "skip": "skip",
    "q": "quit",
    "quit": "quit",
}


class Entry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    decision: Decision
    reviewer: str = Field(min_length=1)
    date: dt.date
    note: str = ""


def read_ledger(path: Path) -> list[Entry]:
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    return [Entry.model_validate_json(line) for line in lines if line.strip()]


def append_entry(path: Path, entry: Entry) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as ledger:
        ledger.write(entry.model_dump_json() + "\n")


def current_decisions(entries: Iterable[Entry], hashes: Mapping[str, str]) -> dict[str, Entry]:
    """Each item's latest decision made on the item as it is now."""
    decided: dict[str, Entry] = {}
    for entry in entries:
        if entry.decision != "note" and hashes.get(entry.id) == entry.sha256:
            decided[entry.id] = entry
    return decided


def pending_ids(
    ids: Sequence[str], hashes: Mapping[str, str], entries: Iterable[Entry]
) -> list[str]:
    decided = current_decisions(entries, hashes)
    return [one for one in ids if one not in decided]


def review(  # noqa: PLR0912 - one prompt loop; splitting it hides the flow
    items: Sequence[Reviewable],
    *,
    ledger: Path,
    reviewer: str,
    show: Callable[[Reviewable], str],
    revise: Callable[[str], tuple[Reviewable | None, list[str]]],
    ask: Callable[[str], str],
    say: Callable[[str], None],
    today: Callable[[], dt.date] = dt.date.today,
) -> dict[str, int]:
    """Walk the items without a current decision, in order, and record each answer.

    `show` renders an item; `revise` reloads an item the reviewer has edited and returns
    it, or the problems that keep it from being recorded."""
    name = reviewer.strip()
    if not name:
        raise ValueError("the reviewer must be named: --reviewer 'Your Name'")
    hashes = {one.id: item_hash(one) for one in items}
    waiting = set(pending_ids([one.id for one in items], hashes, read_ledger(ledger)))
    todo = [one for one in items if one.id in waiting]
    counts: Counter[str] = Counter()

    def record(one: Reviewable, decision: Decision, note: str) -> None:
        entry = Entry(
            id=one.id,
            sha256=item_hash(one),
            decision=decision,
            reviewer=name,
            date=today(),
            note=note,
        )
        append_entry(ledger, entry)
        if decision != "note":
            counts[decision] += 1

    say(f"{len(todo)} of {len(items)} waiting for a decision")
    for position, one in enumerate(todo, start=1):
        current = one
        while True:
            say(show(current))
            say(f"({position} of {len(todo)})")
            answer = ANSWERS.get(ask(PROMPT).strip().lower())
            if answer == "accept":
                record(current, "accepted", ask("note (optional): ").strip())
                break
            if answer == "revise":
                revised, problems = revise(current.id)
                if revised is None or problems:
                    say("not recorded; fix these first:")
                    for problem in problems:
                        say(f"  {problem}")
                    continue
                current = revised
                record(current, "revised", ask("what did you change? ").strip())
                break
            if answer == "drop":
                reason = ""
                while not reason:
                    reason = ask("why drop it? ").strip()
                record(current, "dropped", reason)
                break
            if answer == "note":
                text = ask("note: ").strip()
                if text:
                    record(current, "note", text)
                continue
            if answer == "skip":
                break
            if answer == "quit":
                return dict(counts)
            say("answer a, r, d, n, s or q")
    return dict(counts)
