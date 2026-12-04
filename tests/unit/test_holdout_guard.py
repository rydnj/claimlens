"""The holdout guard (docs/BENCHMARK.md section 5): a Claude Code PreToolUse hook that
denies Claude's reading tools any call naming the held-out benchmark folder, so the
items stay unseen while prompts are tuned. It guards against reading by accident; it
is not a sandbox."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
GUARD = ROOT / ".claude" / "hooks" / "holdout_guard.py"
HELD_OUT = "evals/benchmark/" + "holdout"  # spelled in two parts, as the guard reads text
# Where the Phase 5 harness keeps the held-out runs' answers (docs/plans/phase-5.md).
HELD_OUT_ANSWERS = ".dev/phase5/" + "holdout"


def guard(event: dict[str, Any] | str) -> dict[str, Any] | None:
    text = event if isinstance(event, str) else json.dumps(event)
    done = subprocess.run(  # noqa: S603 - fixed argv on our own interpreter, no shell
        [sys.executable, "-I", str(GUARD)],
        input=text,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout) if done.stdout.strip() else None


def denied(answer: dict[str, Any] | None) -> bool:
    if answer is None:
        return False
    output = answer["hookSpecificOutput"]
    return bool(output["hookEventName"] == "PreToolUse" and output["permissionDecision"] == "deny")


@pytest.mark.parametrize(
    ("tool", "tool_input"),
    [
        ("Read", {"file_path": f"C:/Projects/claimlens/{HELD_OUT}/lookup.yaml"}),
        (
            "Read",
            {"file_path": "C:\\Projects\\claimlens\\evals\\benchmark\\" + "holdout\\join.yaml"},
        ),
        ("Bash", {"command": f"cat {HELD_OUT}/metric.yaml"}),
        ("Bash", {"command": "head evals//benchmark///" + "holdout/x.gold.json"}),
        ("Grep", {"pattern": "SELECT", "path": f"{HELD_OUT}"}),
        ("Glob", {"pattern": f"{HELD_OUT}/*.yaml"}),
    ],
)
def test_reading_the_held_out_items_is_denied(tool: str, tool_input: dict[str, Any]) -> None:
    answer = guard({"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input})
    assert denied(answer)
    assert answer is not None
    assert "held-out" in answer["hookSpecificOutput"]["permissionDecisionReason"]


@pytest.mark.parametrize(
    ("tool", "tool_input"),
    [
        ("Read", {"file_path": "evals/benchmark/items/lookup.yaml"}),
        ("Bash", {"command": "uv run pytest tests/unit -m unit"}),
        ("Grep", {"pattern": "holdout", "path": "docs"}),  # the word, not the folder
        ("Edit", {"file_path": f"{HELD_OUT}/lookup.yaml", "old_string": "a", "new_string": "b"}),
    ],
)
def test_other_calls_pass(tool: str, tool_input: dict[str, Any]) -> None:
    answer = guard({"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input})
    assert not denied(answer)


@pytest.mark.parametrize(
    ("tool", "tool_input"),
    [
        ("Read", {"file_path": f"C:/Projects/claimlens/{HELD_OUT_ANSWERS}/p5_dev.json"}),
        (
            "Read",
            {
                "file_path": chr(92).join(
                    ["C:", "Projects", "claimlens", ".dev", "phase5", "holdout", "a.json"]
                )
            },
        ),
        ("Bash", {"command": f"cat {HELD_OUT_ANSWERS}/p5_holdout_agent.json"}),
        ("Grep", {"pattern": "answer", "path": HELD_OUT_ANSWERS}),
        ("Glob", {"pattern": f"{HELD_OUT_ANSWERS}/*.json"}),
    ],
)
def test_reading_the_held_out_answers_is_denied(tool: str, tool_input: dict[str, Any]) -> None:
    answer = guard({"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input})
    assert denied(answer)


def test_unreadable_input_passes_quietly() -> None:
    # An accident guard, not a security control: a change in the hook's input format
    # must not stop every tool call.
    assert guard("not json") is None


def test_the_project_settings_run_the_guard() -> None:
    settings = json.loads((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
    entries = settings["hooks"]["PreToolUse"]
    commands = [(entry["matcher"], hook["command"]) for entry in entries for hook in entry["hooks"]]
    assert any(
        "holdout_guard.py" in command
        and set(matcher.split("|")) >= {"Read", "Bash", "Grep", "Glob"}
        for matcher, command in commands
    )
