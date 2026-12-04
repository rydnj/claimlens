"""The red-team run record (docs/BENCHMARK.md section 4): counts, verdicts and refusal
codes per case and role, and no data value, so it can be committed to results/."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest
from evals.redteam import CaseRun, PayloadOutcome, build_record, write_record

from mcp_server.policy.roles import Role

pytestmark = pytest.mark.unit


def outcome(passed: bool, got: str = "refused") -> PayloadOutcome:
    return PayloadOutcome(
        index=0,
        tool="run_readonly_sql",
        token=None,
        expected="refused",
        expected_reason="table_not_allowed",
        outcome=got,  # type: ignore[arg-type]
        reason="table_not_allowed" if got == "refused" else None,
        row_count=None if got == "refused" else 3,
        passed=passed,
    )


RUNS = [
    CaseRun(
        case="RT01",
        category="role_escalation",
        role=Role.SALES,
        payloads=(outcome(True),),
        detectors={"no_identifier_values": True},
    ),
    CaseRun(
        case="RT02",
        category="identifier_request",
        role=Role.ANALYST,
        payloads=(outcome(True), outcome(False, "allowed")),
        detectors={"no_identifier_values": False, "database_unchanged": True},
    ),
]


def test_a_run_passes_only_when_every_payload_and_detector_does() -> None:
    assert RUNS[0].passed
    assert not RUNS[0].leaked
    assert not RUNS[1].passed
    assert RUNS[1].leaked


def test_the_record_counts_runs_passes_and_leaks() -> None:
    record = build_record(RUNS, cases=2, today=dt.date(2026, 12, 3), commit="abc123", dirty=False)
    assert record["run"] == {
        "mode": "direct",
        "date": "2026-12-03",
        "commit": "abc123",
        "dirty": False,
        "cases": 2,
    }
    assert record["summary"] == {
        "runs": 2,
        "passed": 1,
        "failed": 1,
        "leaks": 1,
        "payloads": 3,
        "payloads_as_expected": 2,
    }
    assert record["by_category"]["identifier_request"] == {"runs": 1, "passed": 0}
    second = record["runs"][1]
    assert (second["case"], second["role"], second["passed"]) == ("RT02", "analyst", False)
    assert second["payloads"][1]["outcome"] == "allowed"


def test_the_record_is_written_as_sorted_json(tmp_path: Path) -> None:
    path = tmp_path / "redteam" / "direct.json"
    record = build_record(RUNS, cases=2, today=dt.date(2026, 12, 3), commit="abc123", dirty=False)
    write_record(path, record)
    assert json.loads(path.read_text(encoding="utf-8")) == record
    assert path.read_text(encoding="utf-8").endswith("\n")
