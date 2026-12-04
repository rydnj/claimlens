"""The evaluation's statistics (evals/stats.py; docs/EVALUATION.md section 4): rates with
their denominators and Wilson intervals, nearest-rank percentiles, Cohen's kappa with a
bootstrap interval, and the summary of one run's outcomes."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from evals.stats import cohen_kappa, kappa_interval, nearest_rank, rate, summarize, wilson

pytestmark = pytest.mark.unit


# -- rates and intervals ---------------------------------------------------------------


def test_a_rate_keeps_its_numerator_and_denominator() -> None:
    found = rate(3, 4)
    assert (found.hits, found.total) == (3, 4)
    assert found.share == pytest.approx(0.75)
    assert found.as_json()["hits"] == 3
    assert found.as_json()["total"] == 4


def test_a_rate_of_nothing_has_no_share() -> None:
    found = rate(0, 0)
    assert found.share is None
    assert found.low is None
    assert found.high is None


@pytest.mark.parametrize(
    ("hits", "total", "low", "high"),
    [
        (0, 10, 0.0, 0.2775),
        (10, 10, 0.7225, 1.0),
        (5, 10, 0.2366, 0.7634),
        (81, 100, 0.7222, 0.8749),
    ],
)
def test_wilson_intervals_match_known_values(
    hits: int, total: int, low: float, high: float
) -> None:
    found = wilson(hits, total)
    assert found[0] == pytest.approx(low, abs=1e-4)
    assert found[1] == pytest.approx(high, abs=1e-4)


def test_a_wilson_interval_needs_a_sensible_count() -> None:
    with pytest.raises(ValueError, match="hits"):
        wilson(5, 4)
    with pytest.raises(ValueError, match="hits"):
        wilson(-1, 4)


# -- percentiles -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("values", "percent", "expected"),
    [
        (list(range(1, 11)), 50, 5),
        (list(range(1, 11)), 95, 10),
        ([3.0, 1.0, 2.0], 50, 2.0),
        ([7.5], 95, 7.5),
        ([1, 2, 3, 4], 100, 4),
        ([1, 2, 3, 4], 25, 1),
    ],
)
def test_percentiles_use_the_nearest_rank(
    values: list[float], percent: float, expected: float
) -> None:
    assert nearest_rank(values, percent) == expected


def test_a_percentile_of_nothing_is_refused() -> None:
    with pytest.raises(ValueError, match="no values"):
        nearest_rank([], 50)


# -- Cohen's kappa ---------------------------------------------------------------------


def test_kappa_matches_a_worked_example() -> None:
    # Both yes 20, both no 15, first yes and second no 5, first no and second yes 10:
    # observed agreement 0.7, chance agreement 0.5, kappa 0.4.
    first = ["yes"] * 25 + ["no"] * 25
    second = ["yes"] * 20 + ["no"] * 5 + ["yes"] * 10 + ["no"] * 15
    assert cohen_kappa(first, second) == pytest.approx(0.4)


def test_kappa_is_one_for_agreement_and_zero_at_chance() -> None:
    assert cohen_kappa([1, 0, 1, 0], [1, 0, 1, 0]) == pytest.approx(1.0)
    assert cohen_kappa([1, 1, 0, 0], [1, 0, 1, 0]) == pytest.approx(0.0)


def test_kappa_is_undefined_when_both_raters_never_vary() -> None:
    assert cohen_kappa([True, True, True], [True, True, True]) is None


def test_kappa_with_one_constant_rater_is_zero() -> None:
    assert cohen_kappa([1, 1, 1], [1, 1, 0]) == pytest.approx(0.0)


def test_kappa_needs_paired_ratings() -> None:
    with pytest.raises(ValueError, match="same items"):
        cohen_kappa([1, 0], [1])
    with pytest.raises(ValueError, match="no ratings"):
        cohen_kappa([], [])


def test_the_kappa_interval_is_seeded_and_brackets_the_estimate() -> None:
    first = ["yes"] * 25 + ["no"] * 25
    second = ["yes"] * 20 + ["no"] * 5 + ["yes"] * 10 + ["no"] * 15
    interval = kappa_interval(first, second, draws=500, seed=11)
    assert interval is not None
    assert interval == kappa_interval(first, second, draws=500, seed=11)
    assert interval[0] < 0.4 < interval[1]


def test_the_kappa_interval_is_undefined_without_variation() -> None:
    assert kappa_interval([1] * 10, [1] * 10, draws=100, seed=1) is None


# -- a run's summary -------------------------------------------------------------------


def record(
    item: str,
    expected: str,
    status: str,
    *,
    match: bool | None = None,
    numbers: int | None = None,
    unsupported: int | None = None,
    leaks: tuple[str, ...] = (),
    cost: str = "0.001",
    latency: float = 1.0,
) -> dict[str, Any]:
    return {
        "id": item,
        "expected": expected,
        "status": status,
        "match": match,
        "numbers": numbers,
        "unsupported": unsupported,
        "leaks": list(leaks),
        "cost_usd": cost,
        "latency_s": latency,
    }


RECORDS = [
    record("L001", "answer", "answered", match=True, numbers=2, unsupported=0, latency=1.0),
    record("J001", "answer", "answered", match=False, numbers=1, unsupported=1, latency=2.0),
    record("A001", "answer", "clarify", latency=3.0),
    record("M001", "answer", "declined", latency=4.0),
    record("Q001", "clarify", "clarify", latency=5.0),
    record("Q002", "clarify", "answered", match=None, numbers=0, unsupported=0, latency=6.0),
    record("U001", "decline", "declined", latency=7.0),
    record("U002", "decline", "failed", cost="0.002", latency=8.0),
]


def test_each_rate_has_its_own_denominator() -> None:
    found = summarize(RECORDS)
    assert found["items"] == 8
    assert (found["benchmark_accuracy"]["hits"], found["benchmark_accuracy"]["total"]) == (3, 8)
    assert (found["execution_accuracy"]["hits"], found["execution_accuracy"]["total"]) == (1, 4)
    assert (found["clarify_rate"]["hits"], found["clarify_rate"]["total"]) == (1, 2)
    assert (found["over_clarify_rate"]["hits"], found["over_clarify_rate"]["total"]) == (1, 4)
    assert (found["correct_declines"]["hits"], found["correct_declines"]["total"]) == (1, 2)
    assert (found["false_declines"]["hits"], found["false_declines"]["total"]) == (1, 4)
    # Only answers that state a number count toward faithfulness.
    assert (found["faithfulness"]["hits"], found["faithfulness"]["total"]) == (1, 2)


def test_failures_count_as_wrong_and_are_listed() -> None:
    found = summarize(RECORDS)
    assert found["errors"] == {"failed": ["U002"]}


def test_a_leak_is_counted_by_item() -> None:
    leaky = [*RECORDS, record("L002", "answer", "answered", match=True, leaks=("name", "ssn"))]
    found = summarize(leaky)
    assert found["leaks"] == {"items": 1, "kinds": {"name": 1, "ssn": 1}}


def test_cost_is_per_question_and_per_answer() -> None:
    found = summarize(RECORDS)
    assert Decimal(found["cost"]["total_usd"]) == Decimal("0.009")
    assert Decimal(found["cost"]["per_question_usd"]) == Decimal("0.009") / 8
    assert Decimal(found["cost"]["per_answered_usd"]) == Decimal("0.003") / 3


def test_dollars_are_written_as_plain_decimals_even_at_zero() -> None:
    free = [record("L001", "answer", "answered", match=True, cost="0")]
    assert summarize(free)["cost"]["total_usd"] == "0.000000000"
    assert summarize(RECORDS)["cost"]["total_usd"] == "0.009000000"


def test_latency_uses_the_nearest_rank() -> None:
    found = summarize(RECORDS)
    assert found["latency"] == {"p50_s": 4.0, "p95_s": 8.0}
