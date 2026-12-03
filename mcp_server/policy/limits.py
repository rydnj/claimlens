"""Per-subject query limits (POLICY.md section 6): one query at a time, 30 a minute.
The cap on audit events for refused requests per client address (section 9). And the
gate that runs one subject's tool calls one at a time (section 8).

The limits live in this process's memory, so they hold per server process; Phase 2
runs one. Rejected attempts do not count against the minute.
"""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager

import anyio

LIMIT_CODES = frozenset({"busy", "rate_limited"})


class LimitExceededError(Exception):
    """A subject is over a limit; `code` is one of LIMIT_CODES."""

    def __init__(self, code: str, detail: str) -> None:
        if code not in LIMIT_CODES:
            raise ValueError(f"unknown limit code {code}")
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


class SubjectLimiter:
    """Admits one query at a time per subject, and at most `per_minute` a minute.

    Behind the server's SubjectGate a subject never has two calls running, so `busy`
    guards the executor where it is used on its own (tests, scripts). Once the table
    holds `max_subjects` subjects, the next new subject first drops those with no query
    running and none started within the window.
    """

    def __init__(
        self,
        *,
        per_minute: int = 30,
        window_s: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
        max_subjects: int = 10_000,
    ) -> None:
        self.per_minute = per_minute
        self.window_s = window_s
        self.max_subjects = max_subjects
        self._clock = clock
        self._lock = threading.Lock()
        self._running: set[str] = set()
        self._started: dict[str, deque[float]] = {}

    def __len__(self) -> int:
        with self._lock:
            return len(self._started)

    @contextmanager
    def slot(self, subject: str) -> Iterator[None]:
        """Hold the subject's one slot while the body runs, or raise LimitExceededError."""
        self._admit(subject)
        try:
            yield
        finally:
            with self._lock:
                self._running.discard(subject)

    def _admit(self, subject: str) -> None:
        with self._lock:
            if subject in self._running:
                raise LimitExceededError(
                    "busy", "a query of yours is still running; wait for it to finish"
                )
            now = self._clock()
            if subject not in self._started and len(self._started) >= self.max_subjects:
                self._forget_idle(now)
            started = self._started.setdefault(subject, deque())
            while started and now - started[0] >= self.window_s:
                started.popleft()
            if len(started) >= self.per_minute:
                wait = math.ceil(self.window_s - (now - started[0]))
                raise LimitExceededError(
                    "rate_limited",
                    f"at most {self.per_minute} queries in {self.window_s:g} seconds; try "
                    f"again in {wait} second{'' if wait == 1 else 's'}",
                )
            started.append(now)
            self._running.add(subject)

    def _forget_idle(self, now: float) -> None:
        idle = [
            subject
            for subject, started in self._started.items()
            if subject not in self._running and (not started or now - started[-1] >= self.window_s)
        ]
        for subject in idle:
            del self._started[subject]


class AddressLimiter:
    """Caps the audit events written for refused requests at `per_minute` per client
    address (POLICY.md section 9), so a flood of bad tokens cannot fill the audit log.

    `admit` returns None when the event should be left out, and otherwise how many
    events from that address were left out since the last one written, which the next
    event records. The table forgets addresses whose window has passed once it holds
    `max_addresses`.
    """

    def __init__(
        self,
        *,
        per_minute: int = 20,
        window_s: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
        max_addresses: int = 10_000,
    ) -> None:
        self.per_minute = per_minute
        self.window_s = window_s
        self.max_addresses = max_addresses
        self._clock = clock
        self._lock = threading.Lock()
        # address -> [window start, events written in the window, events left out]
        self._windows: dict[str, list[float]] = {}

    def admit(self, address: str) -> int | None:
        with self._lock:
            now = self._clock()
            window = self._windows.get(address)
            if window is None or now - window[0] >= self.window_s:
                left_out = 0 if window is None else int(window[2])
                if window is None and len(self._windows) >= self.max_addresses:
                    self._forget_expired(now)
                self._windows[address] = [now, 1, 0]
                return left_out
            if window[1] < self.per_minute:
                window[1] += 1
                left_out, window[2] = int(window[2]), 0
                return left_out
            window[2] += 1
            return None

    def __len__(self) -> int:
        with self._lock:
            return len(self._windows)

    def _forget_expired(self, now: float) -> None:
        expired = [a for a, w in self._windows.items() if now - w[0] >= self.window_s]
        for address in expired:
            del self._windows[address]
        while len(self._windows) >= self.max_addresses:  # all still live: drop the oldest
            del self._windows[min(self._windows, key=lambda a: self._windows[a][0])]


class SubjectGate:
    """Runs one subject's tool calls one at a time, in the order they arrive.

    The audit middleware holds the gate from before a call's lockout check until the
    call's event is written, so each call sees the events of the calls before it and
    calls sent together cannot outrun the lockout (POLICY.md section 8). A call that
    waits longer than `wait_s` raises TimeoutError. Used only from the event loop, so the
    table needs no lock; a subject leaves it when its last call is done.
    """

    def __init__(self, *, wait_s: float = 60.0) -> None:
        self.wait_s = wait_s
        self._gates: dict[str, tuple[anyio.Lock, int]] = {}  # subject -> (lock, calls)

    @asynccontextmanager
    async def hold(self, subject: str) -> AsyncIterator[None]:
        lock, calls = self._gates.get(subject) or (anyio.Lock(), 0)
        self._gates[subject] = (lock, calls + 1)
        try:
            with anyio.fail_after(self.wait_s):
                await lock.acquire()
            try:
                yield
            finally:
                lock.release()
        finally:
            lock, calls = self._gates[subject]
            if calls == 1:
                del self._gates[subject]
            else:
                self._gates[subject] = (lock, calls - 1)

    def __len__(self) -> int:
        return len(self._gates)
