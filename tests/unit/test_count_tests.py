"""The test counts the web shows (scripts/count_tests.py, results/tests/counts.json).

The count is read from each tool's own summary: pytest's --collect-only line, Vitest's JSON
report and Playwright's --list line. These tests hold the parsing to those formats and the
committed record to its own totals.
"""

from __future__ import annotations

import json

import pytest

from scripts import count_tests


@pytest.mark.parametrize(
    ("line", "count"),
    [
        ("2257/2893 tests collected (636 deselected) in 16.33s", 2257),
        ("5 tests collected in 0.10s", 5),
        ("1 test collected in 0.05s", 1),
    ],
)
def test_pytest_s_collection_line_gives_the_selected_count(line: str, count: int) -> None:
    assert count_tests.collected(f"tests/unit/test_a.py::test_b\n\n{line}\n") == count


def test_a_collection_with_errors_is_refused() -> None:
    with pytest.raises(ValueError, match="collection"):
        count_tests.collected("1 error in 0.40s\n")
    with pytest.raises(ValueError, match="collection"):
        count_tests.collected("3 tests collected, 1 error in 0.40s\n")


def test_playwright_s_list_line_gives_the_count() -> None:
    assert count_tests.listed("  [chromium] a.spec.ts:1:1 x\nTotal: 10 tests in 2 files\n") == 10
    with pytest.raises(ValueError, match="list"):
        count_tests.listed("no tests found\n")


def test_vitest_s_report_counts_every_test_and_refuses_a_failure() -> None:
    assert count_tests.vitest_total(json.dumps({"numTotalTests": 154, "numFailedTests": 0})) == 154
    with pytest.raises(ValueError, match="failed"):
        count_tests.vitest_total(json.dumps({"numTotalTests": 154, "numFailedTests": 1}))


def test_the_committed_record_adds_up() -> None:
    record = json.loads(count_tests.COUNTS.read_text(encoding="utf-8"))
    suites = [*record["python"].values(), *record["web"].values()]
    assert all(isinstance(n, int) and n > 0 for n in suites)
    assert record["total"] == sum(suites)
    assert sorted(record["python"]) == sorted(count_tests.PYTHON_SUITES)
