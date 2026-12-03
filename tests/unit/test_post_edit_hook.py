"""The post-edit hook decides what to check from the hook event alone, runs the checks
in a fixed order, and hands back only failures, within the time Claude Code gives it."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from scripts.hooks import post_edit
from scripts.hooks.post_edit import (
    FEEDBACK_EXIT,
    PYTEST_TIMEOUT_S,
    RUFF_TIMEOUT_S,
    Plan,
    check,
    edited_path,
    main,
    plan_for,
    tail,
)

NOTHING = Plan(lint=False, test=False)
SETTINGS = Path(__file__).resolve().parents[2] / ".claude" / "settings.json"


def step_of(args: list[str]) -> str:
    """Name a command the way these tests talk about it."""
    if args[0] == "pytest":
        return "pytest"
    if args[1] == "format":
        return "ruff format"
    return "ruff fix" if "--fix" in args else "ruff check"


class FakeRuns:
    """Stands in for run_module: records each step and its time limit, and answers
    with the exit code set for that step (0 unless told otherwise)."""

    def __init__(self, codes: dict[str, int] | None = None) -> None:
        self.codes = codes or {}
        self.steps: list[str] = []
        self.timeouts: list[int] = []

    def __call__(self, args: list[str], cwd: Path, timeout: int) -> tuple[int, str]:
        step = step_of(args)
        self.steps.append(step)
        self.timeouts.append(timeout)
        return self.codes.get(step, 0), f"output of {step}"


def test_edited_path_prefers_tool_input() -> None:
    event = {"tool_input": {"file_path": "/repo/a.py"}, "tool_response": {"filePath": "/repo/b.py"}}
    assert edited_path(event) == Path("/repo/a.py")


def test_edited_path_falls_back_to_tool_response() -> None:
    assert edited_path({"tool_response": {"filePath": "/repo/b.py"}}) == Path("/repo/b.py")


@pytest.mark.parametrize(
    "event", [None, [], {}, {"tool_input": "x"}, {"tool_input": {"file_path": ""}}]
)
def test_edited_path_ignores_malformed_events(event: object) -> None:
    assert edited_path(event) is None


@pytest.mark.parametrize(
    ("relative", "expected"),
    [
        ("mcp_server/db.py", Plan(lint=True, test=True)),
        ("semantic/metrics.yaml", Plan(lint=False, test=True)),
        ("docs/POLICY.md", NOTHING),
        (".venv/Lib/site-packages/x.py", NOTHING),
        ("data/synthea/runs/x.py", NOTHING),
    ],
)
def test_plan_for_files_inside_the_project(tmp_path: Path, relative: str, expected: Plan) -> None:
    assert plan_for(tmp_path / relative, tmp_path) == expected


def test_plan_for_skips_files_outside_the_project(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    assert plan_for(tmp_path / "elsewhere.py", project) == NOTHING


def test_tail_keeps_short_output_and_trims_long_output() -> None:
    assert tail("a\nb\n") == "a\nb"
    trimmed = tail("\n".join(str(i) for i in range(100)), limit=3)
    assert trimmed.splitlines() == ["... 97 earlier lines omitted", "97", "98", "99"]


# -- check(): the order of the steps and what is reported ----------------------------


def test_a_python_edit_is_fixed_then_formatted_then_linted_then_tested(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs = FakeRuns()
    monkeypatch.setattr(post_edit, "run_module", runs)
    assert check(tmp_path / "mcp_server" / "x.py", tmp_path) == []
    assert runs.steps == ["ruff fix", "ruff format", "ruff check", "pytest"]
    assert runs.timeouts == [RUFF_TIMEOUT_S] * 3 + [PYTEST_TIMEOUT_S]


def test_a_yaml_edit_only_runs_the_tests(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runs = FakeRuns()
    monkeypatch.setattr(post_edit, "run_module", runs)
    check(tmp_path / "semantic" / "metrics.yaml", tmp_path)
    assert runs.steps == ["pytest"]


def test_a_file_outside_the_project_runs_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs = FakeRuns()
    monkeypatch.setattr(post_edit, "run_module", runs)
    project = tmp_path / "project"
    project.mkdir()
    assert check(tmp_path / "elsewhere.py", project) == []
    assert runs.steps == []


@pytest.mark.parametrize(
    ("codes", "reported"),
    [
        ({"ruff check": 1}, "ruff found problems it cannot fix in x.py"),
        ({"ruff format": 2}, "ruff format failed on x.py"),
        ({"pytest": 1}, "unit tests failed"),
    ],
    ids=["lint", "format", "tests"],
)
def test_each_failure_is_reported_with_its_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, codes: dict[str, int], reported: str
) -> None:
    monkeypatch.setattr(post_edit, "run_module", FakeRuns(codes))
    (problem,) = check(tmp_path / "x.py", tmp_path)
    assert problem.startswith(reported)
    assert "output of" in problem


def test_no_tests_collected_is_not_a_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(post_edit, "run_module", FakeRuns({"pytest": 5}))
    assert check(tmp_path / "x.py", tmp_path) == []


def test_the_checks_end_before_claude_code_stops_the_hook() -> None:
    (entry,) = json.loads(SETTINGS.read_text(encoding="utf-8"))["hooks"]["PostToolUse"]
    (hook,) = entry["hooks"]
    assert hook["timeout"] > 3 * RUFF_TIMEOUT_S + PYTEST_TIMEOUT_S


# -- main(): the hook's contract with Claude Code -------------------------------------


def run_main(monkeypatch: pytest.MonkeyPatch, stdin: bytes) -> int:
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(stdin)))
    return main()


def test_an_event_naming_no_file_is_silent_success(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(post_edit, "check", lambda *_: ["never reached"])
    assert run_main(monkeypatch, b'{"tool_input": {}}') == 0


def test_an_unreadable_event_is_an_error_of_the_hook(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run_main(monkeypatch, b"not json") == 1
    assert "could not parse" in capsys.readouterr().err


def test_problems_go_back_to_claude_on_stderr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path))
    seen: list[tuple[Path, Path]] = []

    def fake_check(path: Path, project_dir: Path) -> list[str]:
        seen.append((path, project_dir))
        return ["first problem", "second problem"]

    monkeypatch.setattr(post_edit, "check", fake_check)
    event = json.dumps({"tool_input": {"file_path": str(tmp_path / "x.py")}}).encode()
    assert run_main(monkeypatch, event) == FEEDBACK_EXIT
    assert seen == [(tmp_path / "x.py", tmp_path)]
    assert capsys.readouterr().err.strip() == "first problem\n\nsecond problem"


def test_a_clean_edit_is_silent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path))
    monkeypatch.setattr(post_edit, "check", lambda *_: [])
    event = json.dumps({"tool_input": {"file_path": str(tmp_path / "x.py")}}).encode()
    assert run_main(monkeypatch, event) == 0
    assert capsys.readouterr() == ("", "")
