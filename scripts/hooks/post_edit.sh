#!/bin/sh
# Claude Code PostToolUse hook entry point (wired up in .claude/settings.json).
# Runs post_edit.py on the project's virtualenv interpreter, so neither uv nor a
# global Python has to be on the PATH that Claude Code was started with.
project="${CLAUDE_PROJECT_DIR:-$(cd "$(dirname "$0")/../.." && pwd)}"
for python in "$project/.venv/bin/python" "$project/.venv/Scripts/python.exe"; do
  if [ -x "$python" ]; then
    exec "$python" "$project/scripts/hooks/post_edit.py"
  fi
done
echo "post-edit hook: no virtualenv at $project/.venv; run 'uv sync' first" >&2
exit 1
