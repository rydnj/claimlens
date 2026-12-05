"""The spend ledger and budget guard (docs/plans/phase-3.md, section 1).

Before a model call, the client reserves the call's worst case; the reservation is
refused if it would take the money spent or reserved past the total cap, the day's cap
(UTC), this run's cap, the asking user's share of the day or a campaign's cap. After the
call it settles at the real cost. A reservation that never settles, because its process
died, stays counted at its worst case.

A campaign is every run whose id starts with one prefix, such as the Phase 5
evaluation's `p5_` (docs/plans/phase-5.md section 3): its cap holds across days and
runs, and a ledger for the campaign refuses a run id outside it, which would spend
without being counted.

The ledger is a JSON lines file of amounts and token counts, never prompt text; a user
is named by a digest of their subject, enough to sum their share and no more. It is read
whole before every reservation, so reservations other processes have written count too.
Two processes reserving at the same instant can each miss the other's line; reserving
the worst case bounds that overrun to one call each, and the total cap sits a dollar
below the wallet (section 1).

The ledger fails closed. Its first line is its opening line, which records what the
wallet had spent before the ledger began (`start`). A missing ledger
(LedgerMissingError), one that does not begin with its opening line, and a line that
cannot be read (LedgerCorruptError) all stop spending, rather than count as nothing
spent and lift every cap (review 3).
"""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import json
import os
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from agent.llm.pricing import Usage

OPEN = "open"
RESERVE = "reserve"
SETTLE = "settle"
OPENING_ID = "open"
START_COMMAND = "python -m scripts.llm_spend --init --spent-before USD"


class BudgetExceededError(Exception):
    """A call would take spending past a cap; it was not made."""

    def __init__(self, cap: str, limit: Decimal, spent: Decimal, needed: Decimal) -> None:
        super().__init__(
            f"the {cap} cap of ${limit} would be crossed: ${spent} is spent or reserved "
            f"and the call may cost ${needed}"
        )
        self.cap = cap
        self.limit = limit
        self.spent = spent
        self.needed = needed


class LedgerCorruptError(Exception):
    """The ledger cannot be trusted: a line cannot be read, or it does not begin with its
    opening line. No spending is allowed until it is fixed."""


class LedgerMissingError(LedgerCorruptError):
    """The ledger file is not there. Counting that as nothing spent would lift every cap,
    so no spending is allowed until its owner starts one (START_COMMAND)."""


@dataclass(frozen=True)
class Caps:
    """Spending limits in US dollars; None means no limit of that kind. A subject's
    daily share applies to calls made for a user. A campaign cap needs both its prefix
    and its limit."""

    total_usd: Decimal
    daily_usd: Decimal | None = None
    run_usd: Decimal | None = None
    subject_daily_usd: Decimal | None = None
    campaign_prefix: str | None = None
    campaign_usd: Decimal | None = None

    def __post_init__(self) -> None:
        if (self.campaign_prefix is None) != (self.campaign_usd is None):
            raise ValueError("a campaign cap needs both its run-id prefix and its limit")
        if self.campaign_prefix is not None and not self.campaign_prefix.strip():
            raise ValueError("a campaign's run-id prefix cannot be empty")
        if self.campaign_usd is not None and (
            not self.campaign_usd.is_finite() or self.campaign_usd < 0
        ):
            raise ValueError("a campaign's limit must be a non-negative amount")


@dataclass(frozen=True)
class Totals:
    """Money spent or reserved: in all (what was spent before the ledger included),
    today (UTC), in this run, today for one subject, and by the runs of the campaign."""

    total: Decimal
    today: Decimal
    run: Decimal
    subject_today: Decimal = Decimal(0)
    campaign: Decimal = Decimal(0)


@dataclass(frozen=True)
class Reservation:
    """The worst case of one call, held until the call settles."""

    id: str
    usd: Decimal
    model: str
    purpose: str


@dataclass(frozen=True)
class CallSpend:
    """One call as the ledger holds it: at its worst case until it settles."""

    id: str
    run: str
    day: dt.date
    model: str
    purpose: str
    usd: Decimal
    settled: bool
    input_tokens: int = 0
    cached_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0


TOKEN_KEYS = ("input_tokens", "cached_tokens", "output_tokens", "reasoning_tokens")


