"""Who may open a file, as the operating system says, for the tests of files that hold
secrets: POSIX permission bits, or the principals of a Windows ACL as icacls lists them."""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

SYSTEM32 = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32"


def mode(path: Path) -> int:
    """The POSIX permission bits of `path`."""
    return stat.S_IMODE(path.stat().st_mode)


def principals(path: Path) -> set[str]:
    """The accounts and groups the ACL of `path` grants anything, lower-cased."""
    listing = subprocess.run(  # noqa: S603 - a fixed system tool and our own path
        [str(SYSTEM32 / "icacls.exe"), str(path)], capture_output=True, text=True, check=True
    ).stdout
    found: set[str] = set()
    for number, line in enumerate(listing.splitlines()):
        if not line.strip():
            break  # the summary line follows a blank line
        entry = line[len(str(path)) :] if number == 0 else line
        found.add(entry.strip().split(":(", 1)[0].lower())
    return found


def current_user() -> str:
    """The signed-in account, as icacls names it (domain or machine, then user)."""
    return (
        subprocess.run(  # noqa: S603 - a fixed system tool
            [str(SYSTEM32 / "whoami.exe")], capture_output=True, text=True, check=True
        )
        .stdout.strip()
        .lower()
    )
