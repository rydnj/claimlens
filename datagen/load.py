"""Build the database by running db/sql/*.sql in order with psql inside the container.

This is a build step run as the database admin, not an agent path: Python never
opens a database connection here (see DECISIONS.md, D9). psql reads the admin user and
database name from the Postgres container's environment. The secrets a file reads with
`\\getenv` (the role passwords and the surrogate key) are not in that environment: the
loader reads them from `.env` and hands each file's psql only the ones it reads, through
the environment of that one `docker compose exec`, never its arguments.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from collections.abc import Mapping, Sequence
from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from datagen.lock import ROOT, load_csv_headers, load_lock
from datagen.reference import extract_demographics
from datagen.synthea import RUN_NAME, RUNS_DIR, DatagenError

# The secrets each build file reads with \getenv; a unit test checks this against the
# files themselves.
FILE_SECRETS: dict[str, tuple[str, ...]] = {
    "30_mart.sql": ("CL_SURROGATE_KEY",),
    "50_roles_grants.sql": (
        "CL_SALES_PASSWORD",
        "CL_SUPERVISOR_PASSWORD",
        "CL_ANALYST_PASSWORD",
        "CL_AUDIT_WRITER_PASSWORD",
        "CL_POLICY_READER_PASSWORD",
        "CL_QUESTION_WRITER_PASSWORD",
    ),
}


class BuildSecrets(BaseSettings):
    """The secrets the build files read, from the environment or `.env`."""

    model_config = SettingsConfigDict(
        env_file=ROOT / ".env", env_file_encoding="utf-8", extra="ignore", frozen=True
    )

    cl_surrogate_key: SecretStr | None = None
    cl_sales_password: SecretStr | None = None
    cl_supervisor_password: SecretStr | None = None
    cl_analyst_password: SecretStr | None = None
    cl_audit_writer_password: SecretStr | None = None
    cl_policy_reader_password: SecretStr | None = None
    cl_question_writer_password: SecretStr | None = None


SQL_DIR = ROOT / "db" / "sql"
SQL_FILE = re.compile(r"^(\d{2})_[a-z0-9_]+\.sql$")
# Files from step 20 on drop and recreate the schema they own; raw is dropped only at 00.
FIRST_PARTIAL_STEP = 20
PSQL = (
    "PGOPTIONS='-c client_min_messages=warning' "
    'psql -X -q -v ON_ERROR_STOP=1 -v run="$1" -U "$POSTGRES_USER" -d "$POSTGRES_DB" -f "$2"'
)


def sql_files(first_step: int = 0) -> list[Path]:
    """The numbered build files from `first_step` on, in order."""
    files = sorted(path for path in SQL_DIR.glob("*.sql") if SQL_FILE.match(path.name))
    return [path for path in files if int(path.name[:2]) >= first_step]


def check_csv_headers(csv_dir: Path, expected: Mapping[str, Sequence[str]]) -> None:
    """Fail unless every expected CSV exists and its header is exactly the pinned one.

    COPY maps columns by position, so a reordered or renamed column would load
    silently into the wrong place without this check.
    """
    for table, columns in expected.items():
        path = csv_dir / f"{table}.csv"
        if not path.is_file():
            raise DatagenError(f"{path} is missing")
        with path.open(encoding="utf-8", newline="") as handle:
            header = handle.readline().rstrip("\r\n").split(",")
        if header != list(columns):
            first = next(
                (
                    i
                    for i, pair in enumerate(zip(header, columns, strict=False))
                    if pair[0] != pair[1]
                ),
                min(len(header), len(columns)),
            )
            raise DatagenError(
                f"{table}.csv header differs from datagen/csv_headers.json at column {first + 1}"
            )


def secret_env(sql_file: Path, secrets: BuildSecrets) -> dict[str, str]:
    """The secrets `sql_file` reads, by name, for the environment of its one psql call."""
    values: dict[str, str] = {}
    for name in FILE_SECRETS.get(sql_file.name, ()):
        secret: SecretStr | None = getattr(secrets, name.lower())
        if secret is None or not secret.get_secret_value():
            raise DatagenError(f"{name} is not set; run: uv run python -m scripts.init_env")
        values[name] = secret.get_secret_value()
    return values


def psql_command(docker: str, run_name: str, sql_file: Path) -> list[str]:
    """`docker compose exec` argv that runs one SQL file as the admin, inside the container.

    Each secret the file reads is named with `-e NAME` and no value, so docker takes the
    value from the environment of this call (secret_env) and no argument carries it.
    """
    handed = [arg for name in FILE_SECRETS.get(sql_file.name, ()) for arg in ("-e", name)]
    return [
        docker,
        "compose",
        "exec",
        "-T",
        *handed,
        "postgres",
        "sh",
        "-c",
        PSQL,
        "sh",
        run_name,
        f"/sql/{sql_file.name}",
    ]


def load(run_name: str, first_step: int = 0) -> list[tuple[str, float]]:
    """Run every build file from `first_step` on; return (file, seconds) per file."""
    if 0 < first_step < FIRST_PARTIAL_STEP:
        raise DatagenError(
            f"a partial rebuild starts at step {FIRST_PARTIAL_STEP} or later; "
            "raw is rebuilt only by a full load"
        )
    if not RUN_NAME.match(run_name):
        raise DatagenError("run names are lower-case letters, digits and hyphens")
    if not (RUNS_DIR / run_name / "run.json").is_file():
        raise DatagenError(f"run {run_name!r} has no run.json; generate it first")
    check_csv_headers(RUNS_DIR / run_name / "csv", load_csv_headers())
    # 13_raw_reference.sql loads this next to the CSVs (mounted at /import/runs).
    extract_demographics(load_lock(), RUNS_DIR / run_name / "reference" / "demographics.csv")
    docker = shutil.which("docker")
    if docker is None:
        raise DatagenError("docker is not on PATH")
    secrets = BuildSecrets()
    timings: list[tuple[str, float]] = []
    for sql_file in sql_files(first_step):
        clock = time.monotonic()
        done = subprocess.run(  # noqa: S603 - fixed argv, run name validated above
            psql_command(docker, run_name, sql_file),
            cwd=ROOT,
            env={**os.environ, **secret_env(sql_file, secrets)},
            check=False,
        )
        if done.returncode != 0:
            raise DatagenError(f"{sql_file.name} failed with exit code {done.returncode}")
        timings.append((sql_file.name, round(time.monotonic() - clock, 1)))
    return timings
