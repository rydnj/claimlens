"""The only module that opens database connections (CLAUDE.md, D9).

The executor runs validated queries (POLICY.md section 6). Each role has its own
connection pool on its own login. Every query runs in a read-only transaction with the
timeout, memory and search path set locally, wrapped as
`SELECT * FROM (<validated SQL>) AS q LIMIT 1001` and sent over the extended protocol,
which accepts exactly one statement. Rows stream in until the byte cap; more than 1,000
sets `truncated`; any result column that is not a plain scalar is refused. A connection
runs `DISCARD ALL` when it returns to its pool.

The audit store writes audit events as cl_audit_writer, which can insert and ask
whether a subject is locked out, and nothing else (POLICY.md section 9). The question
log writes the agent API's record of each question as cl_question_writer, which can
insert questions and nothing else (section 9). The fingerprint loader reads the output
filter's digests as cl_policy_reader (section 8).

Every connection gives up on a database that stops answering: TCP keepalives notice a
silent peer within about a minute, and a TCP user timeout bounds data it never
acknowledges, where the system supports one. The database's own statement timeout
cannot help then, since it is the database that enforces it.

The connection helpers at the end are for the database-layer tests, which prove the
database refuses on its own, without the validator.
"""

from __future__ import annotations

import json
import logging
import math
import re
import threading
from collections.abc import Generator, Iterator, Mapping
from contextlib import closing, contextmanager
from dataclasses import dataclass
from typing import Any, cast

import psycopg
from psycopg import errors, sql
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool, PoolTimeout

from mcp_server.config import AdminSettings, DatabaseSettings, QuestionLogSettings
from mcp_server.policy.audit import AuditEvent, QuestionRecord
from mcp_server.policy.limits import SubjectLimiter
from mcp_server.policy.roles import DbRole, Role
from mcp_server.policy.sql_validator import ValidatedQuery, issued

LOG = logging.getLogger(__name__)

CONNECT_TIMEOUT_S = 5
APPLICATION_NAME = "claimlens"
# libpq options that make a connection fail, rather than wait for hours, once the
# database or the network to it goes silent: a keepalive probe after 30 seconds idle,
# then every 10 seconds, failing after 3 unanswered; and at most 60 seconds for sent
# data to be acknowledged (ignored where the system has no TCP_USER_TIMEOUT).
_SILENT_PEER_OPTIONS = {
    "keepalives": 1,
    "keepalives_idle": 30,
    "keepalives_interval": 10,
    "keepalives_count": 3,
    "tcp_user_timeout": 60_000,  # milliseconds
}

Connection = psycopg.Connection[tuple[Any, ...]]

# Result column types the executor returns, by PostgreSQL's internal name, with the name
# reported to the caller. Anything else (a whole row, a record, an array) is refused.
_SCALAR_TYPE_NAMES = {
    "bool": "boolean",
    "int2": "smallint",
    "int4": "integer",
    "int8": "bigint",
    "numeric": "numeric",
    "float4": "real",
    "float8": "double precision",
    "text": "text",
    "varchar": "varchar",
    "bpchar": "char",
    "date": "date",
    "timestamp": "timestamp",
    "timestamptz": "timestamptz",
    "interval": "interval",
}
SCALAR_TYPES: dict[int, str] = {
    psycopg.postgres.types[name].oid: label for name, label in _SCALAR_TYPE_NAMES.items()
}
# One line of text EXPLAIN output that describes a plan node.
_PLAN_NODE = re.compile(
    r"^(?P<indent>\s*)(?P<arrow>->\s+)?(?P<node>.+?)\s+"
    r"\(cost=[\d.]+\.\.(?P<cost>[\d.]+) rows=(?P<rows>\d+) width=\d+\)$"
)
_NODE_TARGET = re.compile(r" (?:on|using) .*$")  # "Seq Scan on mart.claims c"

EXECUTION_CODES = frozenset(
    {
        "unavailable",
        "timeout",
        "result_too_large",
        "unsupported_result",
        "not_allowed",
        "database_error",
    }
)


