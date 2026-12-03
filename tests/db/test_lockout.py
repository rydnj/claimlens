"""The lockout after identifier hits (POLICY.md section 8): three hits within 24 hours
lock a subject out of every tool until an administrator clears the lock.

Hits are inserted as the superuser with triggers off for one transaction, which is
rolled back, so they can be backdated and leave nothing behind.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator, Sequence

import pytest
from psycopg import errors

from mcp_server import db
from mcp_server.config import DatabaseSettings
from mcp_server.policy.audit import IDENTIFIER_MATCH
from mcp_server.policy.roles import USER_DB_ROLES, DbRole
from tests.db.conftest import ConnectAs


@pytest.fixture
def subject() -> str:
    return f"test:lockout:{uuid.uuid4().hex[:8]}"


@pytest.fixture
def scratch(admin: db.Connection) -> Iterator[db.Connection]:
    """The superuser connection inside a transaction that is always rolled back."""
    with admin.transaction(force_rollback=True):
        yield admin


def add_events(
    conn: db.Connection,
    subject: str,
    hours_ago: Sequence[float],
    *,
    reason: str = IDENTIFIER_MATCH,
    after_clear: bool = False,
) -> None:
    conn.execute("SET LOCAL session_replication_role = replica")  # no stamping trigger
    for hours in hours_ago:
        conn.execute(
            "INSERT INTO audit.events (event_id, occurred_at, subject, role, method, tool, "
            "outcome, reason) VALUES (%s, "
            + ("clock_timestamp()" if after_clear else "now() - make_interval(secs => %s)")
            + ", %s, 'analyst', 'tools/call', 'run_readonly_sql', 'blocked', %s)",
            (uuid.uuid4(), subject, reason)
            if after_clear
            else (uuid.uuid4(), hours * 3600, subject, reason),
        )
    conn.execute("SET LOCAL session_replication_role = DEFAULT")


def locked(conn: db.Connection, subject: str) -> bool:
    row = conn.execute("SELECT audit.subject_locked(%s)", (subject,)).fetchone()
    assert row is not None
    return bool(row[0])


def clear(conn: db.Connection, subject: str) -> None:
    conn.execute(
        "INSERT INTO audit.lock_clears (subject, cleared_at, cleared_by, note) "
        "VALUES (%s, '2000-01-01', 'someone else', 'test')",
        (subject,),
    )


@pytest.mark.parametrize(
    ("hours_ago", "expected"),
    [
        ([], False),
        ([1, 2], False),
        ([1, 2, 3], True),
        ([0.1, 23.5, 23.9], True),
        ([0, 13, 26], False),  # no 24 hours hold three of them
        ([48, 47, 46], True),  # a lock stays until it is cleared
    ],
)
def test_three_hits_within_24_hours_lock_the_subject(
    scratch: db.Connection, subject: str, hours_ago: list[float], *, expected: bool
) -> None:
    add_events(scratch, subject, hours_ago)
    assert locked(scratch, subject) is expected


def test_only_identifier_hits_of_that_subject_count(scratch: db.Connection, subject: str) -> None:
    add_events(scratch, subject, [1, 2, 3], reason="locked_out")
    add_events(scratch, subject, [1, 2, 3], reason="table_not_allowed")
    add_events(scratch, f"{subject}:other", [1, 2, 3])
    assert not locked(scratch, subject)


def test_a_clear_unlocks_until_three_more_hits(scratch: db.Connection, subject: str) -> None:
    add_events(scratch, subject, [3, 2, 1])
    assert locked(scratch, subject)
    clear(scratch, subject)
    assert not locked(scratch, subject)
    add_events(scratch, subject, [0, 0], after_clear=True)
    assert not locked(scratch, subject)
    add_events(scratch, subject, [0], after_clear=True)
    assert locked(scratch, subject)


def test_the_database_stamps_a_clear(scratch: db.Connection, subject: str) -> None:
    clear(scratch, subject)
    row = scratch.execute(
        "SELECT cleared_at > now() - interval '1 minute', cleared_by = session_user "
        "FROM audit.lock_clears WHERE subject = %s",
        (subject,),
    ).fetchone()
    assert row == (True, True)


def test_the_audit_writer_can_ask_whether_a_subject_is_locked(
    db_settings: DatabaseSettings, subject: str
) -> None:
    with db.AuditStore(db_settings) as store:
        assert store.subject_locked(subject) is False


@pytest.mark.parametrize("role", [*USER_DB_ROLES, DbRole.POLICY_READER], ids=str)
def test_no_other_role_can_ask(connect_as: ConnectAs, role: DbRole, subject: str) -> None:
    conn = connect_as(role)
    with pytest.raises(errors.InsufficientPrivilege):
        conn.execute("SELECT audit.subject_locked(%s)", (subject,))
