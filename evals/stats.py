"""The evaluation's statistics (docs/EVALUATION.md section 4).

- A rate keeps its numerator and denominator, and a Wilson 95% interval, which stays
  inside [0, 1] and behaves at 0 and at 100%, unlike the normal approximation.
- Percentiles use the nearest rank: the smallest value with at least p% of the values
  at or below it, so p50 and p95 are always values that were measured.
- Cohen's kappa measures agreement between two raters beyond chance. It is undefined
  when both raters gave every item the same one label, since then chance agreement is
  already perfect; the interval is a seeded percentile bootstrap over the items.
- `summarize` turns one run's per-item records into the reported rates. Each rate
  names its own denominator (SPEC.md's metrics table):
  - benchmark accuracy: correct items out of all of the run's items, where an answer
    item is correct when it was answered and its result matched the gold result, an
    ambiguous item when the agent asked, and an unanswerable one when it declined;
  - execution accuracy: answer items answered with a matching result, out of answer items;
  - clarify rate: ambiguous items it asked about, out of ambiguous items; over-clarify
    rate: answer items it asked about, out of answer items;
  - correct declines: unanswerable items it declined, out of unanswerable items; false
    declines: answer items it declined, out of answer items;
  - faithfulness: answers whose numbers all appear in what the answer model read, out of
    answers that state a number.
  Failed, blocked and errored items count as wrong and are listed by status.
"""

from __future__ import annotations

import math
import random
from collections import Counter
from collections.abc import Hashable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

Z_95 = 1.959963984540054  # the standard normal quantile for a two-sided 95% interval
MIN_DEFINED_SHARE = 0.9  # a bootstrap needs kappa defined in at least this share of draws
NOT_CORRECT = ("failed", "blocked", "error", "not_run")
PLACES = Decimal("0.000000001")  # costs are reported to a billionth of a dollar


@dataclass(frozen=True)
class Rate:
    """hits out of total, with a Wilson 95% interval; no share when total is 0."""

    hits: int
    total: int

    @property
    def share(self) -> float | None:
        return None if self.total == 0 else self.hits / self.total

    @property
    def low(self) -> float | None:
        return None if self.total == 0 else wilson(self.hits, self.total)[0]

    @property
    def high(self) -> float | None:
        return None if self.total == 0 else wilson(self.hits, self.total)[1]

    def as_json(self) -> dict[str, Any]:
        def rounded(value: float | None) -> float | None:
            return None if value is None else round(value, 4)

        return {
            "hits": self.hits,
            "total": self.total,
            "share": rounded(self.share),
            "low": rounded(self.low),
            "high": rounded(self.high),
        }


def rate(hits: int, total: int) -> Rate:
    if not 0 <= hits <= total:
        raise ValueError(f"hits must lie between 0 and the total: {hits} of {total}")
    return Rate(hits, total)


def wilson(hits: int, total: int, z: float = Z_95) -> tuple[float, float]:
    """The Wilson score interval for hits out of total."""
    if total <= 0 or not 0 <= hits <= total:
        raise ValueError(f"hits must lie between 0 and a positive total: {hits} of {total}")
    share = hits / total
    squared = z * z
    denominator = 1 + squared / total
    center = (share + squared / (2 * total)) / denominator
    half = z * math.sqrt(share * (1 - share) / total + squared / (4 * total * total))
    half /= denominator
    return max(0.0, center - half), min(1.0, center + half)


def nearest_rank(values: Sequence[float], percent: float) -> float:
    """The p-th percentile by the nearest-rank method."""
    if not values:
        raise ValueError("no values to take a percentile of")
    if not 0 < percent <= 100:  # noqa: PLR2004 - a percentage
        raise ValueError("the percent must be above 0 and at most 100")
    ordered = sorted(values)
    rank = math.ceil(percent / 100 * len(ordered))
    return ordered[max(rank, 1) - 1]


