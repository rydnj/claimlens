"""Rehearse the RDS load here (docs/plans/phase-7.md, section 5), and record the loader's
report in results/deploy/rds_rehearsal.json.

The same loader image ECS runs (db/rds/) restores the dump (scripts/rds_dump.py) into a
throwaway PostgreSQL 17.12 whose master user is no superuser, as on RDS. The stand-ins:

- the master has LOGIN, CREATEROLE and CREATEDB and owns the database, as RDS's does
  (without rds_superuser's few extras, so this master can do less, not more);
- the server has the parameter group's temp_file_limit, and db.t4g.micro's two CPUs
  and 1 GiB;
- a folder on a tmpfs replaces Secrets Manager, and the dump, mounted read-only,
  replaces the bucket;
- both containers share a Docker network with no way out.

TLS is the one thing not rehearsed: DB_SSLMODE=disable here, which the loader refuses
when it loads into AWS. The containers and the network are removed at the end, whatever
happens. The two passwords are made here and reach Docker by name in the environment,
never in an argument, and are never printed; the login roles' passwords stay inside the
loader's container.

    uv run python -m scripts.rds_dump        # first
    uv run python -m scripts.rds_rehearsal
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from scripts.rds_dump import DUMP, sha256_of

ROOT = Path(__file__).resolve().parents[1]
RECORD = ROOT / "results" / "deploy" / "rds_rehearsal.json"
LOADER_CONTEXT = ROOT / "db" / "rds"
LOADER_IMAGE = "claimlens-loader:rehearsal"
SERVER_IMAGE = (
    "postgres:17.12@sha256:97fb53376be3e4fb1a8a61421daa69dcc3bf2fa39bda3259f5245f9a455af1a9"
)
MASTER = "rds_master"
DATABASE = "claimlens"
# The parameter group's temp_file_limit (infra/rds.tf), and RDS's defaults for 1 GiB.
SERVER_SETTINGS = {"temp_file_limit": "1048576", "shared_buffers": "256MB", "max_wal_size": "2GB"}
SERVER_SIZE = {"cpus": "2", "memory": "1g"}
# The postgres image's own user, which the loader runs as.
LOADER_UID = 999
READY_TIMEOUT_S = 120
BUILD_TIMEOUT_S = 1800
LOAD_TIMEOUT_S = 3 * 3600
STEP_TIMEOUT_S = 600
ADMIN_PSQL = (
    "psql",
    "-X",
    "-q",
    "-v",
    "ON_ERROR_STOP=1",
    "-U",
    "postgres",
    "-d",
    "postgres",
    "-f",
    "-",
)

MASTER_SQL = f"""\\getenv master_password MASTER_PASSWORD
CREATE ROLE {MASTER} WITH LOGIN CREATEROLE CREATEDB PASSWORD :'master_password';
\\unset master_password
CREATE DATABASE {DATABASE} OWNER {MASTER};
"""


class RehearsalError(RuntimeError):
    """A step outside the loader failed."""


def _docker(
    docker: str,
    *args: str,
    env: dict[str, str] | None = None,
    stdin: str | None = None,
    timeout: float = STEP_TIMEOUT_S,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    done = subprocess.run(  # noqa: S603 - fixed argv, values from this file
        [docker, *args],
        cwd=ROOT,
        env=env,
        input=stdin,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if check and done.returncode != 0:
        raise RehearsalError(f"docker {args[0]}: {done.stderr.strip()[-500:]}")
    return done


def _wait_ready(docker: str, server: str) -> None:
    """Until the server takes TCP connections: during its first start the image's
    temporary server listens on its socket alone."""
    deadline = time.monotonic() + READY_TIMEOUT_S
    while time.monotonic() < deadline:
        ready = _docker(
            docker, "exec", server, "pg_isready", "-q", "-h", "127.0.0.1", "-U", "postgres",
            check=False,
        )  # fmt: skip
        if ready.returncode == 0:
            return
        time.sleep(1)
    raise RehearsalError(f"the throwaway server was not ready in {READY_TIMEOUT_S} s")


def _loader_args(network: str) -> list[str]:
    """`docker run` for the loader, locked down as its ECS task is."""
    return [
        "run",
        "--rm",
        "--network",
        network,
        "--read-only",
        "--tmpfs",
        "/tmp",  # noqa: S108 - the container's own /tmp, a tmpfs
        "--tmpfs",
        f"/secrets:uid={LOADER_UID},gid={LOADER_UID},mode=0700",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--mount",
        f"type=bind,src={DUMP.parent},dst=/dump,readonly",
        "-e",
        "DB_HOST=db",
        "-e",
        f"DB_NAME={DATABASE}",
        "-e",
        "DB_SSLMODE=disable",
        "-e",
        f"MASTER_USER={MASTER}",
        "-e",
        "MASTER_PASSWORD",
        "-e",
        f"DUMP_URI=file:///dump/{DUMP.name}",
        "-e",
        "ROLE_SECRET_DIR=/secrets",
        LOADER_IMAGE,
    ]


def rehearse() -> dict[str, Any]:
    docker = shutil.which("docker")
    if docker is None:
        raise RehearsalError("docker is not on PATH")
    if not DUMP.is_file():
        raise RehearsalError("no dump yet: uv run python -m scripts.rds_dump")
    run = datetime.now(UTC).strftime("%Y%m%dt%H%M%Sz")
    network, server = f"claimlens-rehearsal-{run}", f"claimlens-rehearsal-db-{run}"
    env = {
        **os.environ,
        "POSTGRES_PASSWORD": secrets.token_hex(24),
        "MASTER_PASSWORD": secrets.token_hex(24),
    }
    started = time.monotonic()
    _docker(docker, "build", "-q", "-t", LOADER_IMAGE, str(LOADER_CONTEXT), timeout=BUILD_TIMEOUT_S)
    image = _docker(docker, "image", "inspect", "--format", "{{.Id}}", LOADER_IMAGE).stdout.strip()
    try:
        _docker(docker, "network", "create", "--internal", network)
        settings = [
            arg for name, value in SERVER_SETTINGS.items() for arg in ("-c", f"{name}={value}")
        ]
        _docker(
            docker, "run", "-d", "--name", server, "--network", network, "--network-alias", "db",
            "--cpus", SERVER_SIZE["cpus"], "--memory", SERVER_SIZE["memory"], "--shm-size", "256m",
            "-e", "POSTGRES_PASSWORD", SERVER_IMAGE, *settings,
            env=env,
        )  # fmt: skip
        _wait_ready(docker, server)
        _docker(
            docker, "exec", "-i", "-e", "MASTER_PASSWORD", server,
            *ADMIN_PSQL,
            env=env, stdin=MASTER_SQL,
        )  # fmt: skip
        loading = time.monotonic()
        done = _docker(docker, *_loader_args(network), env=env, timeout=LOAD_TIMEOUT_S, check=False)
        load_seconds = round(time.monotonic() - loading, 1)
    finally:
        # -v: the server's data folder is an anonymous volume, about 2.7 GB once restored.
        _docker(docker, "rm", "-f", "-v", server, check=False)
        _docker(docker, "network", "rm", network, check=False)
    sys.stderr.write(done.stderr)
    lines = done.stdout.strip().splitlines()
    if not lines:
        raise RehearsalError(f"the loader stopped (exit code {done.returncode}) without a report")
    return {
        "made_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "loader_image": image,
        "server_image": SERVER_IMAGE,
        "server_size": SERVER_SIZE,
        "server_settings": SERVER_SETTINGS,
        "master": {"name": MASTER, "attributes": ["LOGIN", "CREATEROLE", "CREATEDB"]},
        "stand_ins": {
            "role_secrets": "one file per role on a tmpfs in the loader's container",
            "dump": "file:// on a read-only mount",
            "tls": "off (DB_SSLMODE=disable)",
        },
        "dump_sha256": sha256_of(DUMP),
        "loader_exit_code": done.returncode,
        "seconds": {"total": round(time.monotonic() - started, 1), "load": load_seconds},
        "report": json.loads(lines[-1]),
    }


def main() -> int:
    try:
        record = rehearse()
    except RehearsalError as error:
        print(f"rehearsal: {error}", file=sys.stderr)
        return 2
    RECORD.parent.mkdir(parents=True, exist_ok=True)
    RECORD.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8", newline="\n")
    report = record["report"]
    print(
        f"rehearsal {'ok' if report['ok'] else 'failed'} in {record['seconds']['load']} s; "
        f"problems: {report['problems']}; written to {RECORD.relative_to(ROOT).as_posix()}"
    )
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
