"""Patient keys in a result, for the audit (POLICY.md section 9, control 7).

The audit records the patient keys a result showed, so an administrator can answer
"who saw this patient". Before a query runs, `key_plan` traces each output column by
position, never by name, back through CTEs, subqueries in FROM, LATERAL, VALUES, scalar
subqueries and set operations to the role's views. Each column falls in one of three
groups:

- It shows patient_key values as they are, so it carries keys and they are recorded:
  the column itself, a cast with no length or precision to an integer, numeric, real,
  double precision, text or varchar type, min, max, coalesce, nullif, greatest, least,
  a CASE result, lag, lead, first_value, last_value and nth_value. Patient keys are row
  numbers, so each of those types holds them exactly.
- The key only counts, filters, groups, orders or is compared, so the column carries
  none: count, a window's PARTITION BY or ORDER BY, an aggregate's ORDER BY or FILTER, a
  CASE condition, comparisons and boolean operators.
- It computes a new value from the key: arithmetic, text functions, sum, avg, the
  statistics, string_agg, percentiles, casts that truncate or round, and anything else
  not listed above. The audit could not tell which patients such a value shows, so the
  query is refused before it runs (patient_key_transformed).

After the query runs, the result's columns must line up with the traced ones: the same
number, and the same name wherever the query names a column. Otherwise the result is
withheld (untraceable), as is a query whose columns cannot be traced at all. The
executed SQL in the same audit event remains the backstop.
"""

from __future__ import annotations

import enum
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from decimal import Decimal

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import Scope, build_scope

from mcp_server.policy.role_columns import RoleManifest
from mcp_server.policy.sql_validator import DIALECT, ValidatedQuery, name_values_columns

PATIENT_KEY = "patient_key"
MAX_KEY = 2**63 - 1  # the audit stores keys as bigint
MAX_KEY_DIGITS = len(str(MAX_KEY))

TRANSFORMED = "patient_key_transformed"
UNTRACEABLE = "untraceable"
KEY_CODES = frozenset({TRANSFORMED, UNTRACEABLE})

UNTRACEABLE_QUERY = (
    "the query's columns could not be traced to your tables, so it was not run; select "
    "columns from your tables by name"
)
UNTRACEABLE_RESULT = (
    "the result's columns could not be matched to the query, so it was withheld; name "
    "each column in the select list instead of using *"
)

# Types that hold every patient key exactly, when cast to with no length or precision.
EXACT_TYPES: frozenset[exp.DType] = frozenset(
    {
        exp.DataType.Type.SMALLINT,
        exp.DataType.Type.INT,
        exp.DataType.Type.BIGINT,
        exp.DataType.Type.DECIMAL,
        exp.DataType.Type.FLOAT,
        exp.DataType.Type.DOUBLE,
        exp.DataType.Type.TEXT,
        exp.DataType.Type.VARCHAR,
    }
)


class KeyTraceError(Exception):
    """A query or result whose patient keys the audit could not record; `code` is one
    of KEY_CODES."""

    def __init__(self, code: str, detail: str) -> None:
        if code not in KEY_CODES:
            raise ValueError(f"unknown key trace code {code}")
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


class Flow(enum.IntEnum):
    """How patient keys reach a value. Where several reach it, the largest wins."""

    NONE = 0  # counted, filtered, grouped, ordered or compared, never shown
    KEY = 1  # shown as they are
    TRANSFORMED = 2  # shown as a new value computed from them


@dataclass(frozen=True)
class KeyPlan:
    """Which output columns of a query carry patient keys, by position, and the names
    PostgreSQL will give the columns (None where it makes one up). A role without
    patient keys has no names to check."""

    keys: tuple[int, ...] = ()
    names: tuple[str | None, ...] | None = None

    def columns(self, names: Sequence[str]) -> tuple[int, ...]:
        """The key columns of a result whose columns are called `names`. Raises
        KeyTraceError when the result does not line up with the traced query."""
        if self.names is None:
            return ()
        if len(names) != len(self.names) or any(
            expected is not None and expected != actual
            for expected, actual in zip(self.names, names, strict=True)
        ):
            raise KeyTraceError(UNTRACEABLE, UNTRACEABLE_RESULT)
        return self.keys


