"""Per-user question quotas (agent/quotas.py), a denial-of-wallet control: sliding
per-minute and per-day windows, with a Retry-After, per subject."""

from __future__ import annotations

import pytest

from agent.quotas import QuotaExceededError, SubjectQuotas


class Clock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


def test_the_minute_window_slides() -> None:
    clock = Clock()
    quotas = SubjectQuotas(per_minute=2, per_day=100, clock=clock)
    quotas.acquire("ana")
    clock.now += 20
    quotas.acquire("ana")
    with pytest.raises(QuotaExceededError) as refused:
        quotas.acquire("ana")
    assert refused.value.window == "minute"
    assert refused.value.retry_after_s == 40
    clock.now += 40
    quotas.acquire("ana")


def test_the_day_window_holds_across_minutes() -> None:
    clock = Clock()
    quotas = SubjectQuotas(per_minute=10, per_day=3, clock=clock)
    for _ in range(3):
        quotas.acquire("ana")
        clock.now += 120
    with pytest.raises(QuotaExceededError) as refused:
        quotas.acquire("ana")
    assert refused.value.window == "day"
    clock.now += 86_400
    quotas.acquire("ana")


def test_a_refused_question_is_not_counted() -> None:
    clock = Clock()
    quotas = SubjectQuotas(per_minute=1, per_day=100, clock=clock)
    quotas.acquire("ana")
    for _ in range(5):
        clock.now += 10
        with pytest.raises(QuotaExceededError):
            quotas.acquire("ana")
    clock.now += 10  # 60 seconds after the one counted question
    quotas.acquire("ana")


def test_subjects_have_their_own_quotas() -> None:
    quotas = SubjectQuotas(per_minute=1, per_day=1, clock=Clock())
    quotas.acquire("ana")
    quotas.acquire("ben")
    with pytest.raises(QuotaExceededError):
        quotas.acquire("ana")


def test_the_subjects_tracked_are_bounded() -> None:
    clock = Clock()
    quotas = SubjectQuotas(per_minute=5, per_day=5, max_subjects=3, clock=clock)
    for subject in ("a", "b", "c", "d", "e"):
        quotas.acquire(subject)
        clock.now += 1
    assert quotas.tracked() <= 3


@pytest.mark.parametrize(("per_minute", "per_day"), [(0, 5), (5, 0)])
def test_a_quota_must_allow_a_question(per_minute: int, per_day: int) -> None:
    with pytest.raises(ValueError, match="at least one"):
        SubjectQuotas(per_minute=per_minute, per_day=per_day)
