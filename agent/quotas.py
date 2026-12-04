"""Per-user question quotas, a denial-of-wallet control (docs/plans/phase-3.md,
section 1).

Each verified subject may ask `per_minute` questions in any 60 seconds and `per_day` in
any 24 hours: sliding windows, so a burst at the edge of a window gains nothing. A
refused question is not counted, so a refusal never extends itself.

The counts live in this process. That is enough for one API process, which is what
Phase 3 runs; several processes need a shared store (Redis or the database) instead, and
the spend ledger's caps hold across processes regardless.
"""

from __future__ import annotations

import math
import time
from collections import deque
from collections.abc import Callable

MINUTE_S = 60.0
DAY_S = 86_400.0


class QuotaExceededError(Exception):
    """The subject has asked its quota of questions; `retry_after_s` says when the
    next one will be counted."""

    def __init__(self, window: str, retry_after_s: int) -> None:
        super().__init__(f"the {window} question quota is used up")
        self.window = window
        self.retry_after_s = retry_after_s


class SubjectQuotas:
    """Sliding per-minute and per-day windows of question times, per subject."""

    def __init__(
        self,
        *,
        per_minute: int,
        per_day: int,
        max_subjects: int = 10_000,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if per_minute < 1 or per_day < 1:
            raise ValueError("quotas must allow at least one question")
        self._limits = (("minute", MINUTE_S, per_minute), ("day", DAY_S, per_day))
        self._max_subjects = max_subjects
        self._clock = clock
        self._asked: dict[str, deque[float]] = {}

    def acquire(self, subject: str) -> None:
        """Count one question for `subject`, or raise QuotaExceededError."""
        now = self._clock()
        asked = self._asked.get(subject)
        if asked is None:
            self._forget_idle(now)
            asked = self._asked[subject] = deque()
        while asked and now - asked[0] >= DAY_S:
            asked.popleft()
        for window, length, limit in self._limits:
            recent = [at for at in asked if now - at < length]
            if len(recent) >= limit:
                wait = recent[-limit] + length - now
                raise QuotaExceededError(window, max(1, math.ceil(wait)))
        asked.append(now)

    def refund(self, subject: str) -> None:
        """Give back `subject`'s latest question: the service refused it before anything
        ran (no room in the budget, or no free slot), so it should not count."""
        asked = self._asked.get(subject)
        if asked:
            asked.pop()

    def tracked(self) -> int:
        """How many subjects the windows hold."""
        return len(self._asked)

    def _forget_idle(self, now: float) -> None:
        """Drop subjects with nothing in the last day; past max_subjects, the least
        recently active, so the table cannot grow without bound."""
        if len(self._asked) < self._max_subjects:
            return
        for subject in [
            s for s, asked in self._asked.items() if not asked or now - asked[-1] >= DAY_S
        ]:
            del self._asked[subject]
        while len(self._asked) >= self._max_subjects:
            oldest = min(self._asked, key=lambda s: self._asked[s][-1] if self._asked[s] else 0.0)
            del self._asked[oldest]
