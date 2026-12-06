"""Count the project's tests and write results/tests/counts.json.

The web's "How it's built" page says how many tests guard ClaimLens. Like every number the
web shows, that count comes from a file in results/ (CLAUDE.md), and this script writes it:
- pytest collects each suite by the marker CI runs it with, and runs no test;
- Vitest runs the web's unit tests, which need no network and call no model;
- Playwright lists its end-to-end tests and starts no server.

    uv run python -m scripts.count_tests
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
COUNTS = ROOT / "results" / "tests" / "counts.json"
GENERATED = "by uv run python -m scripts.count_tests; do not edit by hand"

# Each Python suite with the marker expression CI runs it by (.github/workflows/ci.yml).
PYTHON_SUITES = {
    "unit": "unit",
    "db": "db",
    "integration": "integration and not redteam",
    "redteam": "redteam",
}


def _last_line(output: str) -> str:
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    return lines[-1] if lines else ""


def collected(output: str) -> int:
    """The number of tests pytest's --collect-only summary reports; errors are refused."""
    line = _last_line(output)
    if "error" in line:
        raise ValueError(f"pytest's collection had errors: {line}")
    match = re.fullmatch(r"(\d+)(?:/\d+)? tests? collected\b.*", line)
    if match is None:
        raise ValueError("no collection summary in pytest's output")
    return int(match.group(1))


def listed(output: str) -> int:
    """The number of tests Playwright's --list summary reports."""
    match = re.search(r"^Total: (\d+) tests? in \d+ files?$", output, flags=re.MULTILINE)
    if match is None:
        raise ValueError("no test list summary in Playwright's output")
    return int(match.group(1))


def vitest_total(report: str) -> int:
    """Every test in Vitest's JSON report; a report with a failed test is refused."""
    data = json.loads(report)
    if data["numFailedTests"]:
        raise ValueError(f"{data['numFailedTests']} web unit tests failed")
    return int(data["numTotalTests"])


def _tool(name: str) -> str:
    found = shutil.which(name)
    if found is None:
        raise SystemExit(f"{name} is not on PATH")
    return found


def _run(command: list[str], cwd: Path, env: dict[str, str] | None = None) -> str:
    done = subprocess.run(  # noqa: S603 - fixed argv: our interpreter, git, and the web's pinned tools
        command,
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    return done.stdout + done.stderr


COLLECT = (sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider")


def python_counts() -> dict[str, int]:
    return {
        suite: collected(_run([*COLLECT, "-m", marker], ROOT))
        for suite, marker in PYTHON_SUITES.items()
    }


def web_counts() -> dict[str, int]:
    node = _tool("node")
    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp) / "vitest.json"
        vitest = (node, "node_modules/vitest/vitest.mjs", "run", "--reporter=json")
        _run([*vitest, f"--outputFile={report}"], WEB)
        unit = vitest_total(report.read_text(encoding="utf-8"))
    # Without E2E_BASE_URL, Playwright lists the mock-mode suite (web/playwright.config.ts).
    env = {key: value for key, value in os.environ.items() if key != "E2E_BASE_URL"}
    e2e = listed(_run([node, "node_modules/@playwright/test/cli.js", "test", "--list"], WEB, env))
    return {"unit": unit, "e2e": e2e}


def build() -> dict[str, Any]:
    git = _tool("git")
    python = python_counts()
    web = web_counts()
    return {
        "generated": GENERATED,
        "date": datetime.now(UTC).date().isoformat(),
        "commit": _run([git, "rev-parse", "HEAD"], ROOT).strip(),
        "dirty": bool(_run([git, "status", "--porcelain"], ROOT).strip()),
        "method": {
            "python": "pytest --collect-only -m MARKER, each suite as CI runs it; no test runs",
            "web_unit": "vitest run --reporter=json; no network, no model",
            "e2e": "playwright test --list in mock mode; no server starts",
        },
        "python": python,
        "web": web,
        "total": sum(python.values()) + sum(web.values()),
    }


def main() -> int:
    record = build()
    COUNTS.parent.mkdir(parents=True, exist_ok=True)
    COUNTS.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"{COUNTS.relative_to(ROOT).as_posix()}: {record['total']} tests")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
