"""Fixtures for tests that need the loaded database.

Every connection goes through mcp_server/db.py (CLAUDE.md). The superuser connection
reads ground truth from raw and mart; the login roles prove what each role can and
cannot do, with no validator in front of them.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator

import pytest
from psycopg import sql

from mcp_server import db
from mcp_server.config import AdminSettings, DatabaseSettings, QuestionLogSettings
from mcp_server.policy.roles import DbRole

ConnectAs = Callable[..., db.Connection]


@pytest.fixture(scope="session")
def db_settings() -> DatabaseSettings:
    return DatabaseSettings()


def role_settings(
    role: DbRole, settings: DatabaseSettings
) -> DatabaseSettings | QuestionLogSettings:
    """The settings holding `role`'s password: the question writer's are its own, as
    the agent API reads them (review 3); every other role's are the MCP server's."""
    return QuestionLogSettings() if role is DbRole.QUESTION_WRITER else settings


@pytest.fixture(scope="session")
def admin() -> Iterator[db.Connection]:
    with db.connect_admin(AdminSettings()) as conn:
        yield conn


@pytest.fixture
def connect_as(db_settings: DatabaseSettings) -> Iterator[ConnectAs]:
    """Open connections as login roles inside the test body, so a missing role or grant
    fails the test rather than erroring in setup. All of them close at teardown."""
    opened: list[db.Connection] = []

    def _connect(role: DbRole, *, autocommit: bool = True) -> db.Connection:
        conn = db.connect(role, role_settings(role, db_settings), autocommit=autocommit)
        opened.append(conn)
        return conn

    yield _connect
    for conn in opened:
        conn.close()


def schema_columns(conn: db.Connection, schema: str) -> dict[str, dict[str, str]]:
    """Relation to column to information_schema type, for every relation in a schema."""
    rows = conn.execute(
        "SELECT table_name, column_name, data_type FROM information_schema.columns "
        "WHERE table_schema = %s ORDER BY table_name, ordinal_position",
        (schema,),
    ).fetchall()
    columns: dict[str, dict[str, str]] = {}
    for table, column, data_type in rows:
        columns.setdefault(table, {})[column] = data_type
    return columns


def qualified(schema: str, relation: str) -> sql.Composed:
    return sql.SQL("{}.{}").format(sql.Identifier(schema), sql.Identifier(relation))
