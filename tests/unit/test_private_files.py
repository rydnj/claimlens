"""Files that hold secrets (scripts/private_files.py): the dev issuer's private key and
.env. Other accounts on the machine must be able neither to read them nor to change
them, and a write that fails part way must not leave a half-written file behind
(POLICY.md sections 6 and 10)."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from scripts.private_files import REPLACE_ATTEMPTS, restrict_to_owner, write_private
from tests.unit.owner_only import SYSTEM32, current_user, mode, principals

POSIX = pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
WINDOWS = pytest.mark.skipif(os.name != "nt", reason="Windows ACLs")


def test_a_private_file_is_replaced_whole(tmp_path: Path) -> None:
    path = tmp_path / "secret.txt"
    write_private(path, b"first")
    write_private(path, b"second")
    assert path.read_bytes() == b"second"
    assert [entry.name for entry in tmp_path.iterdir()] == ["secret.txt"]  # no temp file


def test_a_failed_write_leaves_the_old_file_and_no_temp_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "secret.txt"
    write_private(path, b"first")

    def broken_replace(*_: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("scripts.private_files.os.replace", broken_replace)
    with pytest.raises(OSError, match="disk full"):
        write_private(path, b"second")
    assert path.read_bytes() == b"first"
    assert [entry.name for entry in tmp_path.iterdir()] == ["secret.txt"]


@POSIX
def test_a_private_file_and_folder_are_their_owners_alone_on_posix(tmp_path: Path) -> None:
    folder = tmp_path / "private"
    folder.mkdir(mode=0o755)
    restrict_to_owner(folder)
    write_private(folder / "secret.txt", b"x")
    assert mode(folder) == 0o700
    assert mode(folder / "secret.txt") == 0o600


@WINDOWS
def test_a_private_file_and_folder_are_their_owners_alone_on_windows(tmp_path: Path) -> None:
    folder = tmp_path / "private"
    folder.mkdir()
    restrict_to_owner(folder)
    write_private(folder / "secret.txt", b"x")
    (folder / "later.txt").write_bytes(b"y")  # a file made later inherits the folder's ACL
    owner = {current_user()}
    assert principals(folder) == owner
    assert principals(folder / "secret.txt") == owner
    assert principals(folder / "later.txt") == owner


@WINDOWS
def test_a_folder_python_made_private_ends_up_the_owners_alone(tmp_path: Path) -> None:
    # Python's mkdir(mode=0o700) sets SYSTEM, Administrators and OWNER RIGHTS on the
    # folder itself, which removing inheritance does not touch.
    folder = tmp_path / "private"
    folder.mkdir(mode=0o700)
    restrict_to_owner(folder)
    assert principals(folder) == {current_user()}


@WINDOWS
def test_an_entry_added_by_hand_is_refused_rather_than_left_open(tmp_path: Path) -> None:
    folder = tmp_path / "private"
    folder.mkdir()
    everyone_reads = "*S-1-1-0:(OI)(CI)R"
    icacls = [str(SYSTEM32 / "icacls.exe"), str(folder), "/grant", everyone_reads]
    subprocess.run(icacls, capture_output=True, check=True)  # noqa: S603 - a fixed system tool
    with pytest.raises(PermissionError, match="other accounts"):
        restrict_to_owner(folder)


def refusing(times: int) -> tuple[list[int], Callable[[Path, Path], None]]:
    """A rename that Windows refuses `times` times, as while a scanner has the file open."""
    real = os.replace
    tries: list[int] = []

    def replace(source: Path, target: Path) -> None:
        tries.append(1)
        if len(tries) <= times:
            raise PermissionError(13, "Access is denied")
        real(source, target)

    return tries, replace


def test_a_rename_refused_for_a_moment_is_tried_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "secret.txt"
    write_private(path, b"first")
    tries, replace = refusing(2)
    monkeypatch.setattr("scripts.private_files.os.replace", replace)
    monkeypatch.setattr("scripts.private_files.time.sleep", lambda _: None)
    write_private(path, b"second")
    assert len(tries) == 3
    assert path.read_bytes() == b"second"
    assert [entry.name for entry in tmp_path.iterdir()] == ["secret.txt"]


def test_a_rename_refused_every_time_fails_and_keeps_the_old_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "secret.txt"
    write_private(path, b"first")
    tries, replace = refusing(REPLACE_ATTEMPTS)
    monkeypatch.setattr("scripts.private_files.os.replace", replace)
    monkeypatch.setattr("scripts.private_files.time.sleep", lambda _: None)
    with pytest.raises(PermissionError):
        write_private(path, b"second")
    assert len(tries) == REPLACE_ATTEMPTS
    assert path.read_bytes() == b"first"
    assert [entry.name for entry in tmp_path.iterdir()] == ["secret.txt"]
