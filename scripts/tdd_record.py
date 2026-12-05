"""Run pytest and save its summary under results/tdd/, with local paths stripped.

    python -m scripts.tdd_record NAME "TITLE" -- PYTEST_ARGS...

Writes results/tdd/NAME.txt: the title, the command, then pytest's short summary
(failures by test id, and the final counts). Absolute paths become relative ones, and
the home directory becomes ~, so no record names the machine's user. A policy control
gets two records: NAME-red while its test fails, before the code exists, and NAME-green
once it passes (CLAUDE.md).
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOME = Path.home()
USAGE = 'usage: python -m scripts.tdd_record NAME "TITLE" -- PYTEST_ARGS...'


def scrub(line: str) -> str:
    """The line with this checkout's path as `.`, the home directory as `~`, and any
    other Windows user folder as `~`."""
    for path, label in ((ROOT, "."), (HOME, "~")):
        for form in {str(path), str(path).replace("\\", "/"), str(path).lower()}:
            line = line.replace(form, label)
    return re.sub(r"[A-Za-z]:\\[Uu]sers\\[^\\\s]+", "~", line)


def record(name: str, title: str, args: list[str]) -> str:
    """Run pytest with `args` in this checkout and write the record; returns its summary."""
    command = [sys.executable, "-m", "pytest", *args]
    done = subprocess.run(  # noqa: S603 - our own interpreter running pytest on our tests
        command,
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    lines = (done.stdout + done.stderr).splitlines()
    kept = [scrub(line) for line in lines if line.startswith(("FAILED", "ERROR", "PASSED"))]
    counts = [scrub(line) for line in lines if re.search(r"\b(passed|failed|error)", line)]
    summary = counts[-1].strip("= ") if counts else "(no summary line)"
    body = f"{title}\n\n$ pytest {' '.join(args)}\n\n" + "\n".join(kept)
    body += ("\n" if kept else "") + f"\n{summary}\n"
    out = ROOT / "results" / "tdd" / f"{name}.txt"
    out.write_text(body, encoding="utf-8", newline="\n")
    return summary


def main(argv: list[str]) -> int:
    if len(argv) < 3 or "--" not in argv:  # noqa: PLR2004 - NAME and TITLE come first
        print(USAGE, file=sys.stderr)
        return 2
    name, title = argv[0], argv[1]
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", name):
        print("NAME is lowercase letters, digits and hyphens", file=sys.stderr)
        return 2
    summary = record(name, title, argv[argv.index("--") + 1 :])
    print(f"results/tdd/{name}.txt: {summary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