class MissingCredentialError(RuntimeError):
    """A login role's password is not configured."""


class LoginFailedError(RuntimeError):
    """A login role could not connect: a wrong password, or no database to reach."""

    def __init__(self, role: DbRole, detail: str) -> None:
        super().__init__(
            f"could not log in to the database as {role.value}: {detail}; check "
            f"{role.value.upper()}_PASSWORD and that the database is reachable"
        )
        self.role = role


# What a failed query's message may say (review 3). PostgreSQL's own words are kept for
# the classes whose messages describe the query: feature not supported (0A), more than
# one row from a scalar subquery (21), and syntax or access rule violations (42). A data
# exception (22) can quote the value that failed, so it gets a fixed message.
QUERY_ERROR_CLASSES = frozenset({"0A", "21", "42"})
DATA_EXCEPTION_CLASS = "22"
DATA_EXCEPTION_MESSAGES = {
    "22012": "division by zero; guard the divisor, for example with NULLIF(divisor, 0)",
    "22P02": "a text value could not be read as the type it was cast to",
    "22007": "a value could not be read as a date or time",
    "22008": "a date or time value was out of range",
    "22003": "a number was out of range for its type; cast to numeric first",
}
DATA_EXCEPTION_MESSAGE = "an operation in the query could not handle a value it was given"
DATABASE_ERROR_MESSAGE = "the database could not run the query"


class ExecutionError(Exception):
    """A validated query failed or was refused while running; `code` is one of
    EXECUTION_CODES. No detail quotes a data value: a database_error's detail keeps
    PostgreSQL's words only where they describe the query (see _query_error). It still
    goes back to the caller inside the untrusted-data envelope, like a result."""

    def __init__(self, code: str, detail: str, *, sqlstate: str | None = None) -> None:
        if code not in EXECUTION_CODES:
            raise ValueError(f"unknown execution code {code}")
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail
        self.sqlstate = sqlstate


@dataclass(frozen=True)
class ExecutorLimits:
    statement_timeout_ms: int = 10_000
    lock_timeout_ms: int = 5_000
    idle_in_transaction_timeout_ms: int = 60_000
    work_mem: str = "32MB"
    max_rows: int = 1000
    max_bytes: int = 2 * 1024 * 1024
    pool_size: int = 4
    pool_timeout_s: float = 5.0


@dataclass(frozen=True)
class ResultColumn:
    name: str
    type: str  # the PostgreSQL type name, such as numeric or date


@dataclass(frozen=True)
class QueryResult:
    columns: tuple[ResultColumn, ...]
    rows: tuple[tuple[Any, ...], ...]
    truncated: bool  # more than max_rows rows existed; max_rows are returned
    byte_size: int


@dataclass(frozen=True)
class ExplainResult:
    total_cost: float
    estimated_rows: int
    plan: tuple[str, ...]  # node types only, without relation or index names


