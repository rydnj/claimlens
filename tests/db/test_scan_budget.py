"""The output filter's word budget against real results (POLICY.md section 8).

A result with more words than MAX_SCAN_WORDS is refused as too large. The budget must
leave room for what roles really ask for, so the widest page of every table a role can
read (SELECT *, at the 1,000-row cap) must use at most half of it, rendered as the
gateway renders it: numbers and dates are checked as text too.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from mcp_server import db
from mcp_server.config import DatabaseSettings
from mcp_server.policy.gateway import _cell, _texts
from mcp_server.policy.limits import SubjectLimiter
from mcp_server.policy.output_filter import MAX_SCAN_WORDS, OutputFilter
from mcp_server.policy.roles import Role
from mcp_server.policy.sql_validator import default_validator
from mcp_server.policy.suppression import present

VALIDATOR = default_validator()
TABLES = [(role, name) for role in Role for name in VALIDATOR.manifests[role].relations]


@pytest.fixture(scope="module")
def executor(db_settings: DatabaseSettings) -> Iterator[db.Executor]:
    with db.Executor(db_settings, limiter=SubjectLimiter(per_minute=100_000)) as executor:
        yield executor


@pytest.mark.parametrize(("role", "table"), TABLES, ids=[f"{r.value}-{t}" for r, t in TABLES])
def test_the_widest_page_of_every_table_uses_at_most_half_the_scan_budget(
    executor: db.Executor, monkeypatch: pytest.MonkeyPatch, role: Role, table: str
) -> None:
    query = VALIDATOR.validate(f"SELECT * FROM {table}", role)
    result = executor.execute(query, subject=f"test-{role}")
    rows, _ = present(role, [[_cell(value) for value in row] for row in result.rows])
    monkeypatch.setattr("mcp_server.policy.output_filter.MAX_SCAN_WORDS", MAX_SCAN_WORDS // 2)
    OutputFilter(bytes(32), {}).scan(_texts(rows))  # TooMuchTextError past half
