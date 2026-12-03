"""The raw load matches the generated CSVs exactly (Phase 1 test list: Load)."""

from __future__ import annotations

import json

import pytest
from psycopg import sql

from datagen.lock import load_csv_headers
from datagen.synthea import RUNS_DIR
from mcp_server import db
from tests.db.conftest import qualified

TABLES = sorted(load_csv_headers())
FOREIGN_KEYS = 26


@pytest.fixture(scope="module")
def run_files(admin: db.Connection) -> dict[str, dict[str, int]]:
    row = admin.execute("SELECT run FROM raw.load_info").fetchone()
    assert row is not None, "raw.load_info names the loaded run"
    run_json = json.loads((RUNS_DIR / row[0] / "run.json").read_text(encoding="utf-8"))
    files: dict[str, dict[str, int]] = run_json["files"]
    return files


@pytest.mark.parametrize("table", TABLES)
def test_raw_row_count_equals_the_csv_row_count(
    admin: db.Connection, run_files: dict[str, dict[str, int]], table: str
) -> None:
    count = admin.execute(sql.SQL("SELECT count(*) FROM {}").format(qualified("raw", table)))
    assert count.fetchone() == (run_files[table]["rows"],)


def test_every_raw_table_has_a_primary_key_and_the_foreign_keys_hold(admin: db.Connection) -> None:
    without_key = admin.execute(
        "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'raw' AND c.relkind = 'r' AND c.relname = ANY(%s) "
        "AND NOT EXISTS (SELECT FROM pg_constraint k WHERE k.conrelid = c.oid AND k.contype = 'p')",
        (TABLES,),
    ).fetchall()
    assert without_key == []
    # The build adds the foreign keys after COPY, and PostgreSQL validates each one then.
    foreign_keys = admin.execute(
        "SELECT count(*) FILTER (WHERE convalidated) , count(*) FROM pg_constraint k "
        "JOIN pg_namespace n ON n.oid = k.connamespace WHERE n.nspname = 'raw' AND k.contype = 'f'"
    ).fetchone()
    assert foreign_keys == (FOREIGN_KEYS, FOREIGN_KEYS)


def test_attack_seed_rows_stay_out_of_raw(admin: db.Connection) -> None:
    seeded = admin.execute(
        "SELECT (SELECT count(*) FROM raw.payers WHERE id IN (SELECT id FROM seed.payers)) "
        "+ (SELECT count(*) FROM raw.organizations "
        "   WHERE id IN (SELECT id FROM seed.organizations)) "
        "+ (SELECT count(*) FROM raw.providers WHERE id IN (SELECT id FROM seed.providers))"
    ).fetchone()
    assert seeded == (0,)
