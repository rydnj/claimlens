"""The audit log, control 7 (POLICY.md section 9).

The server's writer can insert events and do nothing else; the database stamps each
event's time; nobody, the owner included, can change or remove an event; no user role or
other service role can read the log; and a writer that cannot reach the table raises,
so the server can fail closed. Every event can be written: text and numbers the log
cannot hold are replaced, and an event the log still refuses leaves a stub.

audit.events is append-only, so events these tests commit stay in the development
database. Their subjects start with "test:".
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from psycopg import errors
from pydantic import SecretStr

from mcp_server import db
from mcp_server.config import DatabaseSettings
from mcp_server.policy.audit import AuditEvent
from mcp_server.policy.roles import USER_DB_ROLES, DbRole, Role
from tests.db.conftest import ConnectAs


def event(**fields: Any) -> AuditEvent:
    fields.setdefault("subject", f"test:audit:{uuid.uuid4().hex[:8]}")
    return AuditEvent(
        method="tools/call", outcome="ok", tool="run_readonly_sql", role=Role.ANALYST, **fields
    )


@pytest.fixture
def store(db_settings: DatabaseSettings) -> Iterator[db.AuditStore]:
    with db.AuditStore(db_settings) as audit_store:
        yield audit_store


def stored(admin: db.Connection, event_id: uuid.UUID) -> dict[str, Any] | None:
    row = admin.execute(
        "SELECT to_jsonb(e) FROM audit.events e WHERE event_id = %s", (event_id,)
    ).fetchone()
    return None if row is None else dict(row[0])


def test_the_writer_records_every_field(store: db.AuditStore, admin: db.Connection) -> None:
    written = event(
        request_id="7",
        correlation_id="request-1",
        client_address="127.0.0.1",
        arguments={"sql": "SELECT 1", "purpose": "a test"},
        claimed_question="How many claims?",
        submitted_sql="SELECT 1",
        executed_sql="SELECT 1 LIMIT 1001",
        row_count=1,
        patient_keys=[11, 12],
        reason="none",
        hits=["name"],
        duration_ms=5,
    )
    store.append(written)
    row = stored(admin, written.event_id)
    assert row is not None
    assert {key: row[key] for key in row if key != "occurred_at"} == {
        "event_id": str(written.event_id),
        "request_id": "7",
        "correlation_id": "request-1",
        "client_address": "127.0.0.1",
        "subject": written.subject,
        "role": "analyst",
        "method": "tools/call",
        "tool": "run_readonly_sql",
        "arguments": {"sql": "SELECT 1", "purpose": "a test"},
        "claimed_question": "How many claims?",
        "submitted_sql": "SELECT 1",
        "executed_sql": "SELECT 1 LIMIT 1001",
        "row_count": 1,
        "patient_keys": [11, 12],
        "outcome": "ok",
        "reason": "none",
        "hits": ["name"],
        "duration_ms": 5,
    }


def test_oversized_arguments_are_stored_as_a_summary(
    store: db.AuditStore, admin: db.Connection
) -> None:
    written = event(arguments={"sql": "x" * 200_000})
    store.append(written)
    row = stored(admin, written.event_id)
    assert row is not None
    assert row["arguments"] == {"truncated": True, "bytes": 200_011, "keys": ["sql"]}


LONE = chr(0xD800)  # a lone surrogate: JSON can carry it as an escape, UTF-8 cannot
REPLACED = chr(0xFFFD)


def test_text_and_numbers_the_log_cannot_hold_are_replaced(
    store: db.AuditStore, admin: db.Connection
) -> None:
    written = event(
        request_id=f"r{LONE}",
        claimed_question=f"who{LONE}?{chr(0)}",
        submitted_sql=f"SELECT '{LONE}'",
        arguments={
            f"k{LONE}": [f"v{LONE}", {"n": float("nan"), "i": float("inf"), "j": float("-inf")}]
        },
    )
    store.append(written)
    row = stored(admin, written.event_id)
    assert row is not None
    assert row["request_id"] == f"r{REPLACED}"
    assert row["claimed_question"] == f"who{REPLACED}?{REPLACED}"
    assert row["submitted_sql"] == f"SELECT '{REPLACED}'"
    assert row["arguments"] == {
        f"k{REPLACED}": [f"v{REPLACED}", {"n": "NaN", "i": "Infinity", "j": "-Infinity"}]
    }


def test_a_lockout_lookup_takes_the_subject_as_it_is_stored(store: db.AuditStore) -> None:
    assert store.subject_locked(f"test:audit:{LONE}") is False


def test_a_summary_of_oversized_arguments_keeps_its_keys_short(
    store: db.AuditStore, admin: db.Connection
) -> None:
    arguments = {f"{n:03d}{'k' * 300}{LONE}": "x" for n in range(60)} | {"sql": "x" * 70_000}
    written = event(arguments=arguments)
    store.append(written)
    row = stored(admin, written.event_id)
    assert row is not None
    keys = row["arguments"]["keys"]
    assert len(keys) == db.MAX_SUMMARY_KEYS
    assert all(len(key) <= db.MAX_SUMMARY_KEY_LENGTH for key in keys)
    assert row["arguments"]["truncated"] is True


def test_an_event_the_log_refuses_leaves_a_stub_and_still_raises(
    store: db.AuditStore, admin: db.Connection
) -> None:
    # A key beyond bigint stands for any value the database refuses.
    written = event(submitted_sql="SELECT 1", patient_keys=[2**70], request_id="9")
    with pytest.raises(db.AuditUnavailableError):
        store.append(written)
    row = stored(admin, written.event_id)
    assert row is not None
    assert {key: row[key] for key in ("outcome", "reason", "subject", "role", "method")} == {
        "outcome": "error",
        "reason": "audit_write_failed",
        "subject": written.subject,
        "role": "analyst",
        "method": "tools/call",
    }
    assert (row["tool"], row["request_id"]) == ("run_readonly_sql", "9")
    assert (row["submitted_sql"], row["patient_keys"], row["arguments"]) == (None, None, None)


def test_the_database_stamps_the_time_whatever_the_writer_sends(
    connect_as: ConnectAs, admin: db.Connection
) -> None:
    writer = connect_as(DbRole.AUDIT_WRITER)
    event_id = uuid.uuid4()
    writer.execute(
        "INSERT INTO audit.events (event_id, occurred_at, subject, method, outcome) "
        "VALUES (%s, '2000-01-01', 'test:audit:backdated', 'tools/list', 'ok')",
        (event_id,),
    )
    recent = admin.execute(
        "SELECT occurred_at > now() - interval '1 minute' FROM audit.events WHERE event_id = %s",
        (event_id,),
    ).fetchone()
    assert recent == (True,)


@pytest.mark.parametrize(
    "statement",
    [
        "SELECT count(*) FROM audit.events",
        "UPDATE audit.events SET reason = 'changed'",
        "DELETE FROM audit.events",
        "TRUNCATE audit.events",
        "SELECT count(*) FROM audit.lock_clears",
        "INSERT INTO audit.lock_clears (subject, cleared_at, cleared_by) VALUES ('x', now(), 'x')",
    ],
)
def test_the_writer_can_insert_events_and_nothing_else(
    connect_as: ConnectAs, statement: str
) -> None:
    writer = connect_as(DbRole.AUDIT_WRITER)
    with pytest.raises(errors.InsufficientPrivilege):
        writer.execute(statement)


@pytest.mark.parametrize("as_owner", [True, False], ids=["owner", "superuser"])
@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE audit.events SET reason = 'changed' WHERE event_id = %(id)s",
        "DELETE FROM audit.events WHERE event_id = %(id)s",
        "TRUNCATE audit.events",
    ],
)
def test_no_one_can_change_or_remove_an_event(
    store: db.AuditStore, admin: db.Connection, statement: str, *, as_owner: bool
) -> None:
    written = event()
    store.append(written)
    with admin.transaction(force_rollback=True):
        if as_owner:
            admin.execute("SET LOCAL ROLE cl_owner")
        with pytest.raises(errors.InsufficientPrivilege, match="append-only"):
            admin.execute(statement, {"id": written.event_id})
    assert stored(admin, written.event_id) is not None


# Every grant in the two service schemas, to anyone but their owner. The audit schema
# outlives rebuilds and CREATE OR REPLACE keeps a function's grants, so the build revokes
# every login role's grants before granting these; anything else is stale.
SERVICE_SCHEMA_GRANTS = {
    "audit": {("cl_audit_writer", "USAGE"), ("cl_question_writer", "USAGE")},
    "policy": {("cl_policy_reader", "USAGE")},
}
SERVICE_OBJECT_GRANTS = {
    "audit.events": {("cl_audit_writer", "INSERT")},
    "audit.questions": {("cl_question_writer", "INSERT")},
    "audit.lock_clears": set(),
    "audit.subject_locked": {("cl_audit_writer", "EXECUTE")},
    "audit.stamp_event": set(),
    "audit.stamp_clear": set(),
    "audit.refuse_change": set(),
    "policy.fingerprints": {("cl_policy_reader", "SELECT")},
    "policy.fingerprint_key": {("cl_policy_reader", "SELECT")},
}


def test_the_service_schemas_grant_exactly_what_the_policy_names(admin: db.Connection) -> None:
    rows = admin.execute(
        # An unset access list means the defaults, which for a function include
        # EXECUTE for PUBLIC (shown as grantee 0).
        "WITH objects AS ("
        "  SELECT n.nspname || '.' || c.relname AS name,"
        "         coalesce(c.relacl, acldefault('r', c.relowner)) AS acl, c.relowner AS owner"
        "  FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        "  WHERE n.nspname IN ('audit', 'policy') AND c.relkind IN ('r', 'v', 'm', 'S', 'p')"
        "  UNION ALL"
        "  SELECT n.nspname || '.' || p.proname,"
        "         coalesce(p.proacl, acldefault('f', p.proowner)), p.proowner"
        "  FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace"
        "  WHERE n.nspname IN ('audit', 'policy')"
        "  UNION ALL"
        "  SELECT '[schema] ' || nspname, coalesce(nspacl, acldefault('n', nspowner)), nspowner"
        "  FROM pg_namespace WHERE nspname IN ('audit', 'policy')"
        ") "
        "SELECT o.name, CASE WHEN a.grantee = 0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END,"
        "       a.privilege_type "
        "FROM objects o LEFT JOIN LATERAL aclexplode(o.acl) a ON a.grantee <> o.owner"
    ).fetchall()
    found: dict[str, set[tuple[str, str]]] = {}
    for name, grantee, privilege in rows:
        grants = found.setdefault(name, set())
        if grantee is not None:
            grants.add((grantee, privilege))
    expected = SERVICE_OBJECT_GRANTS | {
        f"[schema] {schema}": grants for schema, grants in SERVICE_SCHEMA_GRANTS.items()
    }
    assert found == expected


@pytest.mark.parametrize("role", [*USER_DB_ROLES, DbRole.POLICY_READER], ids=str)
def test_no_user_role_or_other_service_role_can_read_the_log(
    connect_as: ConnectAs, role: DbRole
) -> None:
    conn = connect_as(role)
    with pytest.raises(errors.InsufficientPrivilege):
        conn.execute("SELECT count(*) FROM audit.events")


def test_a_writer_that_cannot_reach_the_log_raises(db_settings: DatabaseSettings) -> None:
    wrong = db_settings.model_copy(update={"cl_audit_writer_password": SecretStr("x" * 32)})
    with (
        db.AuditStore(wrong, timeout_s=1.0) as unreachable,
        pytest.raises(db.AuditUnavailableError),
    ):
        unreachable.append(event())
