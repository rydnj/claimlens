"""Shared pytest configuration.

Tests are marked by directory, so `pytest -m unit` selects the fast,
database-free suite that the post-edit hook runs. On GitHub Actions, the failed tests
are also named in one error annotation, which anyone can read on the run
(scripts/ci_record.py); the job's log is for signed-in users only.
"""

from __future__ import annotations

import os

import pytest

from scripts.ci_record import failed_tests_annotation

_DIR_MARKERS: dict[str, pytest.MarkDecorator] = {
    "unit": pytest.mark.unit,
    "db": pytest.mark.db,
    "integration": pytest.mark.integration,
}


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    for item in items:
        for directory, marker in _DIR_MARKERS.items():
            if directory in item.path.parts:
                item.add_marker(marker)


def pytest_terminal_summary(terminalreporter: pytest.TerminalReporter) -> None:
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return
    failed = [
        report.nodeid
        for kind in ("failed", "error")
        for report in terminalreporter.stats.get(kind, [])
    ]
    command = failed_tests_annotation(list(dict.fromkeys(failed)))
    if command is not None:
        terminalreporter.write_line(command)