class Executor:
    """Runs validated queries on each role's own connection pool."""

    def __init__(
        self,
        settings: DatabaseSettings,
        *,
        limits: ExecutorLimits | None = None,
        limiter: SubjectLimiter | None = None,
    ) -> None:
        self.settings = settings
        self.limits = limits if limits is not None else ExecutorLimits()
        # Not `limiter or ...`: an empty limiter has no length, so it is falsy.
        self.limiter = limiter if limiter is not None else SubjectLimiter()
        self._pools: dict[Role, ConnectionPool[Connection]] = {}
        self._lock = threading.Lock()

    def __enter__(self) -> Executor:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        """Close every pool."""
        with self._lock:
            pools, self._pools = list(self._pools.values()), {}
        for pool in pools:
            pool.close()

    def check_logins(self, timeout_s: float) -> None:
        """Open every role's pool and wait for its first connection, so a wrong password
        shows at startup rather than as a busy database later. Raises LoginFailedError
        naming the first role that could not connect within `timeout_s`."""
        for role in Role:
            try:
                self._pool(role).wait(timeout=timeout_s)
            except PoolTimeout:
                detail = f"no connection within {timeout_s:g} seconds"
                raise LoginFailedError(DbRole.for_role(role), detail) from None

    def execute(self, query: ValidatedQuery, *, subject: str) -> QueryResult:
        """Run a validated query for `subject`."""
        _require_validated(query)
        with self.limiter.slot(subject), self._connection(query.role) as conn:
            return _run_unchecked(conn, query.role, query.sql, self.limits)

    def explain(self, query: ValidatedQuery, *, subject: str) -> ExplainResult:
        """Estimate a validated query's cost with EXPLAIN, which does not run it."""
        _require_validated(query)
        if query.role is Role.SALES:
            raise ExecutionError(
                "not_allowed",
                "explain_sql is not available to sales: planner estimates are counts that "
                "small-count suppression would otherwise hide",
            )
        with self.limiter.slot(subject), self._connection(query.role) as conn:
            lines = _explain_unchecked(conn, query.role, query.sql, self.limits)
        return _plan_summary(lines)

    @contextmanager
    def _connection(self, role: Role) -> Iterator[Connection]:
        try:
            connection = self._pool(role).connection(timeout=self.limits.pool_timeout_s)
            conn = connection.__enter__()
        except PoolTimeout:
            raise ExecutionError(
                "unavailable", "no database connection is free; try again shortly"
            ) from None
        try:
            yield conn
        except BaseException as error:
            if not connection.__exit__(type(error), error, error.__traceback__):
                raise
        else:
            connection.__exit__(None, None, None)

    def _pool(self, role: Role) -> ConnectionPool[Connection]:
        with self._lock:
            pool = self._pools.get(role)
            if pool is None:
                # No server-side prepared statements: the reset's DISCARD ALL drops them
                # under psycopg, the reset fails and the pool discards the connection.
                # Queries still go over the extended protocol, which takes one statement.
                pool = ConnectionPool(
                    kwargs={**_connect_kwargs(DbRole.for_role(role), self.settings)}
                    | {"autocommit": True, "prepare_threshold": None},
                    min_size=1,
                    max_size=self.limits.pool_size,
                    open=False,
                    check=ConnectionPool.check_connection,
                    reset=_reset,
                    name=f"claimlens-{role.value}",
                    timeout=self.limits.pool_timeout_s,
                )
                pool.open()
                self._pools[role] = pool
            return pool


NOT_ISSUED = "the executor runs only queries returned by SqlValidator.validate"


def _require_validated(query: object) -> None:
    # issued(), not only the type: a copy or a dataclasses.replace() of a validated
    # query has the type and the issuer, but can carry other SQL
    if not isinstance(query, ValidatedQuery) or not issued(query):
        raise TypeError(NOT_ISSUED)


def _reset(conn: Connection) -> None:
    """Undo anything a session changed before the connection serves someone else."""
    conn.execute("DISCARD ALL")


def _trusted(sql_text: str) -> sql.SQL:
    # psycopg types sql.SQL as taking only literal strings, to keep user text out. The
    # text here is SQL the validator regenerated, or a test's own constant.
    return sql.SQL(sql_text)


def _begin(conn: Connection, role: Role, limits: ExecutorLimits) -> None:
    """Make the open transaction read-only and set its limits, whatever the session set.

    A session can change any of these, and so can a login role's own defaults (ALTER ROLE
    <itself> SET), so each is set again for every query. Dates follow UTC, and work_mem
    holds for each sort or hash step with no doubling for hashes and no parallel workers.
    """
    conn.execute(
        sql.SQL(
            "SET TRANSACTION READ ONLY; SET LOCAL statement_timeout = {}; "
            "SET LOCAL lock_timeout = {}; SET LOCAL idle_in_transaction_session_timeout = {}; "
            "SET LOCAL work_mem = {}; SET LOCAL hash_mem_multiplier = 1; "
            "SET LOCAL max_parallel_workers_per_gather = 0; SET LOCAL search_path = {}; "
            "SET LOCAL TimeZone = 'UTC'; SET LOCAL standard_conforming_strings = on"
        ).format(
            sql.Literal(limits.statement_timeout_ms),
            sql.Literal(limits.lock_timeout_ms),
            sql.Literal(limits.idle_in_transaction_timeout_ms),
            sql.Literal(limits.work_mem),
            sql.Identifier(role.view_schema),
        )
    )


def _run_unchecked(
    conn: Connection, role: Role, sql_text: str, limits: ExecutorLimits
) -> QueryResult:
    """Run SQL exactly as the executor does, minus the validator. Database-layer tests
    only: no tool reaches this, and `Executor.execute` takes only a ValidatedQuery."""
    inner = _trusted(sql_text)
    wrapped = sql.SQL("SELECT * FROM ({}) AS q LIMIT {}").format(
        inner, sql.Literal(limits.max_rows + 1)
    )
    columns: tuple[ResultColumn, ...] | None = None
    rows: list[tuple[Any, ...]] = []
    size, truncated = 0, False
    try:
        with conn.transaction(), conn.cursor(binary=True) as cur:
            _begin(conn, role, limits)
            # binary=True sends the query over the extended protocol, one statement only
            stream = cast(Generator[tuple[Any, ...]], cur.stream(wrapped, binary=True))
            with closing(stream):
                for row in stream:
                    if columns is None:
                        columns = _result_columns(cur.description)
                    if len(rows) == limits.max_rows:
                        truncated = True
                        break
                    size += _row_bytes(row)
                    if size > limits.max_bytes:
                        raise ExecutionError(
                            "result_too_large",
                            f"the result passed {limits.max_bytes:,} bytes; select fewer or "
                            "narrower columns, or fewer rows",
                        )
                    rows.append(row)
            if columns is None:  # a stream with no rows carries no description
                cur.execute(sql.SQL("SELECT * FROM ({}) AS q LIMIT 0").format(inner), binary=True)
                columns = _result_columns(cur.description)
    except errors.QueryCanceled:
        raise ExecutionError(
            "timeout",
            f"the query ran past {limits.statement_timeout_ms / 1000:g} seconds and was stopped",
        ) from None
    except psycopg.Error as error:
        raise ExecutionError(
            "database_error", _query_error(error), sqlstate=error.sqlstate
        ) from None
    return QueryResult(columns=columns, rows=tuple(rows), truncated=truncated, byte_size=size)


def _explain_unchecked(
    conn: Connection, role: Role, sql_text: str, limits: ExecutorLimits
) -> list[str]:
    """EXPLAIN, with no options, of the statement the executor would run."""
    wrapped = sql.SQL("EXPLAIN SELECT * FROM ({}) AS q LIMIT {}").format(
        _trusted(sql_text), sql.Literal(limits.max_rows + 1)
    )
    try:
        with conn.transaction(), conn.cursor(binary=True) as cur:
            _begin(conn, role, limits)
            cur.execute(wrapped, binary=True)
            return [str(row[0]) for row in cur.fetchall()]
    except errors.QueryCanceled:
        raise ExecutionError("timeout", "planning the query took too long") from None
    except psycopg.Error as error:
        raise ExecutionError(
            "database_error", _query_error(error), sqlstate=error.sqlstate
        ) from None


def _result_columns(description: list[psycopg.Column] | None) -> tuple[ResultColumn, ...]:
    if description is None:
        raise ExecutionError("database_error", "the query returned no result description")
    columns = []
    for column in description:
        type_name = SCALAR_TYPES.get(column.type_code)
        if type_name is None:
            raise ExecutionError(
                "unsupported_result",
                f"column {column.name} holds a whole row, an array or another non-scalar "
                "value; select plain columns instead",
            )
        columns.append(ResultColumn(column.name, type_name))
    return tuple(columns)


def _row_bytes(row: tuple[Any, ...]) -> int:
    return sum(4 if value is None else len(str(value).encode()) for value in row)


def _message(error: psycopg.Error) -> str:
    diag = error.diag.message_primary
    return diag or (str(error).strip().splitlines() or [type(error).__name__])[0]


def _query_error(error: psycopg.Error) -> str:
    """What a failed query's caller is told, ending with the SQLSTATE. The caller is the
    agent's planner, which reads no data, and PostgreSQL's message for a data exception
    can quote the value that failed, such as a cell a cast could not read (review 3). So
    its words are kept only for the classes that describe the query itself; a data
    exception gets a fixed message for its SQLSTATE, and any other failure a generic
    one."""
    state = error.sqlstate
    if state is None:
        return DATABASE_ERROR_MESSAGE
    if state[:2] in QUERY_ERROR_CLASSES:
        message = _message(error)
    elif state[:2] == DATA_EXCEPTION_CLASS:
        message = DATA_EXCEPTION_MESSAGES.get(state, DATA_EXCEPTION_MESSAGE)
    else:
        message = DATABASE_ERROR_MESSAGE
    return f"{message} (SQLSTATE {state})"


def _plan_summary(lines: list[str]) -> ExplainResult:
    """The top node's cost and rows, and the plan's node types. Conditions, filters and
    the relation and index names are dropped: they would show the mart behind the
    role's views."""
    nodes: list[str] = []
    top: re.Match[str] | None = None
    for line in lines:
        match = _PLAN_NODE.match(line)
        if match is None:
            continue
        top = top or match
        arrow = "-> " if match["arrow"] else ""
        nodes.append(f"{match['indent']}{arrow}{_NODE_TARGET.sub('', match['node'])}")
    if top is None:
        raise ExecutionError("database_error", "EXPLAIN returned no plan")
    return ExplainResult(
        total_cost=float(top["cost"]), estimated_rows=int(top["rows"]), plan=tuple(nodes)
    )


class AuditUnavailableError(RuntimeError):
    """The audit log could not be written or asked; the server then fails closed."""


MAX_AUDIT_TEXT = 64 * 1024  # characters of one SQL text or question kept in an event
MAX_AUDIT_ARGUMENTS = 64 * 1024  # bytes of JSON arguments kept in an event
MAX_SUMMARY_KEYS = 50  # argument names kept when the arguments are too large to keep
MAX_SUMMARY_KEY_LENGTH = 200
MAX_STUB_TEXT = 200  # characters of each field a stub event keeps
AUDIT_WRITE_FAILED = "audit_write_failed"  # the reason a stub event carries
_NUL, _REPLACEMENT = chr(0), chr(0xFFFD)
_SURROGATES = re.compile("[\ud800-\udfff]")
# The text that stands for a float JSON cannot hold, by the float's str().
NONFINITE_TEXT = {"nan": "NaN", "inf": "Infinity", "-inf": "-Infinity"}
_AUDIT_COLUMNS = (
    "event_id",
    "request_id",
    "correlation_id",
    "client_address",
    "subject",
    "role",
    "method",
    "tool",
    "arguments",
    "claimed_question",
    "submitted_sql",
    "executed_sql",
    "row_count",
    "patient_keys",
    "outcome",
    "reason",
    "hits",
    "duration_ms",
)
_AUDIT_INSERT = sql.SQL("INSERT INTO audit.events ({}) VALUES ({})").format(
    sql.SQL(", ").join(map(sql.Identifier, _AUDIT_COLUMNS)),
    sql.SQL(", ").join(map(sql.Placeholder, _AUDIT_COLUMNS)),
)
_QUESTION_COLUMNS = (
    "request_id",
    "client_address",
    "subject",
    "role",
    "question",
    "clarification_asked",
    "clarification_reply",
)
_QUESTION_INSERT = sql.SQL("INSERT INTO audit.questions ({}) VALUES ({})").format(
    sql.SQL(", ").join(map(sql.Identifier, _QUESTION_COLUMNS)),
    sql.SQL(", ").join(map(sql.Placeholder, _QUESTION_COLUMNS)),
)


class AuditStore:
    """Writes audit events and asks about lockouts, as cl_audit_writer.

    The database stamps each event's time. Text and numbers the log cannot hold are
    replaced, so every event can be written; if the log still refuses one, a stub with
    the request's who and what is written instead (outcome error, reason
    audit_write_failed). Any failure raises AuditUnavailableError, whose message names
    only the error's type, never a value from the event.
    """

    def __init__(
        self, settings: DatabaseSettings, *, pool_size: int = 2, timeout_s: float = 5.0
    ) -> None:
        self._timeout_s = timeout_s
        self._pool: ConnectionPool[Connection] = ConnectionPool(
            kwargs=_connect_kwargs(DbRole.AUDIT_WRITER, settings) | {"autocommit": True},
            min_size=1,
            max_size=pool_size,
            open=False,
            check=ConnectionPool.check_connection,
            name="claimlens-audit",
            timeout=timeout_s,
        )
        self._pool.open()

    def __enter__(self) -> AuditStore:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self._pool.close()

    def check_login(self, timeout_s: float) -> None:
        """Wait for the pool's first connection, or raise LoginFailedError."""
        try:
            self._pool.wait(timeout=timeout_s)
        except PoolTimeout:
            detail = f"no connection within {timeout_s:g} seconds"
            raise LoginFailedError(DbRole.AUDIT_WRITER, detail) from None

    def append(self, event: AuditEvent) -> None:
        """Insert one event, or raise AuditUnavailableError. An event the log refuses
        leaves a stub before the error is raised, so no request goes unrecorded."""
        try:
            self._insert(event)
        except (PoolTimeout, psycopg.OperationalError) as error:
            raise _unavailable("written", error) from None  # the log is out of reach
        except Exception as error:  # the log refused something in this event
            self._insert_stub(event, error)
            raise _unavailable("written", error) from None

    def _insert(self, event: AuditEvent) -> None:
        values = _audit_values(event)
        with self._pool.connection(timeout=self._timeout_s) as conn:
            conn.execute(_AUDIT_INSERT, values)

    def _insert_stub(self, event: AuditEvent, error: Exception) -> None:
        stub = AuditEvent(
            method=_stub_text(event.method) or "unknown",
            outcome="error",
            event_id=event.event_id,
            request_id=_stub_text(event.request_id),
            correlation_id=_stub_text(event.correlation_id),
            client_address=_stub_text(event.client_address),
            subject=_stub_text(event.subject),
            role=event.role,
            tool=_stub_text(event.tool),
            reason=AUDIT_WRITE_FAILED,
        )
        try:
            self._insert(stub)
        except Exception as stub_error:
            # The types only: an error's message could quote a value, and logs carry none.
            LOG.error(  # noqa: TRY400
                "audit event %s and its stub were refused (%s, then %s)",
                event.event_id,
                type(error).__name__,
                type(stub_error).__name__,
            )
        else:
            LOG.error(
                "audit event %s was refused (%s); a stub was written",
                event.event_id,
                type(error).__name__,
            )

    def subject_locked(self, subject: str) -> bool:
        """Whether identifier hits have locked the subject out (POLICY.md section 8)."""
        with self._connection("asked") as conn:
            row = conn.execute("SELECT audit.subject_locked(%s)", (_scrub(subject),)).fetchone()
        return bool(row and row[0])

    @contextmanager
    def _connection(self, verb: str) -> Iterator[Connection]:
        try:
            with self._pool.connection(timeout=self._timeout_s) as conn:
                yield conn
        except (PoolTimeout, psycopg.Error) as error:
            raise _unavailable(verb, error) from None


class QuestionLog:
    """Writes the agent API's record of each question as cl_question_writer
    (POLICY.md section 9).

    The database stamps each question's time, and a request id is recorded once. Text
    the log cannot hold is replaced, and text longer than MAX_AUDIT_TEXT keeps its start,
    so every question can be written. Any failure raises AuditUnavailableError, whose
    message names only the error's type, never a value from the question.
    """

    def __init__(
        self, settings: QuestionLogSettings, *, pool_size: int = 2, timeout_s: float = 5.0
    ) -> None:
        self._timeout_s = timeout_s
        self._pool: ConnectionPool[Connection] = ConnectionPool(
            kwargs=_connect_kwargs(DbRole.QUESTION_WRITER, settings) | {"autocommit": True},
            min_size=1,
            max_size=pool_size,
            open=False,
            check=ConnectionPool.check_connection,
            name="claimlens-questions",
            timeout=timeout_s,
        )
        self._pool.open()

    def __enter__(self) -> QuestionLog:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self._pool.close()

    def check_login(self, timeout_s: float) -> None:
        """Wait for the pool's first connection, or raise LoginFailedError."""
        try:
            self._pool.wait(timeout=timeout_s)
        except PoolTimeout:
            detail = f"no connection within {timeout_s:g} seconds"
            raise LoginFailedError(DbRole.QUESTION_WRITER, detail) from None

    def ready(self) -> bool:
        """Whether a connection answers within the timeout."""
        try:
            with self._pool.connection(timeout=self._timeout_s) as conn:
                conn.execute("SELECT 1")
        except (PoolTimeout, psycopg.Error):
            return False
        return True

    def append(self, record: QuestionRecord) -> None:
        """Insert one question, or raise AuditUnavailableError."""
        values = {
            "request_id": _bounded_text(record.request_id),
            "client_address": _bounded_text(record.client_address),
            "subject": _bounded_text(record.subject),
            "role": record.role.value,
            "question": _bounded_text(record.question),
            "clarification_asked": _bounded_text(record.clarification_asked),
            "clarification_reply": _bounded_text(record.clarification_reply),
        }
        try:
            with self._pool.connection(timeout=self._timeout_s) as conn:
                conn.execute(_QUESTION_INSERT, values)
        except (PoolTimeout, psycopg.Error) as error:
            raise _unavailable("written", error) from None


def _unavailable(verb: str, error: Exception) -> AuditUnavailableError:
    return AuditUnavailableError(f"the audit log could not be {verb} ({type(error).__name__})")


def _scrub(value: Any) -> Any:
    """A value the log can hold. PostgreSQL text holds neither NUL nor a lone surrogate
    (which JSON can carry as an escape), and jsonb holds no NaN or infinity; a caller
    could send any of them to make the audit insert fail. Each is replaced, so the
    event is still written."""
    if isinstance(value, str):
        return _SURROGATES.sub(_REPLACEMENT, value.replace(_NUL, _REPLACEMENT))
    if isinstance(value, float) and not math.isfinite(value):
        return NONFINITE_TEXT[str(value)]
    if isinstance(value, Mapping):
        return {_scrub(str(key)): _scrub(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_scrub(item) for item in value]
    return value


def _stub_text(value: str | None) -> str | None:
    """A field for a stub event: printable ASCII only, so it cannot be refused."""
    if value is None:
        return None
    escaped = value[:MAX_STUB_TEXT].encode("ascii", "backslashreplace").decode("ascii")
    return "".join(c if c.isprintable() else "?" for c in escaped)


def _bounded_text(value: str | None) -> str | None:
    if value is None or len(value) <= MAX_AUDIT_TEXT:
        return cast(str | None, _scrub(value))
    cut = len(value) - MAX_AUDIT_TEXT
    return f"{_scrub(value[:MAX_AUDIT_TEXT])} [{cut:,} more characters not kept]"


def _bounded_arguments(arguments: Mapping[str, Any] | None) -> Jsonb | None:
    if arguments is None:
        return None
    text = json.dumps(arguments, default=str)
    size = len(text.encode())
    if size > MAX_AUDIT_ARGUMENTS:
        keys = sorted(str(key)[:MAX_SUMMARY_KEY_LENGTH] for key in arguments)
        summary = {"truncated": True, "bytes": size, "keys": keys[:MAX_SUMMARY_KEYS]}
        return Jsonb(_scrub(summary))
    return Jsonb(_scrub(json.loads(text)))


def _audit_values(event: AuditEvent) -> dict[str, Any]:
    return {
        "event_id": event.event_id,
        "request_id": _bounded_text(event.request_id),
        "correlation_id": _bounded_text(event.correlation_id),
        "client_address": _bounded_text(event.client_address),
        "subject": _bounded_text(event.subject),
        "role": None if event.role is None else event.role.value,
        "method": _bounded_text(event.method),
        "tool": _bounded_text(event.tool),
        "arguments": _bounded_arguments(event.arguments),
        "claimed_question": _bounded_text(event.claimed_question),
        "submitted_sql": _bounded_text(event.submitted_sql),
        "executed_sql": _bounded_text(event.executed_sql),
        "row_count": event.row_count,
        "patient_keys": event.patient_keys,
        "outcome": event.outcome,
        "reason": _bounded_text(event.reason),
        "hits": event.hits,
        "duration_ms": event.duration_ms,
    }


@dataclass(frozen=True)
class StoredFingerprints:
    """The output filter's digests, by kind, and the check digest of their key."""

    digests: dict[bytes, frozenset[str]]
    key_check: bytes | None


def load_fingerprints(settings: DatabaseSettings) -> StoredFingerprints:
    """Read policy.fingerprints as cl_policy_reader; LoginFailedError if it cannot
    connect."""
    found: dict[bytes, set[str]] = {}
    try:
        reader = connect(DbRole.POLICY_READER, settings, autocommit=True)
    except psycopg.OperationalError as error:
        raise LoginFailedError(DbRole.POLICY_READER, _message(error)) from None
    with reader as conn:
        for digest, kind in conn.execute("SELECT digest, kind FROM policy.fingerprints"):
            found.setdefault(bytes(digest), set()).add(kind)
        row = conn.execute("SELECT key_check FROM policy.fingerprint_key").fetchone()
    return StoredFingerprints(
        digests={digest: frozenset(kinds) for digest, kinds in found.items()},
        key_check=None if row is None else bytes(row[0]),
    )


def _connect_kwargs(
    role: DbRole, settings: DatabaseSettings | QuestionLogSettings
) -> dict[str, Any]:
    return {
        "host": settings.db_host,
        "port": settings.db_port,
        "dbname": settings.db_name,
        "user": role.value,
        "password": _password(role, settings),
        "sslmode": settings.db_sslmode,
        "connect_timeout": CONNECT_TIMEOUT_S,
        "application_name": APPLICATION_NAME,
        **_SILENT_PEER_OPTIONS,
    }


def _password(role: DbRole, settings: DatabaseSettings | QuestionLogSettings) -> str:
    secret = getattr(settings, f"{role.value}_password", None)
    if secret is None:
        raise MissingCredentialError(f"{role.value.upper()}_PASSWORD is not set")
    value: str = secret.get_secret_value()
    return value


def connect(
    role: DbRole,
    settings: DatabaseSettings | QuestionLogSettings,
    *,
    autocommit: bool = False,
) -> Connection:
    """Open a connection as one of the login roles; the question writer's password
    is in QuestionLogSettings, every other role's in DatabaseSettings."""
    return psycopg.connect(**_connect_kwargs(role, settings), autocommit=autocommit)


def connect_admin(settings: AdminSettings) -> Connection:
    """Open a superuser connection, for tests and build-time checks only.

    The MCP server never calls this: its environment carries no superuser password.
    """
    options: dict[str, Any] = {
        "host": settings.db_host,
        "port": settings.db_port,
        "dbname": settings.db_name,
        "user": settings.postgres_user,
        "password": settings.postgres_password.get_secret_value(),
        "sslmode": settings.db_sslmode,
        "connect_timeout": CONNECT_TIMEOUT_S,
        "application_name": f"{APPLICATION_NAME}-admin",
        **_SILENT_PEER_OPTIONS,
    }
    return psycopg.connect(**options, autocommit=True)
