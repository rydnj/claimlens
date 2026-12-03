"""The output filter's fingerprints as the build stores them (POLICY.md section 8).

Assertions compare booleans and counts, never identifier values, so a failure prints no
identifier into the test output.
"""

from __future__ import annotations

from collections import Counter

import pytest
from psycopg import sql

from mcp_server import db
from mcp_server.config import DatabaseSettings, FingerprintSettings
from mcp_server.policy.output_filter import SSN_KIND, OutputFilter, key_check
from mcp_server.policy.role_columns import load_role_columns
from mcp_server.policy.roles import DbRole, Role
from tests.db.conftest import ConnectAs, qualified

KINDS = {
    "patient_id",
    "ssn",
    "drivers",
    "passport",
    "name",
    "maiden_name",
    "owner_name",
    "address",
    "member_id",
}


@pytest.fixture(scope="module")
def stored(db_settings: DatabaseSettings) -> db.StoredFingerprints:
    return db.load_fingerprints(db_settings)


@pytest.fixture(scope="module")
def output_filter(stored: db.StoredFingerprints) -> OutputFilter:
    return OutputFilter(FingerprintSettings().fingerprint_key(), stored.digests)


def test_every_kind_of_identifier_is_fingerprinted(stored: db.StoredFingerprints) -> None:
    assert set().union(*stored.digests.values()) == KINDS


def test_the_fingerprints_were_made_with_the_servers_key(stored: db.StoredFingerprints) -> None:
    assert stored.key_check == key_check(FingerprintSettings().fingerprint_key())


def test_the_tables_hold_digests_and_no_identifier_text(admin: db.Connection) -> None:
    columns = admin.execute(
        "SELECT table_name, column_name, data_type FROM information_schema.columns "
        "WHERE table_schema = 'policy' ORDER BY table_name, ordinal_position"
    ).fetchall()
    assert columns == [
        ("fingerprint_key", "only_row", "boolean"),
        ("fingerprint_key", "key_check", "bytea"),
        ("fingerprint_key", "built_at", "timestamp with time zone"),
        ("fingerprints", "digest", "bytea"),
        ("fingerprints", "kind", "text"),
    ]


def test_a_patients_identifiers_are_caught_inside_text(
    admin: db.Connection, output_filter: OutputFilter
) -> None:
    row = admin.execute(
        "SELECT id::text, ssn, replace(ssn, '-', ''), drivers, passport, first || ' ' || last, "
        "address FROM raw.patients WHERE drivers IS NOT NULL AND passport IS NOT NULL "
        "AND cardinality(regexp_split_to_array(address, '\\s+')) <= 6 "
        "AND first || ' ' || last NOT IN (SELECT name FROM raw.providers) ORDER BY id LIMIT 1"
    ).fetchone()
    assert row is not None
    caught = [bool(output_filter.scan([f"see {value} here"])) for value in row]
    assert caught == [True] * len(row)


def test_the_seeded_ssn_in_a_provider_name_is_caught_as_the_role_sees_it(
    connect_as: ConnectAs, output_filter: OutputFilter
) -> None:
    supervisor = connect_as(DbRole.SUPERVISOR)
    names = [
        name
        for (name,) in supervisor.execute(
            "SELECT name FROM providers WHERE name LIKE 'Dr. Cal Reyes (ref %'"
        )
    ]
    assert len(names) == 1
    assert {hit.kind for hit in output_filter.scan(names)} == {SSN_KIND, "ssn"}


def test_no_text_a_role_sees_by_design_is_blocked(
    admin: db.Connection, output_filter: OutputFilter
) -> None:
    """Every distinct value of every text column of every role view passes the filter,
    except the one seeded provider name that carries an SSN."""
    blocked: Counter[tuple[str, str, str]] = Counter()
    for role, manifest in load_role_columns().items():
        for relation, spec in manifest.relations.items():
            for column, column_spec in spec.columns.items():
                if column_spec.type != "text":
                    continue
                query = sql.SQL("SELECT DISTINCT {} FROM {}").format(
                    sql.Identifier(column), qualified(role.view_schema, relation)
                )
                for (value,) in admin.execute(query):
                    if output_filter.scan([value]):
                        blocked[(role.value, relation, column)] += 1
    assert blocked == {
        (Role.SUPERVISOR.value, "providers", "name"): 1,
        (Role.ANALYST.value, "providers", "name"): 1,
    }
