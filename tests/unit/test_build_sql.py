"""Dates written into the build SQL agree with the Synthea lock and properties."""

from __future__ import annotations

import re
from datetime import timedelta
from pathlib import Path

import pytest

from datagen.load import (
    FILE_SECRETS,
    FIRST_PARTIAL_STEP,
    SQL_DIR,
    BuildSecrets,
    load,
    psql_command,
    secret_env,
    sql_files,
)
from datagen.lock import load_lock, read_properties
from datagen.synthea import DatagenError

LOCK = load_lock()


def _psql_var(sql: str, name: str) -> str:
    match = re.search(rf"^\\set {name} '([^']*)'$", sql, re.MULTILINE)
    assert match, f"\\set {name} not found"
    return match.group(1)


WINDOWED_FILES = ["30_mart.sql", "42_v_sales.sql"]


@pytest.mark.parametrize("name", WINDOWED_FILES)
def test_reference_date_is_the_lock_reference_date(name: str) -> None:
    sql = (SQL_DIR / name).read_text(encoding="utf-8")
    assert _psql_var(sql, "reference_date") == LOCK.generation.reference_date.isoformat()


@pytest.mark.parametrize("name", WINDOWED_FILES)
def test_window_is_the_exported_years_of_history(name: str) -> None:
    sql = (SQL_DIR / name).read_text(encoding="utf-8")
    years = int(read_properties()["exporter.years_of_history"])
    ref = LOCK.generation.reference_date
    assert _psql_var(sql, "window_start") == ref.replace(year=ref.year - years).isoformat()


def test_attack_seed_uses_the_last_day_of_data() -> None:
    sql = (SQL_DIR / "20_attack_seed.sql").read_text(encoding="utf-8")
    last_day = (LOCK.generation.reference_date - timedelta(days=1)).isoformat()
    assert f"'{last_day}'" in sql


def test_build_files_run_in_numbered_order_without_gaps_in_naming() -> None:
    names = [path.name for path in sql_files()]
    assert names == sorted(names)
    assert names[:5] == [
        "00_schemas.sql",
        "10_raw_tables.sql",
        "11_raw_load.sql",
        "12_raw_keys.sql",
        "13_raw_reference.sql",
    ]


@pytest.mark.parametrize("step", [1, 11, 13, 19])
def test_partial_rebuilds_cannot_start_inside_the_raw_steps(step: int) -> None:
    # Only a full load drops raw, so starting at a raw step would COPY into full tables.
    with pytest.raises(DatagenError, match="step 20 or later"):
        load("pilot-a", first_step=step)


# Files that own no schema of their own: roles and grants (idempotent), and the audit and
# policy files, whose schemas outlive every rebuild (00_schemas.sql).
NO_SCHEMA_OF_THEIR_OWN = ("50_roles_grants.sql", "60_audit.sql", "70_fingerprints.sql")


def test_every_file_from_step_20_recreates_the_schema_it_owns() -> None:
    for path in sql_files(FIRST_PARTIAL_STEP):
        if path.name in NO_SCHEMA_OF_THEIR_OWN:
            continue
        assert re.search(r"^DROP SCHEMA IF EXISTS \w+ CASCADE;$", path.read_text("utf-8"), re.M), (
            path.name
        )


# -- secrets: each file gets only the ones it reads, and no log shows them -------------

GETENV = re.compile(r"^\\getenv \w+ (\w+)$", re.M)
QUIET_LOGGING = (
    "SET log_statement = 'none';",
    "SET log_min_duration_statement = -1;",
    "SET log_min_error_statement = panic;",
)


@pytest.mark.parametrize("path", sql_files(), ids=lambda path: path.name)
def test_each_file_is_handed_exactly_the_secrets_it_reads(path: Path) -> None:
    read = set(GETENV.findall(path.read_text("utf-8")))
    assert set(FILE_SECRETS.get(path.name, ())) == read
    argv = psql_command("docker", "full", path)
    handed = {argv[i + 1] for i, arg in enumerate(argv) if arg == "-e"}
    assert handed == read


@pytest.mark.parametrize(
    "path", [path for path in sql_files() if path.name in FILE_SECRETS], ids=lambda p: p.name
)
def test_a_file_that_reads_a_secret_turns_statement_logging_off_first(path: Path) -> None:
    # A statement that carries a secret would otherwise reach the server log under
    # log_statement = all or log_min_duration_statement = 0, not only when it fails.
    text = path.read_text("utf-8")
    before = text[: text.index("\\getenv")]
    for setting in QUIET_LOGGING:
        assert setting in before, f"{path.name} reads a secret before {setting}"


def test_secret_values_go_to_the_environment_of_one_call_never_its_arguments() -> None:
    secrets = BuildSecrets(_env_file=None, cl_surrogate_key="k" * 48)
    assert secret_env(SQL_DIR / "30_mart.sql", secrets) == {"CL_SURROGATE_KEY": "k" * 48}
    assert secret_env(SQL_DIR / "40_v_supervisor.sql", secrets) == {}
    assert "k" * 48 not in psql_command("docker", "full", SQL_DIR / "30_mart.sql")


def test_a_missing_secret_stops_the_build_before_psql_runs() -> None:
    secrets = BuildSecrets(_env_file=None)
    with pytest.raises(DatagenError, match="CL_SALES_PASSWORD is not set"):
        secret_env(SQL_DIR / "50_roles_grants.sql", secrets)


def test_no_build_file_drops_the_audit_log() -> None:
    for path in sql_files():
        text = path.read_text("utf-8")
        assert not re.search(r"DROP\s+(SCHEMA|TABLE)[^;]*\baudit\b", text, re.I), path.name
        assert not re.search(r"^\s*TRUNCATE\b[^;]*\baudit\.", text, re.I | re.M), path.name
