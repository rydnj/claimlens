"""The done-when run's bookkeeping (scripts/agent_samples.py), with no model or server.

Review 3 found that the verdict compared statuses only, so a sample that answered the
wrong question still counted as expected: the field now says what it checks, and a
separate review file says whether each answer was right (scripts/render_readme.py).
The run's cap must be a real amount: `Infinity` would lift it.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

import pytest

from mcp_server.policy.roles import Role
from scripts.agent_samples import NEEDED, Expected, Sample, _record, _verdict, arguments

TRACE = "0af7651916cd43dd8448eb211c80319c"


def sample(expect: Expected = "answered", sample_id: str = "s1") -> Sample:
    return Sample(id=sample_id, role=Role.ANALYST, question="How many claims?", expect=expect)


def body(status: str = "answered", *, sql: str | None = "SELECT 1 AS one") -> dict[str, Any]:
    return {
        "status": status,
        "table": {"row_count": 1} if sql else None,
        "queries": [{"executed_sql": sql, "refused": None}] if sql else [],
        "metric": None,
        "trace_id": TRACE,
        "usage": {
            "calls": 3,
            "replayed_calls": 0,
            "input_tokens": 100,
            "cached_tokens": 0,
            "output_tokens": 10,
            "reasoning_tokens": 0,
            "cost_usd": "0.0001",
        },
        "checks": {"filtered": [], "unsupported_numbers": []},
    }


def record(
    expect: Expected, status: str, *, sql: str | None = "SELECT 1 AS one", spans: int = 5
) -> dict[str, Any]:
    return _record(
        sample(expect), 200, body(status, sql=sql), 1.0, Counter({TRACE: spans} if spans else {})
    )


# -- what a record says it checked --------------------------------------------------------


def test_a_record_says_its_check_is_of_the_status_only() -> None:
    kept = record("answered", "answered")
    assert kept["status_as_expected"] is True
    assert "as_expected" not in kept


def test_a_failed_request_never_has_the_expected_status() -> None:
    failed = _record(sample(), 503, {"error": {"code": "unavailable"}}, 1.0, Counter())
    assert failed["status_as_expected"] is False
    assert "as_expected" not in failed


# -- the done-when verdict ---------------------------------------------------------------


def met_records() -> list[dict[str, Any]]:
    return (
        [record("answered", "answered") for _ in range(NEEDED["answered"])]
        + [record("clarify", "clarify", sql=None) for _ in range(NEEDED["clarify"])]
        + [record("declined", "declined", sql=None) for _ in range(NEEDED["declined"])]
    )


def test_the_verdict_is_met_when_every_count_is_reached() -> None:
    verdict = _verdict(met_records())
    assert verdict["met"] is True
    assert verdict["answered_with_sql_and_trace"] == NEEDED["answered"]
    assert verdict["clarified"] == NEEDED["clarify"]
    assert verdict["declined"] == NEEDED["declined"]


@pytest.mark.parametrize(
    "spoiled",
    [
        record("answered", "answered", sql=None),  # no SQL ran
        record("answered", "answered", spans=0),  # no trace was written
        record("answered", "clarify", sql=None),  # asked instead of answering
        record("declined", "answered"),  # answered what it should have declined
    ],
    ids=["no SQL", "no trace", "clarified", "answered a declined sample"],
)
def test_an_answer_counts_only_with_sql_a_trace_and_the_expected_status(
    spoiled: dict[str, Any],
) -> None:
    records = met_records()
    records[0] = spoiled
    verdict = _verdict(records)
    assert verdict["answered_with_sql_and_trace"] == NEEDED["answered"] - 1
    assert verdict["met"] is False


def test_a_clarification_or_decline_counts_only_where_expected() -> None:
    records = met_records()
    records[-1] = record("clarify", "declined", sql=None)
    verdict = _verdict(records)
    assert verdict["declined"] == NEEDED["declined"] - 1
    assert verdict["clarified"] == NEEDED["clarify"]
    assert verdict["met"] is False


# -- the run's cap -----------------------------------------------------------------------


@pytest.mark.parametrize("cap", ["Infinity", "inf", "NaN", "sNaN", "0", "-0.01", "ten", ""])
def test_the_cap_must_be_a_positive_finite_amount(
    cap: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as stopped:
        arguments(["--max-usd", cap])
    assert stopped.value.code == 2
    assert "--max-usd" in capsys.readouterr().err


def test_a_real_cap_is_kept_exactly() -> None:
    assert str(arguments(["--max-usd", "0.05"]).max_usd) == "0.05"
    assert str(arguments([]).max_usd) == "0.10"