@dataclass
class _Entry:
    usd: Decimal
    day: dt.date
    run: str
    model: str = ""
    purpose: str = ""
    who: str = ""
    settled: bool = False
    tokens: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class _Book:
    opening: Decimal
    entries: dict[str, _Entry]


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def subject_digest(subject: str) -> str:
    """How the ledger names a user: enough to sum their share of the day, without
    copying their subject into another file."""
    return hashlib.sha256(subject.encode("utf-8", "surrogatepass")).hexdigest()[:16]


class SpendLedger:
    """Reserves, settles and totals model spending in one file."""

    def __init__(
        self,
        path: Path,
        caps: Caps,
        *,
        run_id: str,
        now: Callable[[], dt.datetime] = _utcnow,
    ) -> None:
        prefix = caps.campaign_prefix
        if prefix is not None and not run_id.startswith(prefix):
            raise ValueError(f"run {run_id!r} is outside its campaign: ids start with {prefix!r}")
        self.path = path
        self.caps = caps
        self.run_id = run_id
        self._now = now
        self._lock = asyncio.Lock()

    def start(self, *, spent_before: Decimal) -> None:
        """Begin the ledger with its opening line: what the wallet had spent before it,
        which counts toward the total cap but toward no day's or run's. Never over an
        existing ledger (FileExistsError), whose history would be lost."""
        if not spent_before.is_finite() or spent_before < 0:
            raise ValueError("what was spent before must be a non-negative amount")
        line = {
            "event": OPEN,
            "id": OPENING_ID,
            "at": self._now().isoformat(),
            "usd": str(spent_before),
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(line, separators=(",", ":")) + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    def start_if_missing(self, *, spent_before: Decimal) -> bool:
        """Begin the ledger (`start`) unless it exists; True when this call began it.
        A new deployment's ledger begins from what the wallet spent elsewhere
        (CL_LLM_SPENT_BEFORE; Phase 7), and a restart keeps counting from the ledger
        it finds, never from a second opening line."""
        try:
            self.start(spent_before=spent_before)
        except FileExistsError:
            return False
        return True

    async def reserve(
        self, *, worst_case: Decimal, model: str, purpose: str, subject: str | None = None
    ) -> Reservation:
        """Hold `worst_case` for one call made for `subject`, or raise
        BudgetExceededError."""
        if not worst_case.is_finite() or worst_case < 0:
            raise ValueError("a reservation must be a non-negative amount")
        async with self._lock:
            self._check(self.totals(subject), worst_case, subject)
            reservation = Reservation(uuid.uuid4().hex, worst_case, model, purpose)
            line = {
                "event": RESERVE,
                "id": reservation.id,
                "at": self._now().isoformat(),
                "run": self.run_id,
                "model": model,
                "purpose": purpose,
                "usd": str(worst_case),
            }
            if subject is not None:
                line["who"] = subject_digest(subject)
            self._append(line)
            return reservation

    async def settle(self, reservation: Reservation, *, cost: Decimal, usage: Usage | None) -> None:
        """Replace a reservation by what the call really cost."""
        if not cost.is_finite() or cost < 0:
            raise ValueError("a cost must be a non-negative amount")
        line: dict[str, Any] = {
            "event": SETTLE,
            "id": reservation.id,
            "at": self._now().isoformat(),
            "run": self.run_id,
            "usd": str(cost),
        }
        if usage is not None:
            line |= {
                "input_tokens": usage.input_tokens,
                "cached_tokens": usage.cached_tokens,
                "output_tokens": usage.output_tokens,
                "reasoning_tokens": usage.reasoning_tokens,
            }
        async with self._lock:
            self._append(line)

    def totals(self, subject: str | None = None) -> Totals:
        """Spent or reserved: in all, today, in this run and, for `subject`, today."""
        book = self._read()
        entries = book.entries.values()
        today = self._now().date()
        who = None if subject is None else subject_digest(subject)
        prefix = self.caps.campaign_prefix
        return Totals(
            total=book.opening + sum((entry.usd for entry in entries), Decimal(0)),
            today=sum((entry.usd for entry in entries if entry.day == today), Decimal(0)),
            run=sum((entry.usd for entry in entries if entry.run == self.run_id), Decimal(0)),
            subject_today=sum(
                (entry.usd for entry in entries if entry.day == today and entry.who == who),
                Decimal(0),
            ),
            campaign=sum(
                (
                    entry.usd
                    for entry in entries
                    if prefix is not None and entry.run.startswith(prefix)
                ),
                Decimal(0),
            ),
        )

    def spent_before(self) -> Decimal:
        """What the opening line says the wallet had spent before the ledger began."""
        return self._read().opening

    def calls(self) -> list[CallSpend]:
        """Every call in the ledger, in the order it was reserved."""
        return [
            CallSpend(
                id=key,
                run=entry.run,
                day=entry.day,
                model=entry.model,
                purpose=entry.purpose,
                usd=entry.usd,
                settled=entry.settled,
                **entry.tokens,
            )
            for key, entry in self._read().entries.items()
        ]

    def remaining(self, subject: str | None = None) -> Decimal:
        """The most the next call made for `subject` may cost under every cap."""
        return self.tightest(subject)[1]

    def tightest(self, subject: str | None = None) -> tuple[str, Decimal]:
        """The cap with the least room left for a call made for `subject`, and that
        room."""
        rooms = [
            (cap, max(limit - spent, Decimal(0)))
            for cap, limit, spent in self._limits(self.totals(subject), subject)
        ]
        return min(rooms, key=lambda room: room[1])

    def _limits(self, totals: Totals, subject: str | None) -> list[tuple[str, Decimal, Decimal]]:
        limits = [("total", self.caps.total_usd, totals.total)]
        if self.caps.daily_usd is not None:
            limits.append(("daily", self.caps.daily_usd, totals.today))
        if self.caps.run_usd is not None:
            limits.append(("run", self.caps.run_usd, totals.run))
        if self.caps.subject_daily_usd is not None and subject is not None:
            limits.append(("subject_daily", self.caps.subject_daily_usd, totals.subject_today))
        if self.caps.campaign_usd is not None:
            limits.append(("campaign", self.caps.campaign_usd, totals.campaign))
        return limits

    def _check(self, totals: Totals, needed: Decimal, subject: str | None) -> None:
        for cap, limit, spent in self._limits(totals, subject):
            if spent + needed > limit:
                raise BudgetExceededError(cap, limit, spent, needed)

    def _append(self, line: Mapping[str, Any]) -> None:
        if not self.path.exists():
            raise LedgerMissingError(f"{self.path.name} does not exist; run `{START_COMMAND}`")
        with self.path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(line, separators=(",", ":")) + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    def _read(self) -> _Book:
        """The opening balance, and every reservation by id at its settled cost if it
        has one."""
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            raise LedgerMissingError(
                f"{self.path.name} does not exist; run `{START_COMMAND}`"
            ) from None
        opening: Decimal | None = None
        entries: dict[str, _Entry] = {}
        for number, raw in enumerate(text.splitlines(), 1):
            if not raw.strip():
                continue
            try:
                line = json.loads(raw)
                event, key, usd = line["event"], line["id"], _amount(line["usd"])
                if opening is None:
                    if event != OPEN:
                        raise LedgerCorruptError(
                            f"{self.path.name} does not begin with its opening line"
                        )
                    opening = usd
                elif event == RESERVE and key not in entries:
                    at = dt.datetime.fromisoformat(line["at"]).astimezone(dt.UTC)
                    entries[key] = _Entry(
                        usd,
                        at.date(),
                        str(line["run"]),
                        model=str(line.get("model", "")),
                        purpose=str(line.get("purpose", "")),
                        who=str(line.get("who", "")),
                    )
                elif event == SETTLE and key in entries:
                    entry = entries[key]
                    entry.usd, entry.settled = usd, True
                    entry.tokens = {name: int(line[name]) for name in TOKEN_KEYS if name in line}
                else:
                    raise LedgerCorruptError(f"{self.path.name} line {number}: unexpected {event}")
            except (ValueError, KeyError, TypeError, AttributeError) as error:
                raise LedgerCorruptError(
                    f"{self.path.name} line {number} cannot be read"
                ) from error
        if opening is None:
            raise LedgerCorruptError(f"{self.path.name} does not begin with its opening line")
        return _Book(opening, entries)


def _amount(value: object) -> Decimal:
    try:
        amount = Decimal(str(value))
    except InvalidOperation as error:
        raise ValueError("not an amount") from error
    if not amount.is_finite() or amount < 0:
        raise ValueError("not a non-negative amount")
    return amount
