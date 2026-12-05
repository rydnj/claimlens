"""The RDS rehearsal's own housekeeping (scripts/rds_rehearsal.py).

The rehearsal restores the dump into a throwaway PostgreSQL 17. These tests drive it with a
fake `docker`, so nothing runs.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from scripts import rds_rehearsal


def test_the_throwaway_server_goes_with_its_data_volume(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # PostgreSQL's image declares its data folder a volume, so each run's server got an
    # anonymous volume, about 2.7 GB once the dump is restored. Removing the container
    # without -v left that volume behind on every run, failed runs included.
    calls: list[tuple[str, ...]] = []

    def fake_docker(docker: str, *args: str, **options: Any) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        return subprocess.CompletedProcess([docker, *args], 0, "", "")

    def never_ready(docker: str, server: str) -> None:
        raise rds_rehearsal.RehearsalError("the server never came up")

    dump = tmp_path / "claimlens.dump"
    dump.write_bytes(b"not a real dump")
    monkeypatch.setattr(rds_rehearsal, "DUMP", dump)
    monkeypatch.setattr(shutil, "which", lambda name: "docker")
    monkeypatch.setattr(rds_rehearsal, "_docker", fake_docker)
    monkeypatch.setattr(rds_rehearsal, "_wait_ready", never_ready)
    with pytest.raises(rds_rehearsal.RehearsalError, match="never came up"):
        rds_rehearsal.rehearse()
    started = [args for args in calls if args[:2] == ("run", "-d")]
    removed = [args for args in calls if args[:1] == ("rm",)]
    assert len(started) == 1
    server = started[0][started[0].index("--name") + 1]
    assert removed == [("rm", "-f", "-v", server)]
