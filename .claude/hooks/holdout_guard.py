"""Claude Code PreToolUse hook: Claude's reading tools may not open the held-out benchmark
items (docs/BENCHMARK.md section 5), or the answers the Phase 5 harness keeps for them in
`.dev/phase5/` (docs/plans/phase-5.md section 3).

SPEC.md asks for 30 benchmark items held out and never looked at while prompts are
tuned, and Claude Code tunes the prompts in Phases 5 and 6. This denies any Read, Grep,
Glob or Bash call whose input names the held-out folder, so they are not read by
accident; evals/benchmark/.rgignore also keeps the folder out of searches that do not
name it. It is an accident guard, not a sandbox: a command can reach the files without
naming the folder, and git can show them. So it fails open: input it cannot read passes,
rather than stopping every tool call.
"""

from __future__ import annotations

import json
import re
import sys

GUARDED_TOOLS = frozenset({"Read", "Grep", "Glob", "Bash", "NotebookRead"})
HELD_OUT = re.compile(r"(?:benchmark|phase5)/+holdout", re.IGNORECASE)
BACKSLASH = chr(92)
REASON = (
    "The held-out benchmark items, and the agent's answers to them, are not read while "
    "prompts are tuned "
    "(docs/BENCHMARK.md section 5). Ask the owner if this read is really needed."
)


def denied(event: dict[str, object]) -> bool:
    if event.get("tool_name") not in GUARDED_TOOLS:
        return False
    text = json.dumps(event.get("tool_input", {}), ensure_ascii=False)
    # JSON writes a backslash as two; a Windows path then reads like a POSIX one.
    text = text.replace(BACKSLASH * 2, "/")
    return HELD_OUT.search(text) is not None


def main() -> int:
    try:
        event = json.loads(sys.stdin.read())
    except (OSError, ValueError):
        return 0
    if isinstance(event, dict) and denied(event):
        decision = {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": REASON,
        }
        print(json.dumps({"hookSpecificOutput": decision}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
