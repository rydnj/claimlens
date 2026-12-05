"""Files that hold secrets, for their owner alone (POLICY.md sections 6 and 10).

The dev issuer's private key mints a token for any role, its key set is what the server
trusts, and `.env` holds every database password and both HMAC keys. Other accounts on
the machine must be able neither to read these nor to change them.

- **POSIX:** mode 0600 for a file and 0700 for a folder.
- **Windows:** an access list with inheritance removed and one entry, full control for
  the current user's SID, set with the system's icacls. A folder's entry is inherited
  by every file made in it later. Removing inheritance keeps the entries set on the
  path itself, so the same call also removes the three that Python's
  `mkdir(mode=0o700)` and `tempfile.mkdtemp` write there (SYSTEM, Administrators and
  OWNER RIGHTS). The result is then checked: if any entry but the owner's is left, such
  as one someone added by hand, the call fails rather than leave a secret open.

A file is written whole: to a new temporary file in the same folder, restricted before
any byte goes in and flushed to disk, then renamed over the old file. A write that fails
part way leaves the old file and no temporary one. Windows refuses the rename while
another program, such as a virus scanner, has the old file open for a moment, so a
refused rename is tried again a few times (`replace_file`).
"""

from __future__ import annotations

import csv
import functools
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

SYSTEM32 = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32"
OWNER_DIR_MODE = 0o700
OWNER_FILE_MODE = 0o600
# SYSTEM, Administrators and OWNER RIGHTS: what Python writes for mode 0o700 on Windows.
PYTHON_PRIVATE_SIDS = ("*S-1-5-18", "*S-1-5-32-544", "*S-1-3-4")
_SID = re.compile(r"^S-1-\d+(-\d+)+$")
REPLACE_ATTEMPTS = 5
REPLACE_PAUSE_S = 0.2  # after the first refusal; one more each time: 2 s in all


def replace_file(source: Path, target: Path) -> None:
    """Rename `source` over `target`, trying again while the rename is refused for a
    moment, as Windows refuses it while another program has `target` open."""
    for attempt in range(1, REPLACE_ATTEMPTS + 1):
        try:
            source.replace(target)
        except PermissionError:
            if attempt == REPLACE_ATTEMPTS:
                raise
            time.sleep(REPLACE_PAUSE_S * attempt)
        else:
            return


def _system_tool(name: str, *args: str) -> str:
    """Run a Windows system tool by its full path and return its output."""
    try:
        done = subprocess.run(  # noqa: S603 - a fixed system tool, no shell
            [str(SYSTEM32 / name), *args],
            capture_output=True,
            text=True,
            errors="replace",
            check=True,
        )
    except subprocess.CalledProcessError as error:
        detail = (error.stderr or error.stdout or "").strip()
        raise PermissionError(f"{name} failed: {detail}") from error
    return done.stdout


@functools.cache
def _current_sid() -> str:
    """The current user's SID, which no other account shares."""
    row = next(csv.reader([_system_tool("whoami.exe", "/user", "/fo", "csv", "/nh").strip()]))
    sid = row[-1] if row else ""
    if not _SID.match(sid):
        raise PermissionError("whoami did not report the current user's SID")
    return sid


def _entry_count(path: Path) -> int:
    """How many entries the access list of `path` has: icacls prints one per line, then
    a blank line before its (localized) summary."""
    lines = _system_tool("icacls.exe", str(path)).splitlines()
    return next((number for number, line in enumerate(lines) if not line.strip()), len(lines))


def restrict_to_owner(path: Path) -> None:
    """Let only the current user read or change `path`, a file or a folder."""
    folder = path.is_dir()
    if os.name != "nt":
        path.chmod(OWNER_DIR_MODE if folder else OWNER_FILE_MODE)
        return
    inherit = "(OI)(CI)" if folder else ""
    grant = f"*{_current_sid()}:{inherit}F"
    remove = ("/remove:g", *PYTHON_PRIVATE_SIDS)
    _system_tool("icacls.exe", str(path), "/inheritance:r", "/grant:r", grant, *remove, "/q")
    if _entry_count(path) != 1:
        raise PermissionError(
            f"{path} still lets other accounts in through entries set on it directly; "
            "remove them (icacls lists them) and run this again"
        )


def write_private(path: Path, data: bytes) -> None:
    """Replace `path` with `data`, for its owner alone; see the module docstring."""
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    temp = Path(name)
    try:
        with os.fdopen(handle, "wb") as file:
            restrict_to_owner(temp)
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        replace_file(temp, path)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise
