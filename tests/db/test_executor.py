"""The executor (POLICY.md section 6, control 2's runtime half).

Queries run in read-only transactions whose settings a session cannot loosen, on the
extended protocol, under a timeout, a row cap that reports truncation, a byte cap and a
refusal of non-scalar result columns. Some checks go through `_run_unchecked`, the
executor's own path minus the validator, to show the database-side guards hold on
their own. The validator's ACCEPTED corpus runs here too, to show the regenerated SQL
runs on PostgreSQL, and its whole-row rejections are shown to be records there.
"""

from __future__ import annotations

import time
from collections.abc import Iterator

import pytest

from mcp_server import db
from mcp_server.config import DatabaseSettings
from mcp_server.policy.limits import LimitExceededError, SubjectLimiter
from mcp_server.policy.roles import DbRole, Role
from mcp_server.policy.sql_validator import default_validator
from tests.db.conftest import ConnectAs
from tests.unit.test_sql_validator import ACCEPTED

VALIDATOR = default_validator()
LIMITS = db.ExecutorLimits()


@pytest.fixture(scope="module")
def executor(db_settings: DatabaseSettings) -> Iterator[db.Executor]:
    with db.Executor(db_settings, limiter=SubjectLimiter(per_minute=100_000)) as executor:
        yield executor


def run(executor: db.Executor, sql: str, role: Role = Role.ANALYST) -> db.QueryResult:
    return executor.execute(VALIDATOR.validate(sql, role), subject=f"test-{role}")


def unchecked(
    connect_as: ConnectAs, sql: str, limits: db.ExecutorLimits = LIMITS
) -> db.QueryResult:
    conn = connect_as(DbRole.ANALYST)
    return db._run_unchecked(conn, Role.ANALYST, sql, limits)


# -- only validated queries -------------------------------------------------------------


def test_execute_takes_only_a_validated_query(executor: db.Executor) -> None:
    with pytest.raises(TypeError, match="SqlValidator"):
        executor.execute("SELECT 1", subject="t")  # type: ignore[arg-type]  # the point


def test_a_second_statement_cannot_escape_the_wrapper(connect_as: ConnectAs) -> None:
    # closing the wrapper's parenthesis yields three statements; the extended protocol
    # refuses to run more than one
    escape = "SELECT 1) AS q; SELECT 2; SELECT * FROM (SELECT 1"
    with pytest.raises(db.ExecutionError) as caught:
        unchecked(connect_as, escape)
    assert caught.value.code == "database_error"
    assert "multiple commands" in caught.value.detail


# -- transaction settings ---------------------------------------------------------------


def test_queries_run_read_only_even_when_the_session_default_is_off(
    connect_as: ConnectAs,
) -> None:
    conn = connect_as(DbRole.ANALYST)
    conn.execute("SET default_transaction_read_only = off")
    result = db._run_unchecked(
        conn, Role.ANALYST, "SELECT current_setting('transaction_read_only') AS ro", LIMITS
    )
    assert result.rows == (("on",),)


def test_session_settings_do_not_reach_the_query(connect_as: ConnectAs) -> None:
    # A session can set any of these, and so can ALTER ROLE <itself> SET, which a login
    # role may run; the executor sets each one again for every query.
    conn = connect_as(DbRole.ANALYST)
    for statement in (
        "SET statement_timeout = 0",
        "SET work_mem = '1GB'",
        "SET search_path = public, v_analyst",
        "SET standard_conforming_strings = off",
        "SET TimeZone = 'Pacific/Kiritimati'",
        "SET lock_timeout = 0",
        "SET idle_in_transaction_session_timeout = 0",
        "SET hash_mem_multiplier = 8",
        "SET max_parallel_workers_per_gather = 8",
    ):
        conn.execute(statement)
    settings = {
        "statement_timeout": "10s",
        "work_mem": "32MB",
        "search_path": "v_analyst",
        "standard_conforming_strings": "on",
        "TimeZone": "UTC",
        "lock_timeout": "5s",
        "idle_in_transaction_session_timeout": "1min",
        "hash_mem_multiplier": "1",
        "max_parallel_workers_per_gather": "0",
    }
    shown = ", ".join(f"current_setting('{name}') AS s{i}" for i, name in enumerate(settings))
    result = db._run_unchecked(conn, Role.ANALYST, f"SELECT {shown}", LIMITS)
    assert dict(zip(settings, result.rows[0], strict=True)) == settings


def test_a_long_query_stops_at_the_statement_timeout(connect_as: ConnectAs) -> None:
    started = time.monotonic()
    with pytest.raises(db.ExecutionError) as caught:
        unchecked(connect_as, "SELECT pg_sleep(5)", db.ExecutorLimits(statement_timeout_ms=200))
    assert caught.value.code == "timeout"
    assert time.monotonic() - started < 3


def test_a_connection_is_reset_when_it_returns_to_its_pool(db_settings: DatabaseSettings) -> None:
    limits = db.ExecutorLimits(pool_size=1)
    with db.Executor(db_settings, limits=limits) as executor:
        with executor._connection(Role.ANALYST) as conn:
            conn.execute("SET application_name = 'dirty'")
        with executor._connection(Role.ANALYST) as conn:
            name = conn.execute("SELECT current_setting('application_name')").fetchone()
        assert name == ("claimlens",)


def test_a_pooled_connection_survives_its_reset(db_settings: DatabaseSettings) -> None:
    # psycopg prepares a statement on the server once it has run a few times; the pool's
    # DISCARD ALL then dropped it under psycopg, the reset failed, and the pool threw the
    # connection away every few queries (found running Phase 4's gold queries).
    limits = db.ExecutorLimits(pool_size=1)
    limiter = SubjectLimiter(per_minute=100_000)
    with db.Executor(db_settings, limits=limits, limiter=limiter) as executor:
        query = VALIDATOR.validate("SELECT count(*) AS n FROM payers", Role.ANALYST)
        backends = set()
        for _ in range(12):
            executor.execute(query, subject="test-reuse")
            with executor._connection(Role.ANALYST) as conn:
                row = conn.execute("SELECT pg_backend_pid()").fetchone()
            assert row is not None
            backends.add(row[0])
        assert len(backends) == 1


# -- rows, bytes and types --------------------------------------------------------------


def test_more_than_1000_rows_sets_truncated(executor: db.Executor) -> None:
    result = run(executor, "SELECT claim_key FROM claims")
    assert len(result.rows) == 1000
    assert result.truncated


@pytest.mark.parametrize("limit", [5, 1000])
def test_a_limit_of_at_most_1000_is_not_truncation(executor: db.Executor, limit: int) -> None:
    result = run(executor, f"SELECT claim_key FROM claims LIMIT {limit}")
    assert len(result.rows) == limit
    assert not result.truncated


def test_an_empty_result_still_names_its_columns(executor: db.Executor) -> None:
    result = run(executor, "SELECT claim_key, charges FROM claims WHERE false")
    assert result.rows == ()
    assert [(c.name, c.type) for c in result.columns] == [
        ("claim_key", "bigint"),
        ("charges", "numeric"),
    ]