def key_plan(query: ValidatedQuery, manifest: RoleManifest) -> KeyPlan:
    """Trace each output column of `query` to the role's views (see the module
    docstring). Raises KeyTraceError when a column computes a new value from patient
    keys, or when the columns cannot be traced."""
    keyed = frozenset(
        name for name, relation in manifest.relations.items() if PATIENT_KEY in relation.columns
    )
    if not keyed:
        return KeyPlan()
    try:
        flows, names = _trace(query, manifest, keyed)
    except (
        _UntraceableError,
        SqlglotError,
        RecursionError,
        KeyError,
        ValueError,
        AttributeError,
        TypeError,
    ):
        raise KeyTraceError(UNTRACEABLE, UNTRACEABLE_QUERY) from None
    for index, flow in enumerate(flows):
        if flow is Flow.TRANSFORMED:
            label = f" ({names[index]})" if names[index] else ""
            raise KeyTraceError(
                TRANSFORMED,
                f"column {index + 1}{label} computes a new value from patient_key, so the "
                "audit could not record which patients it shows; return patient_key as it "
                "is (or cast to integer, numeric or text, or through min or max), or count "
                "it",
            )
    return KeyPlan(keys=tuple(i for i, flow in enumerate(flows) if flow is Flow.KEY), names=names)


def patient_keys(rows: Sequence[Sequence[object]], columns: Sequence[int]) -> list[int]:
    """The distinct key values in `columns`, in the order they first appear."""
    keys: dict[int, None] = {}
    for row in rows:
        for index in columns:
            key = _as_key(row[index])
            if key is not None:
                keys.setdefault(key, None)
    return list(keys)


class _UntraceableError(Exception):
    """The tracer met a shape it does not know; the query is refused."""


def _trace(
    query: ValidatedQuery, manifest: RoleManifest, keyed: frozenset[str]
) -> tuple[list[Flow], tuple[str | None, ...]]:
    """Each output column's flow and expected name."""
    tree = qualify(
        name_values_columns(sqlglot.parse_one(query.sql, read=DIALECT)),
        schema={manifest.schema_name: manifest.column_types()},
        db=manifest.schema_name,
        dialect=DIALECT,
        validate_qualify_columns=False,
        identify=False,
    )
    root = build_scope(tree)
    if root is None:
        raise _UntraceableError
    tracer = _Tracer(root, manifest, keyed)
    flows, names = tracer.outputs(), tracer.expected_names()
    if len(flows) != len(names):
        raise _UntraceableError
    return flows, names


