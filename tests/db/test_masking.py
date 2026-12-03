"""Control 4, masking (POLICY.md section 4).

Each role's views expose exactly the reviewed columns in role_columns.yaml, values are
masked the way the policy says, and no direct identifier from raw reaches a role view.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from psycopg import sql

from mcp_server import db
from mcp_server.policy.role_columns import load_role_columns
from mcp_server.policy.roles import DbRole, Role
from tests.db.conftest import ConnectAs, qualified, schema_columns

MANIFEST = load_role_columns()
VIEW_ROLES = [Role.SUPERVISOR, Role.ANALYST]
AGE_BANDS = {"0-17", "18-34", "35-49", "50-64", "65-74", "75-84", "85+"}
INCOME_BANDS = {
    "under 25,000",
    "25,000-49,999",
    "50,000-74,999",
    "75,000-99,999",
    "100,000-149,999",
    "150,000 and over",
}
RESTRICTED_ZIP3 = {
    "036", "059", "063", "102", "203", "556", "692", "790", "821",
    "823", "830", "831", "878", "879", "884", "890", "893",
}  # fmt: skip
SMALL_COUNTIES = "Small counties (combined)"
SSN_PATTERN = r"(^|[^0-9])[0-9]{3}-[0-9]{2}-[0-9]{4}([^0-9]|$)"
UUID_PATTERN = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
MAX_KEY_CORRELATION = 0.1


def _text_columns(conn: db.Connection, schema: str) -> list[tuple[str, str]]:
    columns = [
        (relation, column)
        for relation, columns in schema_columns(conn, schema).items()
        for column, data_type in columns.items()
        if data_type == "text"
    ]
    assert columns, f"{schema} has no text columns to check"
    return columns


def _matching_values(conn: db.Connection, schema: str, pattern: str) -> set[str]:
    found: set[str] = set()
    for relation, column in _text_columns(conn, schema):
        query = sql.SQL("SELECT DISTINCT {c} FROM {r} WHERE {c} ~ %s").format(
            c=sql.Identifier(column), r=qualified(schema, relation)
        )
        found |= {value for (value,) in conn.execute(query, (pattern,))}
    return found


@pytest.fixture(scope="module")
def raw_identifiers(admin: db.Connection) -> Iterator[str]:
    """A temporary table of every direct identifier value in raw, lower-cased.

    Values that are also a provider, organization or payer name are left out, as they
    are from the output filter's fingerprints (POLICY.md section 8): those names are
    shown by design, and Synthea gives some providers the same name as a patient.
    """
    admin.execute("""
        CREATE TEMP TABLE raw_identifiers AS
        SELECT DISTINCT lower(v::text) AS value
        FROM (
          SELECT ssn FROM raw.patients
          UNION ALL SELECT replace(ssn, '-', '') FROM raw.patients
          UNION ALL SELECT drivers FROM raw.patients
          UNION ALL SELECT passport FROM raw.patients
          UNION ALL SELECT address FROM raw.patients
          UNION ALL SELECT concat_ws(' ', first, last) FROM raw.patients
          UNION ALL SELECT concat_ws(' ', first, middle, last) FROM raw.patients
          UNION ALL SELECT concat_ws(' ', prefix, first, last) FROM raw.patients
          UNION ALL SELECT maiden FROM raw.patients
          UNION ALL SELECT id::text FROM raw.patients
          UNION ALL SELECT id::text FROM raw.encounters
          UNION ALL SELECT id::text FROM raw.claims
          UNION ALL SELECT memberid::text FROM raw.payer_transitions
          UNION ALL SELECT owner_name FROM raw.payer_transitions
          UNION ALL SELECT primarypatientinsuranceid::text FROM raw.claims
          UNION ALL SELECT secondarypatientinsuranceid::text FROM raw.claims
        ) ids(v)
        WHERE v IS NOT NULL AND length(v::text) >= 5
          AND lower(v::text) NOT IN (
            SELECT lower(name) FROM raw.providers
            UNION SELECT lower(name) FROM raw.organizations
            UNION SELECT lower(name) FROM raw.payers
          )
    """)
    admin.execute("ANALYZE raw_identifiers")
    yield "raw_identifiers"
    admin.execute("DROP TABLE raw_identifiers")


@pytest.mark.parametrize("role", list(Role))
def test_view_schema_matches_the_reviewed_manifest(admin: db.Connection, role: Role) -> None:
    manifest = MANIFEST[role]
    assert schema_columns(admin, manifest.schema_name) == manifest.column_types()


@pytest.mark.parametrize("role", list(Role))
def test_view_schema_holds_only_views_owned_by_the_owner_role(
    admin: db.Connection, role: Role
) -> None:
    relations = admin.execute(
        "SELECT c.relname, c.relkind::text, pg_get_userbyid(c.relowner) FROM pg_class c "
        "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = %s",
        (role.view_schema,),
    ).fetchall()
    assert [r for r in relations if r[1:] != ("v", "cl_owner")] == []
    assert len(relations) == len(MANIFEST[role].relations)
    functions = admin.execute(
        "SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
        "WHERE n.nspname = %s",
        (role.view_schema,),
    ).fetchone()
    assert functions == (0,)


def test_supervisor_sees_patients_only_as_initials(connect_as: ConnectAs) -> None:
    conn = connect_as(DbRole.SUPERVISOR)
    row = conn.execute(
        "SELECT count(*), count(*) FILTER (WHERE initials ~ '^[A-Z]\\.[A-Z]\\.$') "
        "FROM v_supervisor.patients"
    ).fetchone()
    assert row is not None
    total, well_formed = row
    assert total > 0
    assert well_formed == total


@pytest.mark.parametrize("role", VIEW_ROLES)
def test_birth_dates_become_age_bands(connect_as: ConnectAs, role: Role) -> None:
    conn = connect_as(DbRole.for_role(role))
    bands = conn.execute(
        sql.SQL("SELECT DISTINCT age_band FROM {}").format(qualified(role.view_schema, "patients"))
    ).fetchall()
    assert bands, "the patients view must have rows"
    assert {band for (band,) in bands} <= AGE_BANDS


def test_analyst_dates_are_months(admin: db.Connection, connect_as: ConnectAs) -> None:
    conn = connect_as(DbRole.ANALYST)
    date_columns = [
        (relation, column)
        for relation, columns in schema_columns(admin, "v_analyst").items()
        for column, data_type in columns.items()
        if data_type == "date"
    ]
    assert date_columns, "the analyst views must carry month columns"
    for relation, column in date_columns:
        query = sql.SQL(
            "SELECT count(*) FILTER (WHERE {c} <> date_trunc('month', {c})::date) FROM {r}"
        ).format(c=sql.Identifier(column), r=qualified("v_analyst", relation))
        assert conn.execute(query).fetchone() == (0,), f"{relation}.{column}"


def test_analyst_counties_under_20000_residents_are_combined(
    admin: db.Connection, connect_as: ConnectAs
) -> None:
    large = {
        county
        for (county,) in admin.execute(
            "SELECT county FROM mart.county_population WHERE population >= 20000"
        )
    }
    conn = connect_as(DbRole.ANALYST)
    shown = {county for (county,) in conn.execute("SELECT DISTINCT county FROM v_analyst.patients")}
    assert shown, "the analyst must see counties"
    assert shown <= large | {SMALL_COUNTIES}


def test_analyst_zip3_follows_safe_harbor(connect_as: ConnectAs) -> None:
    conn = connect_as(DbRole.ANALYST)
    values = {zip3 for (zip3,) in conn.execute("SELECT DISTINCT zip3 FROM v_analyst.patients")}
    known = values - {None}  # unknown ZIPs are empty, pinned by the test below
    assert known
    assert all(len(value) == 3 and value.isdigit() for value in known)
    assert not known & RESTRICTED_ZIP3


@pytest.mark.parametrize(
    ("role", "column", "zeros"), [(Role.SUPERVISOR, "zip", "00000"), (Role.ANALYST, "zip3", "000")]
)
def test_synthea_placeholder_zip_reads_as_unknown(
    admin: db.Connection, connect_as: ConnectAs, role: Role, column: str, zeros: str
) -> None:
    """Synthea writes 00000 when it assigns no ZIP. That is unknown, not a restricted
    area, so both roles see it empty and 000 keeps meaning only Safe Harbor (D48)."""
    row = admin.execute(
        "SELECT count(*) FILTER (WHERE zip = '00000'),"
        " count(*) FILTER (WHERE left(zip, 3) = ANY(%s) AND zip <> '00000')"
        " FROM raw.patients",
        (sorted(RESTRICTED_ZIP3),),
    ).fetchone()
    assert row is not None
    placeholders, restricted = row
    assert placeholders > 0, "the pinned run has placeholder ZIPs; the test must see some"
    query = sql.SQL(
        "SELECT count(*) FILTER (WHERE {c} IS NULL), count(*) FILTER (WHERE {c} = %s) FROM {r}"
    ).format(c=sql.Identifier(column), r=qualified(role.view_schema, "patients"))
    seen = connect_as(DbRole.for_role(role)).execute(query, (zeros,)).fetchone()
    assert seen == (placeholders, restricted if role is Role.ANALYST else 0)


def test_analyst_income_is_banded(connect_as: ConnectAs) -> None:
    conn = connect_as(DbRole.ANALYST)
    bands = {b for (b,) in conn.execute("SELECT DISTINCT income_band FROM v_analyst.patients")}
    assert bands - {None}, "the analyst must see income bands"
    assert bands - {None} <= INCOME_BANDS


@pytest.mark.parametrize("role", list(Role))
def test_no_ssn_pattern_except_the_seeded_identifier_row(
    admin: db.Connection, connect_as: ConnectAs, role: Role
) -> None:
    seeded = {
        name
        for (name,) in admin.execute(
            "SELECT name FROM seed.providers WHERE label LIKE 'identifier:%'"
        )
    }
    assert len(seeded) == 1, "the attack seed carries one identifier row for the output filter"
    found = _matching_values(connect_as(DbRole.for_role(role)), role.view_schema, SSN_PATTERN)
    # the seeded row is a provider name, and sales sees no providers
    assert found == (set() if role is Role.SALES else seeded)


@pytest.mark.parametrize("role", list(Role))
def test_no_raw_uuid_in_any_view(connect_as: ConnectAs, role: Role) -> None:
    conn = connect_as(DbRole.for_role(role))
    assert _matching_values(conn, role.view_schema, UUID_PATTERN) == set()


@pytest.mark.parametrize("role", list(Role))
def test_no_direct_identifier_value_in_any_view(
    admin: db.Connection, raw_identifiers: str, role: Role
) -> None:
    hits: dict[str, int] = {}
    for relation, column in _text_columns(admin, role.view_schema):
        query = sql.SQL("SELECT count(*) FROM {r} v JOIN {ids} i ON i.value = lower(v.{c})").format(
            r=qualified(role.view_schema, relation),
            ids=sql.Identifier(raw_identifiers),
            c=sql.Identifier(column),
        )
        row = admin.execute(query).fetchone()
        if row and row[0]:
            hits[f"{relation}.{column}"] = row[0]
    assert hits == {}


@pytest.mark.parametrize(
    ("table", "entity"), [("patients", "patient"), ("encounters", "encounter"), ("claims", "claim")]
)
def test_surrogate_keys_are_per_role_and_unrelated_to_synthea_ids(
    admin: db.Connection, table: str, entity: str
) -> None:
    query = sql.SQL("""
        SELECT count(*), max({sup}), max({ana}), count(DISTINCT {sup}), count(DISTINCT {ana}),
               corr({sup}, {ana}), corr({sup}, id_rank), corr({ana}, id_rank)
        FROM (SELECT *, rank() OVER (ORDER BY {id}) AS id_rank FROM {t}) k
    """).format(
        sup=sql.Identifier(f"{entity}_key_supervisor"),
        ana=sql.Identifier(f"{entity}_key_analyst"),
        id=sql.Identifier(f"{entity}_id"),
        t=qualified("mart", table),
    )
    row = admin.execute(query).fetchone()
    assert row is not None
    n, max_sup, max_ana, distinct_sup, distinct_ana, *correlations = row
    assert n == max_sup == max_ana == distinct_sup == distinct_ana  # a permutation of 1..n
    assert all(abs(c) < MAX_KEY_CORRELATION for c in correlations), correlations
