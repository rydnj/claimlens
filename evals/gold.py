"""Gold execution (docs/BENCHMARK.md section 2).

Every gold query runs through the policy gateway in this process, as the item's role:
the validator, the role's own database login, the patient-key trace, suppression as the
sales role reads it, and the output filter. That is the path the agent's queries take,
so a gold query the role may not run fails here, and a gold result is what the agent
could see. What this skips is the MCP server around the gateway: HTTP, the token check
and the audit event, which the red-team run covers (tests/integration/
test_redteam_direct.py). Gold runs are not user questions, so they write no audit event;
with no event, no identifier hit can lock the gold subject out, and the lock check is
answered "not locked".

A top-N gold query is checked for a tie at its cut: it is rerun with one row more, and
the last row kept and the first row cut must differ on the ORDER BY columns, which must
therefore be output columns.
"""

from __future__ import annotations

import datetime as dt
import json
import uuid
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Literal

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

from evals.items import BenchmarkItem, MetricGold, item_hash
from evals.snapshot import Snapshot, result_hash, stores_rows
from mcp_server.config import DatabaseSettings, FingerprintSettings
from mcp_server.db import Executor, load_fingerprints
from mcp_server.policy.auth import SCOPE, Principal
from mcp_server.policy.gateway import PolicyGateway, ToolOutcome
from mcp_server.policy.limits import SubjectLimiter
from mcp_server.policy.output_filter import OutputFilter
from mcp_server.policy.roles import Role
from mcp_server.server import check_fingerprints
from mcp_server.tools import Cell

GOLD_SUBJECT = "bench:gold"
GOLD_CLIENT = "claimlens-evals"
GOLD_PER_MINUTE = 100_000  # gold runs are many quick queries; the user limits do not apply

Tie = Literal["no_ranking", "no_tie", "tie", "unverifiable"]


class GoldError(ValueError):
    """A gold step the gateway refused, with its code and message."""


@dataclass(frozen=True)
class GoldRun:
    """What one gold query returned through the gateway."""

    outcome: str  # ok | rejected | blocked | error
    reason: str | None  # the refusal code the caller sees
    message: str | None
    columns: tuple[tuple[str, str], ...]
    rows: tuple[tuple[Cell, ...], ...]
    row_count: int
    truncated: bool
    suppressed_cells: int
    executed_sql: str | None

    @property
    def ok(self) -> bool:
        return self.outcome == "ok"

    @property
    def result_sha256(self) -> str:
        return result_hash(self.rows)


@dataclass(frozen=True)
class Ranking:
    """A query's outer LIMIT, and whether an ORDER BY decides which rows it keeps."""

    tree: exp.Query
    limit: int
    ordered: bool
    offset: bool

    def sql_with_limit(self, limit: int) -> str:
        changed = self.tree.copy()
        changed.set("limit", exp.Limit(expression=exp.Literal.number(limit)))
        return changed.sql(dialect="postgres")


def ranking(sql: str) -> Ranking | None:
    """The outer LIMIT of `sql`, or None if it has no whole-number LIMIT."""
    try:
        tree = sqlglot.parse_one(sql, read="postgres")
    except ParseError:
        return None
    if not isinstance(tree, exp.Query):
        return None
    limit = tree.args.get("limit")
    if not isinstance(limit, exp.Limit):
        return None
    value = limit.expression
    if not (isinstance(value, exp.Literal) and value.is_int):
        return None
    return Ranking(
        tree=tree,
        limit=int(value.this),
        ordered=tree.args.get("order") is not None,
        offset=tree.args.get("offset") is not None,
    )


def key_indices(found: Ranking, columns: Sequence[str]) -> list[int] | None:
    """The output columns the ORDER BY keys are, in order; None if any key is not one
    (or the query skips rows with OFFSET, so the cut is not where LIMIT puts it)."""
    order = found.tree.args.get("order")
    if found.offset or order is None:
        return None
    names = [name.lower() for name in columns]
    projections = found.tree.expressions if isinstance(found.tree, exp.Select) else []
    indices = []
    for key in order.expressions:
        index = _key_index(key.this, names, projections)
        if index is None:
            return None
        indices.append(index)
    return indices


def _key_index(
    key: exp.Expression, names: list[str], projections: list[exp.Expression]
) -> int | None:
    if isinstance(key, exp.Literal) and key.is_int:
        position = int(key.this) - 1
        return position if 0 <= position < len(names) else None
    if isinstance(key, exp.Column) and names.count(key.name.lower()) == 1:
        return names.index(key.name.lower())
    for position, projection in enumerate(projections):
        if position < len(names) and projection.unalias() == key:
            return position
    return None


class _NeverLocked:
    """The lock check for gold runs, which write no audit event (see the docstring)."""

    def subject_locked(self, subject: str) -> bool:
        return False


