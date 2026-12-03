"""Per-subject query limits (POLICY.md section 6): one at a time, 30 a minute. The cap
on audit events for refused requests per client address (section 9). And the gate that
runs one subject's tool calls one at a time, so the lockout sees every earlier call
(section 8)."""

from __future__ import annotations

import anyio
import pytest

from mcp_server.config import DatabaseSettings
from mcp_server.db import Executor
from mcp_server.policy.limits import AddressLimiter, LimitExceededError, SubjectGate, SubjectLimiter


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_a_subject_runs_one_query_at_a_time() -> None:
    limiter = SubjectLimiter()
    with limiter.slot("ana"), pytest.raises(LimitExceededError) as caught, limiter.slot("ana"):
        pass
    assert caught.value.code == "busy"


def test_other_subjects_are_not_held_up() -> None:
    limiter = SubjectLimiter()
    with limiter.slot("ana"), limiter.slot("sam"):
        pass


def test_the_slot_is_released_when_the_query_fails() -> None:
    limiter = SubjectLimiter()
    with pytest.raises(ValueError, match="boom"), limiter.slot("ana"):
        raise ValueError("boom")
    with limiter.slot("ana"):
        pass


def test_a_subject_gets_30_queries_a_minute() -> None:
    clock = FakeClock()
    limiter = SubjectLimiter(clock=clock)
    for _ in range(30):
        with limiter.slot("ana"):
            pass
    with pytest.raises(LimitExceededError) as caught, limiter.slot("ana"):
        pass
    assert caught.value.code == "rate_limited"
    assert "60 seconds" in caught.value.detail
    with limiter.slot("sam"):
        pass  # the minute is per subject


def test_the_minute_slides() -> None:
    clock = FakeClock()
    limiter = SubjectLimiter(clock=clock)
    for _ in range(30):
        with limiter.slot("ana"):
            pass
    clock.now = 1000.0 + 59.9
    with pytest.raises(LimitExceededError) as caught, limiter.slot("ana"):
        pass
    assert "1 second" in caught.value.detail  # 0.1 s, rounded up
    clock.now = 1000.0 + 60.0
    with limiter.slot("ana"):
        pass


def test_rejected_attempts_do_not_count() -> None:
    clock = FakeClock()
    limiter = SubjectLimiter(per_minute=2, clock=clock)
    with limiter.slot("ana"), pytest.raises(LimitExceededError), limiter.slot("ana"):
        pass  # busy: not counted
    with limiter.slot("ana"):
        pass
    for _ in range(5):
        with pytest.raises(LimitExceededError), limiter.slot("ana"):
            pass  # rate limited: not counted
    clock.now += 60
    with limiter.slot("ana"), pytest.raises(LimitExceededError) as caught, limiter.slot("ana"):
        pass
    assert caught.value.code == "busy"


def test_the_limiter_forgets_subjects_whose_minute_has_passed() -> None:
    clock = FakeClock()
    limiter = SubjectLimiter(clock=clock, max_subjects=3)
    for subject in ("ana", "sam", "kim"):
        with limiter.slot(subject):
            pass
    clock.now += 60
    with limiter.slot("lee"):  # a full table drops subjects with no query in the minute
        pass
    assert len(limiter) == 1


def test_limit_codes_are_checked() -> None:
    with pytest.raises(ValueError, match="unknown limit code"):
        LimitExceededError("slow", "x")


def test_the_executor_keeps_the_limiter_it_is_given() -> None:
    # A new limiter tracks no subject, so its length is 0 and it is falsy: the executor
    # must test for None, not truth, or it swaps the caller's limits for the defaults.
    limiter = SubjectLimiter(per_minute=1)
    assert not limiter
    executor = Executor(DatabaseSettings(), limiter=limiter)
    assert executor.limiter is limiter


# -- audit events for refused requests (POLICY.md section 9) --------------------------


def test_refused_requests_are_recorded_up_to_a_cap_per_address() -> None:
    clock = FakeClock()
    limiter = AddressLimiter(per_minute=2, clock=clock)
    assert [limiter.admit("10.0.0.1") for _ in range(4)] == [0, 0, None, None]
    assert limiter.admit("10.0.0.2") == 0  # another address has its own cap


def test_the_next_recorded_event_counts_the_ones_left_out() -> None:
    clock = FakeClock()
    limiter = AddressLimiter(per_minute=1, clock=clock)
    assert limiter.admit("10.0.0.1") == 0
    assert limiter.admit("10.0.0.1") is None
    assert limiter.admit("10.0.0.1") is None
    clock.now += 60
    assert limiter.admit("10.0.0.1") == 2
    assert limiter.admit("10.0.0.1") is None


def test_the_address_table_stays_bounded() -> None:
    clock = FakeClock()
    limiter = AddressLimiter(per_minute=1, clock=clock, max_addresses=3)
    for n in range(3):
        limiter.admit(f"10.0.0.{n}")
    clock.now += 60
    limiter.admit("10.0.1.1")  # the expired windows are dropped to make room
    assert len(limiter) <= 3


@pytest.mark.anyio
async def test_one_subjects_calls_run_one_at_a_time_in_arrival_order() -> None:
    gate = SubjectGate()
    order: list[str] = []

    async def call(name: str) -> None:
        async with gate.hold("ana"):
            order.append(f"{name} in")
            await anyio.sleep(0.01)
            order.append(f"{name} out")

    async with anyio.create_task_group() as group:
        for name in ("first", "second", "third"):
            group.start_soon(call, name)
            await anyio.sleep(0)
    assert order == ["first in", "first out", "second in", "second out", "third in", "third out"]


@pytest.mark.anyio
async def test_other_subjects_do_not_wait() -> None:
    gate = SubjectGate()
    with anyio.fail_after(1):
        async with gate.hold("ana"), gate.hold("sam"):
            pass


@pytest.mark.anyio
async def test_a_call_that_waits_too_long_is_refused() -> None:
    gate = SubjectGate(wait_s=0.05)
    holding, release = anyio.Event(), anyio.Event()

    async def first() -> None:
        async with gate.hold("ana"):
            holding.set()
            await release.wait()

    async with anyio.create_task_group() as group:
        group.start_soon(first)
        await holding.wait()
        with pytest.raises(TimeoutError):
            async with gate.hold("ana"):
                pass
        release.set()
    assert len(gate) == 0


@pytest.mark.anyio
async def test_the_gate_forgets_a_subject_once_its_calls_are_done() -> None:
    gate = SubjectGate()
    async with gate.hold("ana"):
        assert len(gate) == 1
    assert len(gate) == 0
    with pytest.raises(RuntimeError):
        async with gate.hold("sam"):
            raise RuntimeError("the call failed")
    assert len(gate) == 0