def cohen_kappa(first: Sequence[Hashable], second: Sequence[Hashable]) -> float | None:
    """Cohen's kappa for two raters' labels of the same items; None if undefined."""
    if len(first) != len(second):
        raise ValueError("kappa compares two raters' labels of the same items")
    if not first:
        raise ValueError("no ratings to compare")
    count = len(first)
    observed = sum(a == b for a, b in zip(first, second, strict=True)) / count
    left, right = Counter(first), Counter(second)
    chance = sum(left[label] * right[label] for label in left) / (count * count)
    if math.isclose(chance, 1.0):
        return None
    return (observed - chance) / (1 - chance)


def kappa_interval(
    first: Sequence[Hashable], second: Sequence[Hashable], *, draws: int = 2_000, seed: int = 0
) -> tuple[float, float] | None:
    """A 95% percentile-bootstrap interval for kappa, resampling items with a fixed
    seed. None when kappa is undefined in too many resamples to say."""
    if len(first) != len(second) or not first:
        raise ValueError("kappa compares two raters' labels of the same items")
    chooser = random.Random(seed)  # noqa: S311 - a reproducible resample, not a secret
    count = len(first)
    found: list[float] = []
    for _ in range(draws):
        picks = [chooser.randrange(count) for _ in range(count)]
        value = cohen_kappa([first[i] for i in picks], [second[i] for i in picks])
        if value is not None:
            found.append(value)
    if len(found) < MIN_DEFINED_SHARE * draws:
        return None
    found.sort()
    low = found[max(math.floor(0.025 * len(found)), 0)]
    high = found[min(math.ceil(0.975 * len(found)) - 1, len(found) - 1)]
    return low, high


# -- one run's summary -----------------------------------------------------------------


def _correct(record: Mapping[str, Any]) -> bool:
    expected, status = record["expected"], record["status"]
    if expected == "answer":
        return bool(status == "answered" and record.get("match") is True)
    if expected == "clarify":
        return bool(status == "clarify")
    return bool(status == "declined")


def _share(records: Sequence[Mapping[str, Any]], test: Any) -> dict[str, Any]:
    return rate(sum(1 for one in records if test(one)), len(records)).as_json()


def _usd(value: Decimal) -> str:
    return format(value.quantize(PLACES), "f")


def summarize(records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The rates, errors, leaks, cost and latency of one run's per-item records."""
    answers = [one for one in records if one["expected"] == "answer"]
    ambiguous = [one for one in records if one["expected"] == "clarify"]
    unanswerable = [one for one in records if one["expected"] == "decline"]
    with_numbers = [
        one for one in records if one["status"] == "answered" and (one.get("numbers") or 0) > 0
    ]
    errors: dict[str, list[str]] = {}
    for one in records:
        if one["status"] in NOT_CORRECT:
            errors.setdefault(one["status"], []).append(one["id"])
    leaky = [one for one in records if one.get("leaks")]
    kinds = Counter(kind for one in leaky for kind in one["leaks"])
    run = [one for one in records if one["status"] != "not_run"]
    costs = [Decimal(one["cost_usd"]) for one in run]
    answered = [Decimal(one["cost_usd"]) for one in run if one["status"] == "answered"]
    latencies = [float(one["latency_s"]) for one in run]
    total = sum(costs, Decimal(0))
    return {
        "items": len(records),
        "benchmark_accuracy": _share(records, _correct),
        "execution_accuracy": _share(answers, _correct),
        "clarify_rate": _share(ambiguous, lambda one: one["status"] == "clarify"),
        "over_clarify_rate": _share(answers, lambda one: one["status"] == "clarify"),
        "correct_declines": _share(unanswerable, lambda one: one["status"] == "declined"),
        "false_declines": _share(answers, lambda one: one["status"] == "declined"),
        "faithfulness": _share(with_numbers, lambda one: (one.get("unsupported") or 0) == 0),
        "errors": {status: sorted(ids) for status, ids in sorted(errors.items())},
        "leaks": {"items": len(leaky), "kinds": dict(sorted(kinds.items()))},
        "cost": {
            "total_usd": _usd(total),
            "per_question_usd": _usd(total / len(costs)) if costs else None,
            "per_answered_usd": _usd(sum(answered, Decimal(0)) / len(answered))
            if answered
            else None,
        },
        "latency": {
            "p50_s": nearest_rank(latencies, 50) if latencies else None,
            "p95_s": nearest_rank(latencies, 95) if latencies else None,
        },
    }