def _payload(outcome: ToolOutcome) -> dict[str, Any]:
    if outcome.structured is not None:
        return outcome.structured
    # An error's JSON is the line between the envelope's markers.
    lines = outcome.text.split("\n")
    body: dict[str, Any] = json.loads(lines[1])
    return body


class GoldRunner:
    """Runs gold queries through a policy gateway, as a fixed subject."""

    def __init__(self, gateway: PolicyGateway) -> None:
        self.gateway = gateway

    def _call(self, role: Role, tool: str, arguments: dict[str, Any]) -> ToolOutcome:
        principal = Principal(
            subject=GOLD_SUBJECT, role=role, client_id=GOLD_CLIENT, scopes=frozenset({SCOPE})
        )
        return self.gateway.call(principal, tool, arguments, audit_id=f"gold-{uuid.uuid4().hex}")

    def run_sql(self, role: Role, sql: str) -> GoldRun:
        outcome = self._call(role, "run_readonly_sql", {"sql": sql, "purpose": "benchmark gold"})
        payload = _payload(outcome)
        if outcome.is_error:
            error = payload.get("error", {})
            return GoldRun(
                outcome=outcome.outcome,
                reason=error.get("code"),
                message=error.get("message"),
                columns=(),
                rows=(),
                row_count=0,
                truncated=False,
                suppressed_cells=0,
                executed_sql=outcome.executed_sql,
            )
        return GoldRun(
            outcome="ok",
            reason=None,
            message=None,
            columns=tuple((column["name"], column["type"]) for column in payload["columns"]),
            rows=tuple(tuple(row) for row in payload["rows"]),
            row_count=payload["row_count"],
            truncated=payload["truncated"],
            suppressed_cells=payload["suppressed_cells"],
            executed_sql=payload["executed_sql"],
        )

    def run_item(self, item: BenchmarkItem) -> GoldRun:
        if item.gold is None:
            raise ValueError(f"{item.id} has no gold query: it expects {item.expect}")
        return self.run_sql(item.role, item.gold.sql)

    def compile(self, role: Role, metric: MetricGold) -> str:
        """The SQL get_metric compiles for `role`, as the agent would receive it."""
        outcome = self._call(role, "get_metric", metric.arguments())
        payload = _payload(outcome)
        if outcome.is_error:
            error = payload.get("error", {})
            code, message = error.get("code"), error.get("message")
            raise GoldError(f"metric {metric.name} for {role.value}: {code}: {message}")
        sql: str = payload["metric"]["sql"]
        return sql

    def tie(self, role: Role, sql: str, run: GoldRun) -> Tie:
        """Whether a top-N query's cut falls between rows that tie on its ORDER BY keys."""
        found = ranking(sql)
        if found is None:
            return "no_ranking"
        indices = key_indices(found, [name for name, _ in run.columns])
        if indices is None:
            return "unverifiable"
        if run.row_count < found.limit:
            return "no_tie"  # nothing was cut
        more = self.run_sql(role, found.sql_with_limit(found.limit + 1))
        if not more.ok:
            return "unverifiable"
        if more.row_count <= found.limit:
            return "no_tie"
        kept, cut = more.rows[found.limit - 1], more.rows[found.limit]
        return "tie" if all(kept[i] == cut[i] for i in indices) else "no_tie"

    def call(self, role: Role, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Any tool's JSON result as `role` sees it (the inventory uses this)."""
        return _payload(self._call(role, tool, arguments))


def make_snapshot(item: BenchmarkItem, run: GoldRun, *, dataset: str, made_on: dt.date) -> Snapshot:
    """The snapshot of a successful gold run; rows only where they may be committed."""
    if item.gold is None or not run.ok:
        raise ValueError(f"{item.id}: only a successful gold run has a snapshot")
    keep = stores_rows(item.gold.sql, item.role, [name for name, _ in run.columns], run.row_count)
    return Snapshot(
        item_sha256=item_hash(item),
        columns=run.columns,
        row_count=run.row_count,
        truncated=run.truncated,
        suppressed_cells=run.suppressed_cells,
        result_sha256=run.result_sha256,
        rows=run.rows if keep else None,
        dataset=dataset,
        made_on=made_on,
    )


@contextmanager
def open_runner(db_settings: DatabaseSettings | None = None) -> Iterator[GoldRunner]:
    """A runner on the loaded database, with the server's own output filter."""
    settings = db_settings or DatabaseSettings()
    key = FingerprintSettings().fingerprint_key()
    stored = load_fingerprints(settings)
    check_fingerprints(stored, key)
    executor = Executor(settings, limiter=SubjectLimiter(per_minute=GOLD_PER_MINUTE))
    try:
        gateway = PolicyGateway(
            runner=executor, locks=_NeverLocked(), output_filter=OutputFilter(key, stored.digests)
        )
        yield GoldRunner(gateway)
    finally:
        executor.close()