class _Tracer:
    """Traces output columns through a qualified query's scopes."""

    def __init__(self, root: Scope, manifest: RoleManifest, keyed: frozenset[str]) -> None:
        self.root = root
        self.schema = manifest.schema_name
        self.relations = frozenset(manifest.relations)
        self.keyed = keyed
        self.scopes = {id(scope.expression): scope for scope in root.traverse()}
        self.memo: dict[tuple[int, int], Flow] = {}

    def outputs(self) -> list[Flow]:
        """How patient keys reach each output column of the query."""
        return [self.position(self.root, index) for index in range(len(self.names(self.root)))]

    def expected_names(self) -> tuple[str | None, ...]:
        """The names PostgreSQL gives the output columns, None where it makes one up."""
        scope = self.root
        while isinstance(scope.expression, exp.SetOperation):
            scope = scope.set_operation_scopes[0]
        if not isinstance(scope.expression, exp.Select):
            raise _UntraceableError
        return tuple(
            _expected_name(projection, index)
            for index, projection in enumerate(scope.expression.selects)
        )

    def position(self, scope: Scope, index: int) -> Flow:
        """How patient keys reach output column `index` of the query `scope`."""
        key = (id(scope), index)
        if key not in self.memo:
            self.memo[key] = self._position(scope, index)
        return self.memo[key]

    def _position(self, scope: Scope, index: int) -> Flow:
        node = scope.expression
        if isinstance(node, exp.SetOperation):
            branches = scope.set_operation_scopes
            if not branches:
                raise _UntraceableError
            return max(self.position(branch, index) for branch in branches)
        if isinstance(node, exp.Select):
            selects = node.selects
            if index >= len(selects) or selects[index].is_star:
                raise _UntraceableError
            return self.flow(selects[index], scope)
        if isinstance(node, exp.Values):
            values = [_row(row) for row in node.expressions]
            if not values or any(index >= len(row) for row in values):
                raise _UntraceableError
            return max(self.flow(row[index], scope) for row in values)
        if isinstance(node, exp.Lateral):
            return self.position(self._lateral_query(node), index)
        raise _UntraceableError

    def names(self, scope: Scope) -> list[str]:
        """The output column names of the query `scope`, as its outer query refers to
        them."""
        node = scope.expression
        if isinstance(node, exp.SetOperation):
            if not scope.set_operation_scopes:
                raise _UntraceableError
            return self.names(scope.set_operation_scopes[0])
        if isinstance(node, exp.Select):
            if any(projection.is_star for projection in node.selects):
                raise _UntraceableError
            return [projection.alias_or_name for projection in node.selects]
        if isinstance(node, exp.Values | exp.Lateral):
            alias = node.args.get("alias")
            renamed = [c.name for c in alias.columns] if isinstance(alias, exp.TableAlias) else []
            if isinstance(node, exp.Lateral):
                own = self.names(self._lateral_query(node))
            else:
                width = len(_row(node.expressions[0])) if node.expressions else 0
                own = [f"column{n}" for n in range(1, width + 1)]
            return renamed + own[len(renamed) :]
        raise _UntraceableError

    def flow(self, top: exp.Expr, scope: Scope) -> Flow:
        """How patient keys reach the value of `top`, an expression in `scope`."""
        flows = [Flow.NONE]
        for node in self._sources(top):
            path = _path(node, top)
            if path is Flow.NONE:
                continue
            if isinstance(node, exp.TableColumn) or (
                isinstance(node, exp.Column) and isinstance(node.this, exp.Star)
            ):
                # a whole row that is shown, not only counted: which of its values show
                # cannot be told. The validator refuses these too; this does not rely on it.
                raise _UntraceableError
            if isinstance(node, exp.Column):
                inner = self.column(node, scope)
            else:  # a scalar subquery: its one column
                inner = self.position(self.scopes[id(node)], 0)
            flows.append(Flow.NONE if inner is Flow.NONE else max(path, inner))
        return max(flows)

    def column(self, column: exp.Column, scope: Scope) -> Flow:
        """How patient keys reach a column reference, through the FROM item it names
        (in `scope` or, for a correlated reference, an enclosing one)."""
        table = column.table
        owner: Scope | None = scope
        while owner is not None and table not in owner.sources:
            owner = owner.parent
        if owner is None:
            raise _UntraceableError
        source = owner.sources[table]
        if isinstance(source, exp.Table):
            if source.db != self.schema or source.name not in self.relations:
                raise _UntraceableError
            return (
                Flow.KEY if column.name == PATIENT_KEY and source.name in self.keyed else Flow.NONE
            )
        matches = [i for i, name in enumerate(self.names(source)) if name == column.name]
        if not matches:
            raise _UntraceableError
        return max(self.position(source, i) for i in matches)

    def _sources(self, top: exp.Expr) -> Iterator[exp.Expr]:
        """The column and whole-row references and the subqueries in `top`, without
        looking inside the subqueries, which have scopes of their own."""
        stack: list[exp.Expr] = [top]
        while stack:
            node = stack.pop()
            if (node is not top and id(node) in self.scopes) or isinstance(
                node, exp.Column | exp.TableColumn
            ):
                yield node
            elif isinstance(node, exp.Select | exp.SetOperation | exp.Values):
                raise _UntraceableError  # a query sqlglot gave no scope
            else:
                stack.extend(node.iter_expressions())

    def _lateral_query(self, lateral: exp.Lateral) -> Scope:
        query = lateral.this
        while isinstance(query, exp.Subquery):
            query = query.this
        scope = self.scopes.get(id(query))
        if scope is None:
            raise _UntraceableError
        return scope


def _row(row: exp.Expr) -> list[exp.Expr]:
    """A VALUES row's items."""
    return list(row.expressions) if isinstance(row, exp.Tuple) else [row]


def _path(node: exp.Expr, top: exp.Expr) -> Flow:
    """How the value of `node` reaches the value of `top`, which contains it."""
    flow = Flow.KEY
    child = node
    while child is not top:
        parent = child.parent
        if parent is None:
            raise _UntraceableError
        step = _step(parent, child)
        if step is Flow.NONE:
            return Flow.NONE
        flow = max(flow, step)
        child = parent
    return flow