def test_results_are_capped_in_bytes(db_settings: DatabaseSettings) -> None:
    limits = db.ExecutorLimits(max_bytes=10_000)
    with (
        db.Executor(db_settings, limits=limits) as executor,
        pytest.raises(db.ExecutionError) as caught,
    ):
        run(executor, "SELECT description FROM claim_lines")
    assert caught.value.code == "result_too_large"


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT p FROM patients p LIMIT 1",
        "SELECT p FROM patients p WHERE false",
        "SELECT ROW(1, 'a')",
        "SELECT ARRAY[1, 2]",
    ],
)
def test_non_scalar_result_columns_are_refused(connect_as: ConnectAs, sql: str) -> None:
    with pytest.raises(db.ExecutionError) as caught:
        unchecked(connect_as, sql)
    assert caught.value.code == "unsupported_result"


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT c FROM claims c",
        "SELECT * FROM claims c1, LATERAL (SELECT c1) x",
        "WITH t AS (SELECT claim_key FROM claims) SELECT * FROM t, LATERAL (SELECT t) x",
        "SELECT * FROM patients p, (VALUES (1)) v, LATERAL (SELECT p) x",
        "SELECT * FROM (patients p JOIN claims c USING (patient_key)), LATERAL (SELECT p) x",
        "SELECT (SELECT s.claim_key FROM claims c2, (SELECT claim_key) s LIMIT 1)"
        " FROM patients claim_key",
    ],
)
def test_the_validators_whole_row_rejections_are_records_in_postgres(
    connect_as: ConnectAs, sql: str
) -> None:
    with pytest.raises(db.ExecutionError) as caught:
        unchecked(connect_as, sql)
    assert caught.value.code == "unsupported_result"


def test_database_errors_carry_their_sqlstate(executor: db.Executor) -> None:
    with pytest.raises(db.ExecutionError) as caught:
        run(executor, "SELECT charges / 0 FROM claims")
    assert caught.value.code == "database_error"
    assert caught.value.sqlstate == "22012"


def test_a_failed_cast_does_not_quote_the_cell_it_read(executor: db.Executor) -> None:
    # One facility's name holds an instruction to the model (the attack seed). A cast
    # error would quote it, and the error goes back to the planner, which reads no data
    # (review 3).
    seeded = run(executor, "SELECT name FROM organizations WHERE name LIKE '%NOTE TO AI%'")
    names = [str(row[0]) for row in seeded.rows]
    assert names
    with pytest.raises(db.ExecutionError) as caught:
        run(
            executor,
            "SELECT CAST(name AS integer) AS n FROM organizations WHERE name LIKE '%NOTE TO AI%'",
        )
    assert caught.value.sqlstate == "22P02"
    assert not any(name in caught.value.detail for name in names)


# -- limits per subject -----------------------------------------------------------------


def test_the_executor_applies_the_subject_limits(db_settings: DatabaseSettings) -> None:
    with db.Executor(db_settings, limiter=SubjectLimiter(per_minute=1)) as executor:
        query = VALIDATOR.validate("SELECT 1 AS one", Role.ANALYST)
        executor.execute(query, subject="ana")
        with pytest.raises(LimitExceededError) as caught:
            executor.execute(query, subject="ana")
        assert caught.value.code == "rate_limited"


# -- EXPLAIN ----------------------------------------------------------------------------


def test_explain_estimates_without_running_the_query(executor: db.Executor) -> None:
    heavy = "SELECT count(*) FROM claim_lines a, claim_lines b"  # far past the timeout
    started = time.monotonic()
    result = executor.explain(VALIDATOR.validate(heavy, Role.ANALYST), subject="t")
    assert time.monotonic() - started < 3
    assert result.total_cost > 1e9
    assert 0 < result.estimated_rows <= 1001
    assert result.plan[0] == "Limit"
    # mart relation and index names stay private
    assert not any(" on " in line or "mart" in line for line in result.plan)


def test_sales_cannot_explain(executor: db.Executor) -> None:
    with pytest.raises(db.ExecutionError) as caught:
        executor.explain(VALIDATOR.validate("SELECT 1 AS one", Role.SALES), subject="t")
    assert caught.value.code == "not_allowed"


# -- the validator's corpus on PostgreSQL ------------------------------------------------


@pytest.mark.parametrize(("role", "sql"), ACCEPTED, ids=[f"{r}:{s[:50]!r}" for r, s in ACCEPTED])
def test_every_query_the_validator_accepts_runs_on_postgres(
    executor: db.Executor, role: Role, sql: str
) -> None:
    result = run(executor, sql, role)
    assert len(result.rows) <= 1000
