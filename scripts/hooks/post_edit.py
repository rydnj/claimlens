"""Claude Code PostToolUse hook: format, lint and unit-test after each edit.

Claude Code sends the hook event as JSON on stdin. For an edited Python file
inside the project this runs `ruff check --fix`, `ruff format`, then `ruff check`
again for the report, on that file, then the fast database-free suite
(`pytest tests/unit -m unit -x -q`). An edited YAML file only triggers the tests,
because the metrics layer and the role column manifests are YAML.

Each step has its own time limit, and together they end before the 150 seconds
`.claude/settings.json` gives the hook, so a slow step is reported rather than the
whole hook being stopped without a word.

It runs on the project's virtualenv interpreter (see post_edit.sh), so neither
uv nor a global Python has to be on the PATH that Claude Code started with.

Exit status follows the hook contract: 0 is silent success, and 2 hands the
short report on stderr back to Claude so a broken edit is fixed straight away.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

FEEDBACK_EXIT = 2
PYTEST_NO_TESTS_COLLECTED = 5
REPORT_LINES = 40
RUFF_TIMEOUT_S = 10  # ruff takes well under a second on one file
PYTEST_TIMEOUT_S = 110

LINT_SUFFIXES = frozenset({".py"})
TEST_SUFFIXES = frozenset({".py", ".yaml", ".yml"})
SKIPPED_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "data",
        "node_modules",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "build",
        "dist",
    }
)


@dataclass(frozen=True)
class Plan:
    """What to run for one edited file."""

    lint: bool
    test: bool


def edited_path(event: object) -> Path | None:
    """Return the file an Edit, Write or MultiEdit call touched, if any."""
    if not isinstance(event, dict):
        return None
    for section, key in (("tool_input", "file_path"), ("tool_response", "filePath")):
        block = event.get(section)
        if isinstance(block, dict):
            value = block.get(key)
            if isinstance(value, str) and value:
                return Path(value)
    return None


def plan_for(path: Path, project_dir: Path) -> Plan:
    """Lint Python files, and test after Python or YAML edits, inside the project only."""
    full = path if path.is_absolute() else project_dir / path
    try:
        relative = full.resolve().relative_to(project_dir.resolve())
    except ValueError:
        return Plan(lint=False, test=False)
    if SKIPPED_DIRS.intersection(relative.parts):
        return Plan(lint=False, test=False)
    suffix = full.suffix.lower()
    return Plan(lint=suffix in LINT_SUFFIXES, test=suffix in TEST_SUFFIXES)


def tail(text: str, limit: int = REPORT_LINES) -> str:
    """Keep the last `limit` lines, where pytest and ruff print their summary."""
    lines = text.strip().splitlines()
    if len(lines) <= limit:
        return "\n".join(lines)
    omitted = len(lines) - limit
    return "\n".join([f"... {omitted} earlier lines omitted", *lines[-limit:]])


def run_module(args: list[str], cwd: Path, timeout: int) -> tuple[int, str]:
    """Run `python -m <args>` on this interpreter and return (exit code, output)."""
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    try:
        done = subprocess.run(  # noqa: S603 - fixed argv on our own interpreter, no shell
            [sys.executable, "-m", *args],
            cwd=cwd,
            env=env,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return 1, f"timed out after {timeout} s"
    return done.returncode, f"{done.stdout}\n{done.stderr}"


def check(path: Path, project_dir: Path) -> list[str]:
    """Run the checks this file needs and return one report per failure."""
    plan = plan_for(path, project_dir)
    problems: list[str] = []
    if plan.lint:
        # Fix, format, then lint again for the report: the formatter wraps long
        # lines that a lint run before it would wrongly report. Unused imports
        # (F401) are neither removed nor reported here, because an import often
        # lands one edit before its first use; `ruff check .` still catches them.
        target = str(path)
        lint_args = ["ruff", "check", "--force-exclude", "--quiet", "--output-format", "concise"]
        run_module(
            [*lint_args, "--fix", "--unfixable", "F401", target], project_dir, RUFF_TIMEOUT_S
        )
        fmt_code, fmt_out = run_module(
            ["ruff", "format", "--force-exclude", "--quiet", target], project_dir, RUFF_TIMEOUT_S
        )
        lint_code, lint_out = run_module(
            [*lint_args, "--ignore", "F401", target], project_dir, RUFF_TIMEOUT_S
        )
        if lint_code != 0:
            problems.append(f"ruff found problems it cannot fix in {path.name}:\n{tail(lint_out)}")
        elif fmt_code != 0:
            problems.append(f"ruff format failed on {path.name}:\n{tail(fmt_out)}")
    if plan.test:
        pytest_args = ["pytest", "tests/unit", "-m", "unit", "-x", "-q", "--no-header"]
        code, out = run_module(
            [*pytest_args, "-p", "no:cacheprovider"], project_dir, PYTEST_TIMEOUT_S
        )
        if code not in (0, PYTEST_NO_TESTS_COLLECTED):
            problems.append(f"unit tests failed (pytest tests/unit -m unit -x):\n{tail(out)}")
    return problems


def main() -> int:
    if isinstance(sys.stderr, io.TextIOWrapper):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    try:
        event: object = json.loads(sys.stdin.buffer.read() or b"{}")
    except json.JSONDecodeError:
        print("post-edit hook: could not parse the hook event JSON", file=sys.stderr)
        return 1
    path = edited_path(event)
    if path is None:
        return 0
    project_dir = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path(__file__).resolve().parents[2])
    problems = check(path, project_dir)
    if not problems:
        return 0
    print("\n\n".join(problems), file=sys.stderr)
    return FEEDBACK_EXIT


if __name__ == "__main__":
    sys.exit(main())