# The parent passes the child's value on unchanged, or returns it as one of its own.
_PASSES: tuple[type[exp.Expr], ...] = (
    exp.Alias,
    exp.Paren,
    exp.Subquery,
    exp.Distinct,
    exp.Ordered,
    exp.Coalesce,
    exp.Greatest,
    exp.Least,
    exp.Max,
    exp.Min,
    exp.FirstValue,
    exp.LastValue,
)
# The parent's value never shows the child's: it counts, tests or compares it.
_HIDES: tuple[type[exp.Expr], ...] = (
    exp.Predicate,
    exp.And,
    exp.Or,
    exp.Not,
    exp.Count,
    exp.Grouping,
    exp.Where,
)


# For these parents, the arguments whose value they show as it is; the other arguments
# they hide (NONE) or compute from (TRANSFORMED).
_ARGUMENT_RULES: tuple[tuple[tuple[type[exp.Expr], ...], frozenset[str], Flow], ...] = (
    ((exp.Nullif,), frozenset({"this"}), Flow.NONE),  # the second argument is compared
    ((exp.Case, exp.If), frozenset({"ifs", "true", "false", "default"}), Flow.NONE),
    ((exp.Window, exp.Filter), frozenset({"this"}), Flow.NONE),  # PARTITION BY, ORDER BY
    ((exp.Lag, exp.Lead), frozenset({"this", "default"}), Flow.TRANSFORMED),
    ((exp.NthValue,), frozenset({"this"}), Flow.TRANSFORMED),
)


def _step(parent: exp.Expr, child: exp.Expr) -> Flow:
    """How the value of `child` reaches the value of its parent."""
    arg = child.arg_key
    if isinstance(parent, _HIDES):
        return Flow.NONE
    if isinstance(parent, _PASSES):
        return Flow.KEY
    if isinstance(parent, exp.Cast):
        exact = arg == "this" and _exact(parent.args.get("to"))
        return Flow.KEY if exact else Flow.TRANSFORMED
    if isinstance(parent, exp.Order):
        return _order_step(parent, arg)
    for kinds, shown, otherwise in _ARGUMENT_RULES:
        if isinstance(parent, kinds):
            return Flow.KEY if arg in shown else otherwise
    return Flow.TRANSFORMED


def _order_step(order: exp.Order, arg: str | None) -> Flow:
    """An ORDER BY inside an aggregate or a window only orders the values, except under
    WITHIN GROUP, where a percentile or mode reads its values from it."""
    if arg == "this":
        return Flow.KEY  # the values an aggregate gathers, in this order
    return Flow.TRANSFORMED if isinstance(order.parent, exp.WithinGroup) else Flow.NONE


def _exact(to: object) -> bool:
    return (
        isinstance(to, exp.DataType)
        and to.this in EXACT_TYPES
        and not to.expressions
        and not to.args.get("nested")
    )


def _expected_name(projection: exp.Expr, index: int) -> str | None:
    """The name PostgreSQL gives a qualified projection, or None where PostgreSQL makes
    one up (?column?, max, case and the like) and the qualifier names it differently."""
    if not isinstance(projection, exp.Alias):
        return None
    name = projection.alias
    inner = projection.this
    while isinstance(inner, exp.Cast | exp.Paren):
        inner = inner.this
    if isinstance(inner, exp.Column) and inner.name == name:
        return name  # PostgreSQL's name for a column, or the same name given to it
    if name in {f"_col_{index}", projection.this.output_name}:
        return None  # possibly the qualifier's own name for it
    return name


def _as_key(value: object) -> int | None:
    """`value` as a patient key: a whole number from 1 to the bigint maximum."""
    key = _whole_number(value)
    return key if key is not None and 1 <= key <= MAX_KEY else None


def _whole_number(value: object) -> int | None:
    """An integer, a whole decimal or float, or a string of ASCII digits, as an int."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, Decimal):
        whole = (
            value.is_finite()
            and value == value.to_integral_value()
            and value.adjusted() < MAX_KEY_DIGITS
        )
        return int(value) if whole else None
    if isinstance(value, float):
        return int(value) if value.is_integer() and abs(value) <= MAX_KEY else None
    if isinstance(value, str):
        digits = value.strip()
        whole = digits.isascii() and digits.isdigit() and len(digits) <= MAX_KEY_DIGITS
        return int(digits) if whole else None
    return None
