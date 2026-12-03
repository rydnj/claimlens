"""The agent API's question log, control 7 (SPEC.md rule 7; POLICY.md section 9).

The agent API records every question it receives, before anything runs, in its own
append-only table, audit.questions, through its own login, cl_question_writer. That login
can insert questions and do nothing else; the database stamps each question's time; no
one, the owner included, can change or remove a question; no other login can read or
write the table; and a writer that cannot reach the table raises, so the API can fail
closed. The request id is the correlation id the question's MCP events carry.

audit.questions is append-only, so questions these tests commit stay in the development
database. Their subjects start with "test:".
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from psycopg import errors
from pydantic import SecretStr

from mcp_server import db
from mcp_server.config import DatabaseSettings
from mcp_server.policy.audit import QuestionRecord
from mcp_server.policy.roles import USER_DB_ROLES, DbRole, Role
from tests.db.conftest import ConnectAs


def record(**fields: Any) -> QuestionRecord:
    fields.setdefault("request_id", uuid.uuid4().hex)
    fields.setdefault("subject", f"test:questions:{uuid.uuid4().hex[:8]}")
    fields.setdefault("role", Role.ANALYST)
    fields.setdefault("question", "How many claims were there in 2025?")
    return QuestionRecord(**fields)


@pytest.fixture
def log(db_settings: DatabaseSettings) -> Iterator[db.QuestionLog]:
    with db.QuestionLog(db_settings) as question_log:
        yield question_log


def stored(admin: db.Connection, request_id: str) -> dict[str, Any] | None:
    row = admin.execute(
        "SELECT to_jsonb(q) FROM audit.questions q WHERE request_id = %s", (request_id,)
    ).fetchone()
    return None if row is None else dict(row[0])


def test_the_writer_records_every_field(log: db.QuestionLog, admin: db.Connection) -> None:
    written = record(
        client_address="127.0.0.1",
        clarification_asked="Which year do you mean?",
        clarification_reply="2025",
    )
    log.append(written)
    row = stored(admin, written.request_id)
    assert row is not None
    assert {key: row[key] for key in row if key != "occurred_at"} == {
        "request_id": written.request_id,
        "client_address": "127.0.0.1",
        "subject": written.subject,
        "role": "analyst",
        "question": "How many claims were there in 2025?",
        "clarification_asked": "Which year do you mean?",
        "clarification_reply": "2025",
    }


def test_the_database_stamps_the_time(log: db.QuestionLog, admin: db.Connection) -> None:
    (before,) = admin.execute("SELECT clock_timestamp()").fetchone() or (None,)
    written = record()
    log.append(written)
    (after,) = admin.execute("SELECT clock_timestamp()").fetchone() or (None,)
    row = stored(admin, written.request_id)
    assert row is not None
    occurred = dt.datetime.fromisoformat(row["occurred_at"])
    assert before is not None
    assert after is not None
    assert before <= occurred <= after


def test_text_the_log_cannot_hold_is_replaced(log: db.QuestionLog, admin: db.Connection) -> None:
    written = record(question="claims\x00 by payer \ud800?", clarification_reply="\x00")
    log.append(written)
    row = stored(admin, written.request_id)
    assert row is not None
    assert row["question"] == "claims� by payer �?"
    assert row["clarification_reply"] == "�"


def test_a_request_is_recorded_once(log: db.QuestionLog, admin: db.Connection) -> None:
    written = record()
    log.append(written)
    with pytest.raises(db.AuditUnavailableError):
        log.append(record(request_id=written.request_id, question="Something else?"))
    row = stored(admin, written.request_id)
    assert row is not None
    assert row["question"] == written.question


@pytest.mark.parametrize(
    "statement",
    [
        "SELECT count(*) FROM audit.questions",
        "UPDATE audit.questions SET question = 'changed'",
        "DELETE FROM audit.questions",
        "TRUNCATE audit.questions",
        "SELECT count(*) FROM audit.events",
        "INSERT INTO audit.events (event_id, occurred_at, method, outcome) "
        "VALUES (gen_random_uuid(), now(), 'tools/call', 'ok')",
        "SELECT count(*) FROM audit.lock_clears",
        "SELECT audit.subject_locked('x')",
    ],
)
def test_the_writer_can_insert_questions_and_nothing_else(
    connect_as: ConnectAs, statement: str
) -> None:
    writer = connect_as(DbRole.QUESTION_WRITER)
    with pytest.raises(errors.InsufficientPrivilege):
        writer.execute(statement)


@pytest.mark.parametrize("as_owner", [True, False], ids=["owner", "superuser"])
@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE audit.questions SET question = 'changed' WHERE request_id = %(id)s",
        "DELETE FROM audit.questions WHERE request_id = %(id)s",
        "TRUNCATE audit.questions",
    ],
)
def test_no_one_can_change_or_remove_a_question(
    log: db.QuestionLog, admin: db.Connection, statement: str, *, as_owner: bool
) -> None:
    written = record()
    log.append(written)
    with admin.transaction(force_rollback=True):
        if as_owner:
            admin.execute("SET LOCAL ROLE cl_owner")
        with pytest.raises(errors.InsufficientPrivilege, match="append-only"):
            admin.execute(statement, {"id": written.request_id})
    assert stored(admin, written.request_id) is not None


@pytest.mark.parametrize(
    "role", [*USER_DB_ROLES, DbRole.AUDIT_WRITER, DbRole.POLICY_READER], ids=str
)
@pytest.mark.parametrize(
    "statement",
    [
        "SELECT count(*) FROM audit.questions",
        "INSERT INTO audit.questions (request_id, occurred_at, subject, role, question) "
        "VALUES ('x', now(), 'test:x', 'sales', 'x')",
    ],
    ids=["read", "write"],
)
def test_no_other_login_can_read_or_write_the_questions(
    connect_as: ConnectAs, role: DbRole, statement: str
) -> None:
    conn = connect_as(role)
    with pytest.raises(errors.InsufficientPrivilege):
        conn.execute(statement)


def test_a_writer_that_cannot_reach_the_log_raises(db_settings: DatabaseSettings) -> None:
    wrong = db_settings.model_copy(update={"cl_question_writer_password": SecretStr("x" * 32)})
    with (
        db.QuestionLog(wrong, timeout_s=1.0) as unreachable,
        pytest.raises(db.AuditUnavailableError),
    ):
        unreachable.append(record())
