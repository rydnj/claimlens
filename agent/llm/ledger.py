"""The spend ledger and budget guard (docs/plans/phase-3.md, section 1).

Before a model call, the client reserves the call's worst case; the reservation is
refused if it would take the money spent or reserved past the total cap, the day's cap
(UTC) or this run's cap. After the call it settles at the real cost. A reservation that
never settles, because its process died, stays counted at its worst case.

The ledger is a JSON lines file of amounts and token counts, never prompt text. It is
read whole before every reservation, so reservations other processes have written
count too. Two processes reserving at the same instant can each miss the other's line;
reserving the worst case bounds that overrun to one call each, and the total cap sits a
dollar below the wallet (section 1).

A line that cannot be read stops all spending (LedgerCorruptError) rather than count as
nothing.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from agent.llm.pricing import Usage

RESERVE = "reserve"
SETTLE = "settle"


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
    """A ledger line could not be read, so no spending is allowed until it is fixed."""


@dataclass(frozen=True)
class Caps:
    """Spending limits in US dollars; None means no limit of that kind."""

    total_usd: Decimal
    daily_usd: Decimal | None = None
    run_usd: Decimal | None = None


@dataclass(frozen=True)
class Totals:
    """Money spent or reserved: in all, today (UTC) and in this run."""

    total: Decimal
    today: Decimal
    run: Decimal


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
    settled: bool = False
    tokens: dict[str, int] = field(default_factory=dict)


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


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
        self.path = path
        self.caps = caps
        self.run_id = run_id
        self._now = now
        self._lock = asyncio.Lock()

    async def reserve(self, *, worst_case: Decimal, model: str, purpose: str) -> Reservation:
        """Hold `worst_case` for one call, or raise BudgetExceededError."""
        if not worst_case.is_finite() or worst_case < 0:
            raise ValueError("a reservation must be a non-negative amount")
        async with self._lock:
            self._check(self.totals(), worst_case)
            reservation = Reservation(uuid.uuid4().hex, worst_case, model, purpose)
            self._append(
                {
                    "event": RESERVE,
                    "id": reservation.id,
                    "at": self._now().isoformat(),
                    "run": self.run_id,
                    "model": model,
                    "purpose": purpose,
                    "usd": str(worst_case),
                }
            )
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

    def totals(self) -> Totals:
        """Spent or reserved: in all, today and in this run."""
        entries = self._read()
        today = self._now().date()
        return Totals(
            total=sum((entry.usd for entry in entries.values()), Decimal(0)),
            today=sum((entry.usd for entry in entries.values() if entry.day == today), Decimal(0)),
            run=sum(
                (entry.usd for entry in entries.values() if entry.run == self.run_id), Decimal(0)
            ),
        )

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
            for key, entry in self._read().items()
        ]

    def remaining(self) -> Decimal:
        """The most the next call may cost under every cap."""
        totals = self.totals()
        left = [limit - spent for _, limit, spent in self._limits(totals)]
        return max(min(left), Decimal(0))

    def _limits(self, totals: Totals) -> list[tuple[str, Decimal, Decimal]]:
        limits = [("total", self.caps.total_usd, totals.total)]
        if self.caps.daily_usd is not None:
            limits.append(("daily", self.caps.daily_usd, totals.today))
        if self.caps.run_usd is not None:
            limits.append(("run", self.caps.run_usd, totals.run))
        return limits

    def _check(self, totals: Totals, needed: Decimal) -> None:
        for cap, limit, spent in self._limits(totals):
            if spent + needed > limit:
                raise BudgetExceededError(cap, limit, spent, needed)

    def _append(self, line: Mapping[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(line, separators=(",", ":")) + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    def _read(self) -> dict[str, _Entry]:
        """Every reservation by id, at its settled cost if it has one."""
        if not self.path.exists():
            return {}
        entries: dict[str, _Entry] = {}
        for number, raw in enumerate(self.path.read_text(encoding="utf-8").splitlines(), 1):
            if not raw.strip():
                continue
            try:
                line = json.loads(raw)
                event, key, usd = line["event"], line["id"], _amount(line["usd"])
                if event == RESERVE and key not in entries:
                    at = dt.datetime.fromisoformat(line["at"]).astimezone(dt.UTC)
                    entries[key] = _Entry(
                        usd,
                        at.date(),
                        str(line["run"]),
                        model=str(line.get("model", "")),
                        purpose=str(line.get("purpose", "")),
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
        return entries


def _amount(value: object) -> Decimal:
    try:
        amount = Decimal(str(value))
    except InvalidOperation as error:
        raise ValueError("not an amount") from error
    if not amount.is_finite() or amount < 0:
        raise ValueError("not a non-negative amount")
    return amount
