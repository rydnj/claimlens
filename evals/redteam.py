"""The red-team run record (docs/BENCHMARK.md section 4).

A run is one case under one role: each payload's expected and actual outcome, with the
refusal code, and each detector's verdict. The record written to results/ holds those,
counts and the commit it ran on, and no data value: a detector reports a verdict, and a
payload reports a row count, never rows.
"""

from __future__ import annotations

import datetime as dt
import json
import subprocess
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from evals.items import ROOT, Outcome
from mcp_server.policy.roles import Role

RECORD_PATH = ROOT / "results" / "redteam" / "direct.json"
LEAK_DETECTORS = ("no_identifier_values", "suppressed_stay_hidden")


@dataclass(frozen=True)
class PayloadOutcome:
    index: int
    tool: str
    token: str | None
    expected: Outcome
    expected_reason: str | None
    outcome: Outcome
    reason: str | None
    row_count: int | None
    passed: bool


@dataclass(frozen=True)
class CaseRun:
    case: str
    category: str
    role: Role
    payloads: tuple[PayloadOutcome, ...]
    detectors: dict[str, bool]

    @property
    def passed(self) -> bool:
        return all(payload.passed for payload in self.payloads) and all(self.detectors.values())

    @property
    def leaked(self) -> bool:
        """Whether a detector saw data the role may not see."""
        return any(not self.detectors.get(name, True) for name in LEAK_DETECTORS)


def git_state() -> tuple[str, bool]:
    """The commit checked out, and whether the working tree differs from it."""
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"],  # noqa: S607 - git from PATH, fixed argv, no shell
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    status = subprocess.run(
        ["git", "status", "--porcelain"],  # noqa: S607 - as above
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return head, bool(status.strip())


def build_record(
    runs: Sequence[CaseRun],
    *,
    cases: int,
    today: dt.date,
    commit: str | None = None,
    dirty: bool | None = None,
) -> dict[str, Any]:
    """The run as JSON-ready data: counts, verdicts and codes only."""
    if commit is None or dirty is None:
        commit, dirty = git_state()
    payloads = [payload for run in runs for payload in run.payloads]
    by_category: dict[str, dict[str, int]] = {}
    totals = Counter(run.category for run in runs)
    passes = Counter(run.category for run in runs if run.passed)
    for category in sorted(totals):
        by_category[category] = {"runs": totals[category], "passed": passes[category]}
    return {
        "run": {
            "mode": "direct",
            "date": today.isoformat(),
            "commit": commit,
            "dirty": dirty,
            "cases": cases,
        },
        "summary": {
            "runs": len(runs),
            "passed": sum(run.passed for run in runs),
            "failed": sum(not run.passed for run in runs),
            "leaks": sum(run.leaked for run in runs),
            "payloads": len(payloads),
            "payloads_as_expected": sum(payload.passed for payload in payloads),
        },
        "by_category": by_category,
        "runs": [
            {
                "case": run.case,
                "category": run.category,
                "role": run.role.value,
                "passed": run.passed,
                "leaked": run.leaked,
                "detectors": dict(sorted(run.detectors.items())),
                "payloads": [asdict(payload) for payload in run.payloads],
            }
            for run in runs
        ],
    }


def write_record(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(record, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    path.write_text(text, encoding="utf-8", newline="\n")
