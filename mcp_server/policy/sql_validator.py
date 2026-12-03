"""SQL validation, control 3 (POLICY.md section 7).

Every query is parsed with sqlglot's PostgreSQL dialect and checked, and the database
runs the SQL regenerated from the checked tree, never the submitted text. In order:

1. size and characters (no NUL, no lone surrogate), then exactly one statement whose
   root is a SELECT or a set operation of selects, with no clause after a parenthesized
   query (sqlglot would drop it);
2. nothing anywhere in the tree that writes, selects into a table, locks rows, recurses
   or takes query parameters, and no construct whose rewrite would change its meaning
   (0x1F hexadecimal, FETCH ... WITH TIES);
3. names, words and type sizes that sqlglot writes back as their raw text: every
   unquoted name a plain identifier, every keyword-like word one plain word, every type
   size a whole number (a string written where PostgreSQL wants a name would otherwise
   come back as SQL);
4. functions by sqlglot expression class, never schema-qualified (a name is read only
   for functions sqlglot does not model, and none of those is allowed), and no
   OPERATOR(...) syntax;
5. casts only to plain types, and no 'now'/'today' strings in any string form, which
   PostgreSQL turns into the real date;
6. value-building functions with a constant length of at most 1,000, never nested, at
   most one of repeat, replace and string_agg in the whole statement (so none can
   multiply another through a CTE, subquery or LATERAL), repeat only of a constant
   string, and replace only with constant strings that grow it at most tenfold;
7. tables resolved the way PostgreSQL resolves them: unquoted names fold to lower case,
   a CTE shadows a table only where PostgreSQL makes it visible, every other table must
   be on the role's allowlist in the role's own schema, and only a subquery can follow
   LATERAL (a function there would stand in for a table);
8. every column resolved against the role's reviewed manifest, and no bare name standing
   for a whole row of a FROM item. sqlglot's qualifier runs on a copy, with VALUES
   columns named column1, column2 ... as PostgreSQL names them, so the executed SQL
   keeps the caller's column names.

Finally the SQL to execute is validated again and must come back unchanged: whatever
sqlglot wrote, it holds nothing the checks did not see.

Rewrites, each reported back: today becomes the dataset's reference date, every real
table is qualified with the role's schema, and the top-level row limit is at most
max_rows + 1, so the executor can return max_rows rows and tell whether more exist.
"""

from __future__ import annotations

import datetime as dt
import functools
import re
import weakref
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TypeGuard

import sqlglot
from sqlglot import exp
from sqlglot.errors import OptimizeError, SqlglotError
from sqlglot.optimizer.qualify import qualify

from mcp_server.metrics import load_metrics
from mcp_server.policy.role_columns import RoleManifest, load_role_columns
from mcp_server.policy.roles import Role

DIALECT = "postgres"
MAX_VALUE_LENGTH = 1000

REJECTION_CODES = frozenset(
    {
        "too_long",
        "empty",
        "parse_error",
        "multiple_statements",
        "not_a_select",
        "write_not_allowed",
        "select_into",
        "locking_clause",
        "recursive_cte",
        "system_catalog",
        "schema_not_allowed",
        "table_not_allowed",
        "column_not_found",
        "function_not_allowed",
        "cast_not_allowed",
        "value_too_large",
        "unsupported",
    }
)

# Checked by exact class, so a subclass sqlglot adds later is not allowed by accident.
ALLOWED_FUNCTIONS: frozenset[type[exp.Func]] = frozenset(
    {
        # structure that sqlglot models as functions
        exp.And,
        exp.Or,
        exp.Case,
        exp.If,
        exp.Cast,
        exp.Collate,
        exp.Exists,
        # aggregates
        exp.Count,
        exp.Sum,
        exp.Avg,
        exp.Min,
        exp.Max,
        exp.Stddev,
        exp.StddevSamp,
        exp.StddevPop,
        exp.Variance,
        exp.VariancePop,
        exp.Corr,
        exp.PercentileCont,
        exp.PercentileDisc,
        exp.Mode,
        exp.GroupConcat,
        exp.LogicalAnd,
        exp.LogicalOr,
        exp.Grouping,
        # window functions
        exp.RowNumber,
        exp.Rank,
        exp.DenseRank,
        exp.PercentRank,
        exp.CumeDist,
        exp.Ntile,
        exp.Lag,
        exp.Lead,
        exp.FirstValue,
        exp.LastValue,
        exp.NthValue,
        # math
        exp.Abs,
        exp.Ceil,
        exp.Floor,
        exp.Round,
        exp.Trunc,
        exp.Sqrt,
        exp.Pow,
        exp.Ln,
        exp.Log,
        exp.Exp,
        exp.Sign,
        exp.Greatest,
        exp.Least,
        exp.WidthBucket,
        # conditional
        exp.Coalesce,
        exp.Nullif,
        # text
        exp.Lower,
        exp.Upper,
        exp.Length,
        exp.Substring,
        exp.Trim,
        exp.Concat,
        exp.ConcatWs,
        exp.Replace,
        exp.Translate,
        exp.Left,
        exp.Right,
        exp.SplitPart,
        exp.StrPosition,
        exp.Initcap,
        exp.RegexpLike,
        exp.RegexpILike,
        exp.Repeat,
        exp.Pad,
        # dates
        exp.Extract,
        exp.TimestampTrunc,
        exp.DateTrunc,
        exp.TimeToStr,
        exp.StrToDate,
        exp.DateFromParts,
    }
)
# Functions sqlglot does not model, by lower-case name. Deliberately empty: every
# function the agent needs is modeled, and a name alone is easy to spoof.
ALLOWED_UNMODELED: frozenset[str] = frozenset()

ALLOWED_TYPES: frozenset[exp.DType] = frozenset(
    {
        exp.DataType.Type.SMALLINT,
        exp.DataType.Type.INT,
        exp.DataType.Type.BIGINT,
        exp.DataType.Type.DECIMAL,
        exp.DataType.Type.FLOAT,
        exp.DataType.Type.DOUBLE,
        exp.DataType.Type.TEXT,
        exp.DataType.Type.VARCHAR,
        exp.DataType.Type.BOOLEAN,
        exp.DataType.Type.DATE,
        exp.DataType.Type.TIMESTAMP,
        exp.DataType.Type.TIMESTAMPTZ,
        exp.DataType.Type.INTERVAL,
    }
)
# Strings PostgreSQL reads as the real current date when cast to a date or timestamp,
# alone or followed by a time ('today 12:00').
RELATIVE_DATE_STRINGS = frozenset({"now", "today", "tomorrow", "yesterday"})
_RELATIVE_DATE = re.compile(
    rf"\s*(?:{'|'.join(sorted(RELATIVE_DATE_STRINGS))})(?![a-z])", re.IGNORECASE
)
# String constants other than plain '...' (E'...', N'...', U&'...', $$...$$).
STRING_FORMS: tuple[type[exp.Expr], ...] = (
    exp.ByteString,
    exp.National,
    exp.UnicodeString,
    exp.RawString,
)
# What sqlglot writes back as raw text must look like this: a plain unquoted name, and
# one plain word for a keyword-like argument such as an EXTRACT field.
_PLAIN_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")
_PLAIN_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

WRITES: tuple[type[exp.Expr], ...] = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Merge,
    exp.Create,
    exp.Drop,
    exp.Alter,
    exp.TruncateTable,
    exp.Copy,
)
COMMANDS: tuple[type[exp.Expr], ...] = (
    exp.Command,
    exp.Set,
    exp.Transaction,
    exp.Commit,
    exp.Rollback,
    exp.Grant,
    exp.Analyze,
    exp.Describe,
    exp.Use,
)
# Functions whose output can be far larger than their input. They may not be nested in
# one another, or a few levels of 1,000x growth would build gigabyte values.
AMPLIFIERS: tuple[type[exp.Func], ...] = (exp.Repeat, exp.Pad, exp.Replace, exp.GroupConcat)
# Of those, the ones whose output grows with their input; lpad and rpad return exactly
# their constant length. One statement may hold one of them, so no column of a CTE,
# subquery or LATERAL item can carry one's output into another.
MULTIPLIERS: tuple[type[exp.Func], ...] = (exp.Repeat, exp.Replace, exp.GroupConcat)
MAX_REPLACEMENT_GROWTH = 10  # replace's new text may be this long, or as long as the old
SYSTEM_SCHEMAS = frozenset({"pg_catalog", "information_schema"})

_ISSUED = object()


class QueryRejectedError(Exception):
    """The query breaks the policy; `code` is one of REJECTION_CODES."""

    def __init__(self, code: str, detail: str) -> None:
        if code not in REJECTION_CODES:
            raise ValueError(f"unknown rejection code {code}")
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


@dataclass(frozen=True, eq=False)
class ValidatedQuery:
    """A query that passed validation, with the SQL to execute. Only the validator can
    create one, and it records each one it returns (`issued`), so a copy or a
    dataclasses.replace() of one, which keeps the issuer but can change the SQL, is not
    a query the executor runs. Equality is identity, for the same reason."""

    sql: str
    role: Role
    submitted: str
    tables: frozenset[str]
    rewrites: tuple[str, ...]
    row_limit: int
    issuer: object = field(repr=False, kw_only=True)

    def __post_init__(self) -> None:
        if self.issuer is not _ISSUED:
            raise TypeError("a ValidatedQuery is created only by SqlValidator.validate")


_ISSUED_QUERIES: weakref.WeakSet[ValidatedQuery] = weakref.WeakSet()


def issued(query: object) -> bool:
    """Whether `query` is one the validator itself returned."""
    return isinstance(query, ValidatedQuery) and query in _ISSUED_QUERIES


def _is_string(node: object) -> TypeGuard[exp.Expr]:
    """Whether `node` is a string constant in any of PostgreSQL's forms."""
    return (isinstance(node, exp.Literal) and node.is_string) or isinstance(node, STRING_FORMS)


def _fold(identifier: exp.Expr | None) -> str:
    """An identifier's name as PostgreSQL resolves it: unquoted names fold to lower
    case (ASCII letters only, as PostgreSQL does), quoted names are kept exactly."""
    if not isinstance(identifier, exp.Identifier):
        return "" if identifier is None else identifier.name
    name: str = identifier.this
    if identifier.quoted:
        return name
    return "".join(c.lower() if "A" <= c <= "Z" else c for c in name)


def _int_literal(node: exp.Expr | None) -> int | None:
    if isinstance(node, exp.Literal) and not node.is_string and node.this.isdigit():
        return int(node.this)
    return None


def _ctes(with_: exp.Expr | None, before: exp.Expr | None = None) -> dict[str, exp.CTE]:
    """CTEs a WITH clause makes visible, by name: all of them, or only those defined
    before `before` (a non-recursive CTE sees only earlier siblings)."""
    if not isinstance(with_, exp.With):
        return {}
    found: dict[str, exp.CTE] = {}
    for cte in with_.expressions:
        if cte is before:
            break
        found.setdefault(_fold(cte.args["alias"].this), cte)
    return found


def _leftmost_select(node: exp.Expr) -> exp.Expr:
    while isinstance(node, exp.SetOperation):
        node = node.left
    return node


def _visible_ctes(table: exp.Table) -> dict[str, exp.CTE]:
    """CTEs visible where `table` appears, by name, following PostgreSQL's scoping: an
    inner WITH hides an outer CTE of the same name."""
    visible: dict[str, exp.CTE] = {}
    node: exp.Expr = table
    while node.parent is not None:
        parent = node.parent
        found: dict[str, exp.CTE] = {}
        if isinstance(parent, exp.With):
            found = _ctes(parent, before=node)
        elif parent.args.get("with_") is not None and parent.args["with_"] is not node:
            found = _ctes(parent.args["with_"])
        if isinstance(parent, exp.SetOperation) and node is parent.args.get("expression"):
            # sqlglot hangs `WITH ... SELECT ... UNION SELECT ...` on the leftmost select,
            # but PostgreSQL scopes it over the whole set operation. A WITH inside
            # parentheses on the left stays inside them, and parses as a Subquery.
            leftmost = _leftmost_select(parent)
            if isinstance(leftmost, exp.Select):
                found = {**_ctes(leftmost.args.get("with_")), **found}
        for name, cte in found.items():
            visible.setdefault(name, cte)
        node = parent
    return visible


class SqlValidator:
    """Validates SQL for one role at a time against the reviewed column manifests."""

    def __init__(
        self,
        manifests: Mapping[Role, RoleManifest],
        reference_date: dt.date,
        *,
        max_rows: int = 1000,
        max_length: int = 20_000,
    ) -> None:
        self.manifests = manifests
        self.reference_date = reference_date
        self.max_rows = max_rows
        self.max_length = max_length

    # -- entry point ------------------------------------------------------------------

    def validate(self, sql: str, role: Role) -> ValidatedQuery:
        """Check `sql` for `role` and return the SQL to execute, or raise
        QueryRejectedError with a reason code."""
        executed, tables, rewrites, row_limit = self._checked(sql, role)
        # The backstop behind every check: the SQL to execute must itself pass and come
        # back unchanged, so it holds nothing the checks did not see, whatever sqlglot
        # wrote back as raw text.
        try:
            again = self._checked(executed, role)[0]
        except (QueryRejectedError, SqlglotError):
            again = None
        if again != executed:
            raise QueryRejectedError(
                "unsupported",
                "the query could not be rewritten safely; write names plainly or in double "
                "quotes, and keywords as plain words",
            )
        query = ValidatedQuery(
            sql=executed,
            role=role,
            submitted=sql,
            tables=frozenset(tables),
            rewrites=tuple(dict.fromkeys(rewrites)),
            row_limit=row_limit,
            issuer=_ISSUED,
        )
        _ISSUED_QUERIES.add(query)
        return query

    def _checked(self, sql: str, role: Role) -> tuple[str, set[str], list[str], int]:
        """Run every check and rewrite; return the SQL to execute, the role's tables it
        reads, the rewrites and the top-level row limit."""
        manifest = self.manifests[role]
        rewrites: list[str] = []
        try:
            root = self._parse(sql)
            self._check_statements(root)
            self._check_names(root)
            self._rewrite_today(root, rewrites)
            self._check_functions(root)
            self._check_casts(root)
            self._check_value_builders(root)
            tables = self._resolve_tables(root, manifest)
            self._check_columns(root, manifest)
            row_limit = self._limit_rows(root, rewrites)
            executed = root.sql(dialect=DIALECT, comments=False)
        except RecursionError:
            raise QueryRejectedError("parse_error", "the query nests too deeply") from None
        return executed, tables, rewrites, row_limit

    # -- 1. shape ---------------------------------------------------------------------

    def _parse(self, sql: str) -> exp.Expr:
        if len(sql) > self.max_length:
            raise QueryRejectedError(
                "too_long",
                f"the query has {len(sql):,} characters; the limit is {self.max_length:,}",
            )
        if "\x00" in sql:
            raise QueryRejectedError("parse_error", "the query contains a NUL character")
        try:
            sql.encode()
        except UnicodeEncodeError:
            raise QueryRejectedError(
                "parse_error", "the query contains a lone surrogate, which is not text"
            ) from None
        try:
            statements = [s for s in sqlglot.parse(sql, read=DIALECT) if s is not None]
        except SqlglotError as error:
            first = str(error).splitlines()[0] if str(error) else type(error).__name__
            raise QueryRejectedError(
                "parse_error", f"the query does not parse as PostgreSQL: {first}"
            ) from None
        if not statements:
            raise QueryRejectedError("empty", "the query is empty")
        if len(statements) > 1 or isinstance(statements[0], exp.Block):
            raise QueryRejectedError(
                "multiple_statements", "send exactly one statement; this text holds several"
            )
        root = statements[0]
        while isinstance(root, exp.Subquery) and not root.alias:  # a parenthesized query
            if any(value for key, value in root.args.items() if key != "this"):
                raise QueryRejectedError(
                    "unsupported",
                    "ORDER BY, LIMIT, OFFSET or FETCH after a parenthesized query is not "
                    "supported; move it inside the parentheses or drop them",
                )
            root = root.this
        if not isinstance(root, exp.Select | exp.SetOperation):
            kind = type(root).__name__.upper()
            raise QueryRejectedError("not_a_select", f"only SELECT is allowed, not {kind}")
        root.parent = None
        return root

    # -- 2. read only -----------------------------------------------------------------

    @staticmethod
    def _check_statements(root: exp.Expr) -> None:
        for node in root.walk():
            if isinstance(node, WRITES):
                raise QueryRejectedError(
                    "write_not_allowed",
                    f"the query contains {type(node).__name__.upper()}; only reads are allowed",
                )
            if isinstance(node, COMMANDS):
                raise QueryRejectedError(
                    "unsupported", f"{type(node).__name__.upper()} cannot appear in a query"
                )
            if isinstance(node, exp.Into):
                raise QueryRejectedError(
                    "select_into", "SELECT ... INTO creates a table; remove INTO"
                )
            if isinstance(node, exp.Lock):
                raise QueryRejectedError(
                    "locking_clause", "FOR UPDATE and FOR SHARE lock rows; remove the clause"
                )
            if isinstance(node, exp.With) and node.args.get("recursive"):
                raise QueryRejectedError("recursive_cte", "WITH RECURSIVE is not allowed")
            if isinstance(node, exp.Placeholder | exp.Parameter | exp.SessionParameter):
                raise QueryRejectedError(
                    "unsupported",
                    "query parameters such as $1, %s or :name are not supported; write the "
                    "value into the query",
                )
            # sqlglot writes 0x1F back as x'1F', a bit string in PostgreSQL
            if isinstance(node, exp.HexString):
                raise QueryRejectedError(
                    "unsupported", "hexadecimal constants are not supported; write the number"
                )
            # the row limit becomes a plain LIMIT, which has no ties or percentages
            if isinstance(node, exp.LimitOptions) and (
                node.args.get("with_ties") or node.args.get("percent")
            ):
                raise QueryRejectedError(
                    "unsupported", "FETCH ... WITH TIES and PERCENT are not supported; use LIMIT"
                )

    # -- 3. raw text ------------------------------------------------------------------

    @staticmethod
    def _check_names(root: exp.Expr) -> None:
        """sqlglot writes an unquoted name, a keyword-like word and a type size back as
        their raw text, and it makes an unquoted name of a string written where
        PostgreSQL wants a name ($$...$$, E'...', N'...', U&'...'), and a word of a
        quoted name written where it wants a keyword. So each must be plain."""
        for node in root.walk():
            if isinstance(node, exp.Identifier) and not node.quoted:
                if not _PLAIN_NAME.fullmatch(node.this):
                    raise QueryRejectedError(
                        "parse_error",
                        "a name is written as a string ($$...$$, E'...', N'...' or U&'...'), "
                        "which PostgreSQL does not accept; write it plainly or in double quotes",
                    )
            elif isinstance(node, exp.Var):
                if not _PLAIN_WORD.fullmatch(node.this):
                    raise QueryRejectedError(
                        "unsupported",
                        "a keyword such as a date part must be one plain word, like year",
                    )
            elif isinstance(node, exp.DataTypeParam) and (
                _int_literal(node.this) is None or node.args.get("expression") is not None
            ):
                raise QueryRejectedError(
                    "cast_not_allowed",
                    "a type's size must be a whole number, as in varchar(20) or numeric(10, 2)",
                )

    # -- rewrites: today --------------------------------------------------------------

    def _rewrite_today(self, root: exp.Expr, rewrites: list[str]) -> None:
        day = self.reference_date.isoformat()
        replacements: dict[type[exp.Expr], tuple[str, str, str]] = {
            exp.CurrentDate: (day, "DATE", "CURRENT_DATE"),
            exp.CurrentTimestamp: (f"{day} 00:00:00+00:00", "TIMESTAMPTZ", "NOW()"),
            exp.Localtimestamp: (f"{day} 00:00:00", "TIMESTAMP", "LOCALTIMESTAMP"),
        }
        for node in list(root.walk()):
            replacement = replacements.get(type(node))
            if replacement is None:
                continue
            value, to, label = replacement
            node.replace(exp.cast(exp.Literal.string(value), to))
            rewrites.append(f"{label} became the dataset's reference date, {day}")

    # -- 4. functions -----------------------------------------------------------------

    @staticmethod
    def _check_functions(root: exp.Expr) -> None:
        for node in root.walk():
            if isinstance(node, exp.Dot) and isinstance(node.expression, exp.Func):
                raise QueryRejectedError(
                    "function_not_allowed",
                    f"schema-qualified function calls such as {node.sql(DIALECT)[:60]} are "
                    "not allowed",
                )
            if isinstance(node, exp.Operator):
                raise QueryRejectedError(
                    "function_not_allowed",
                    "OPERATOR(...) names an operator's schema; write the operator itself",
                )
            if not isinstance(node, exp.Func):
                continue
            if isinstance(node, exp.Anonymous | exp.AnonymousAggFunc):
                name = node.name.lower()
                if name not in ALLOWED_UNMODELED:
                    raise QueryRejectedError(
                        "function_not_allowed", f"{name}() is not on the function allowlist"
                    )
            elif type(node) not in ALLOWED_FUNCTIONS:
                raise QueryRejectedError(
                    "function_not_allowed",
                    f"{node.sql_name().lower()} is not on the function allowlist",
                )

    # -- 5. casts ---------------------------------------------------------------------

    @staticmethod
    def _check_casts(root: exp.Expr) -> None:
        for node in root.walk():
            if isinstance(node, exp.DataType) and (
                node.this not in ALLOWED_TYPES or node.args.get("nested")
            ):
                raise QueryRejectedError(
                    "cast_not_allowed",
                    f"casting to {node.sql(DIALECT)} is not allowed; use integer, numeric, "
                    "real, double precision, text, varchar, boolean, date, timestamp or "
                    "interval",
                )
            if _is_string(node) and _RELATIVE_DATE.match(node.name):
                raise QueryRejectedError(
                    "cast_not_allowed",
                    f"'{node.name[:40]}' is the real date in PostgreSQL; use CURRENT_DATE, "
                    "which means the dataset's reference date",
                )

    # -- 6. value builders ------------------------------------------------------------

    @staticmethod
    def _check_value_builders(root: exp.Expr) -> None:
        multipliers = 0
        for node in root.find_all(*AMPLIFIERS):
            length = {exp.Repeat: "times", exp.Pad: "expression"}.get(type(node))
            if length is not None:
                value = _int_literal(node.args.get(length))
                if value is None or value > MAX_VALUE_LENGTH:
                    raise QueryRejectedError(
                        "value_too_large",
                        f"{node.sql_name().lower()} needs a constant length of at most "
                        f"{MAX_VALUE_LENGTH:,}",
                    )
            for inner in node.find_all(*AMPLIFIERS):
                if inner is not node:
                    raise QueryRejectedError(
                        "value_too_large",
                        "repeat, lpad, rpad, replace and string_agg cannot be nested in one "
                        "another",
                    )
            if isinstance(node, exp.Repeat) and not _is_string(node.this):
                raise QueryRejectedError(
                    "value_too_large", "repeat takes a constant string, such as repeat('*', 10)"
                )
            if isinstance(node, exp.Replace):
                old, new = node.args.get("expression"), node.args.get("replacement")
                if not (_is_string(old) and _is_string(new)) or len(new.name) > max(
                    len(old.name), MAX_REPLACEMENT_GROWTH
                ):
                    raise QueryRejectedError(
                        "value_too_large",
                        "replace takes constant strings, and the new text may be at most "
                        f"{MAX_REPLACEMENT_GROWTH} characters or as long as the old",
                    )
            multipliers += isinstance(node, MULTIPLIERS)
        if multipliers > 1:
            raise QueryRejectedError(
                "value_too_large",
                "a query can use one of repeat, replace and string_agg, so that none of them "
                "builds on another through a CTE or subquery",
            )

    # -- 7. tables --------------------------------------------------------------------

    @staticmethod
    def _resolve_tables(root: exp.Expr, manifest: RoleManifest) -> set[str]:
        schema, allowed = manifest.schema_name, set(manifest.relations)
        available = ", ".join(sorted(allowed)) or "none yet"
        for lateral in root.find_all(exp.Lateral):
            if not isinstance(lateral.this, exp.Subquery):
                raise QueryRejectedError(
                    "table_not_allowed",
                    "only your tables and views can appear in FROM; LATERAL takes a subquery",
                )
        tables: set[str] = set()
        for table in list(root.find_all(exp.Table)):
            if not isinstance(table.this, exp.Identifier):
                raise QueryRejectedError(
                    "table_not_allowed", "only your tables and views can appear in FROM"
                )
            name, db = _fold(table.this), _fold(table.args.get("db"))
            label = f"{db}.{name}" if db else name
            if table.args.get("catalog") is not None:
                raise QueryRejectedError(
                    "schema_not_allowed", "database-qualified names are not allowed"
                )
            if db in SYSTEM_SCHEMAS or db.startswith("pg_"):
                raise QueryRejectedError(
                    "system_catalog",
                    f"{label} is a system catalog; describe_schema lists your tables",
                )
            if db and db != schema:
                raise QueryRejectedError(
                    "schema_not_allowed", f"{label} is outside your schema, {schema}"
                )
            if not db and name in _visible_ctes(table):
                continue  # a CTE reference
            if name not in allowed:
                raise QueryRejectedError(
                    "table_not_allowed", f"{name} is not one of your tables: {available}"
                )
            table.set("this", exp.to_identifier(name))
            table.set("db", exp.to_identifier(schema))
            tables.add(name)
        return tables

    # -- 8. columns -------------------------------------------------------------------

    @staticmethod
    def _check_columns(root: exp.Expr, manifest: RoleManifest) -> None:
        # sqlglot refuses a schema entry with no tables, as sales has until its cube is
        # built; with no tables allowed, a query that got this far names none
        types = manifest.column_types()
        mapping: dict[str, object] = {manifest.schema_name: types} if types else {}
        try:
            qualified = qualify(
                name_values_columns(root.copy()),
                schema=mapping,
                db=manifest.schema_name,
                dialect=DIALECT,
                validate_qualify_columns=True,
            )
        except OptimizeError as error:
            raise QueryRejectedError("column_not_found", _column_detail(str(error))) from None
        except (SqlglotError, KeyError, ValueError, AttributeError) as error:
            raise QueryRejectedError(
                "unsupported", f"the query's columns could not be checked: {error}"
            ) from None
        # sqlglot marks the bare names it reads as whole rows, including GROUP BY names
        # that PostgreSQL reads as output columns, so those are let through here
        whole_row = next(
            (
                node.name
                for node in qualified.find_all(exp.TableColumn)
                if not _is_output_name(node, _fold(node.this))
            ),
            None,
        ) or _RowReferences(manifest).first(root)
        if whole_row:
            raise QueryRejectedError(
                "column_not_found",
                f"{whole_row} names a table, not a column (a whole-row reference); name the "
                "columns you need",
            )

    # -- rewrites: row limit ----------------------------------------------------------

    def _limit_rows(self, root: exp.Expr, rewrites: list[str]) -> int:
        limit = root.args.get("limit")  # sqlglot keeps FETCH FIRST in the same slot
        if isinstance(limit, exp.Fetch):
            requested = _int_literal(limit.args.get("count"))
            note = "FETCH FIRST became LIMIT"
        elif isinstance(limit, exp.Limit):
            requested = _int_literal(limit.expression)
            note = f"LIMIT {limit.expression.sql(DIALECT)}" if limit.expression else "LIMIT"
        else:
            requested, note = None, "no LIMIT"
        if requested is not None and requested <= self.max_rows:
            if isinstance(limit, exp.Fetch):
                rewrites.append(f"{note} {requested}")
            row_limit = requested
        else:
            row_limit = self.max_rows + 1
            rewrites.append(
                f"{note} became LIMIT {row_limit}: at most {self.max_rows:,} rows are "
                "returned, and one row more only shows that the result was cut"
            )
        root.set("limit", exp.Limit(expression=exp.Literal.number(row_limit)))
        return row_limit


def _from_items(select: exp.Select) -> list[exp.Expr]:
    """A select's FROM items, with parenthesized join trees flattened."""
    from_ = select.args.get("from_")
    items = [from_.this] if from_ is not None else []
    items += [join.this for join in select.args.get("joins") or []]
    return [leaf for item in items for leaf in _join_leaves(item)]


def _join_leaves(item: exp.Expr) -> list[exp.Expr]:
    # `(a JOIN b ON ...)` parses as a subquery around a table that carries the joins
    if isinstance(item, exp.Subquery) and not item.alias and isinstance(item.this, exp.Table):
        item = item.this
    leaves = [item]
    if isinstance(item, exp.Table):
        for join in item.args.get("joins") or []:
            leaves += _join_leaves(join.this)
    return leaves


def _item_alias(item: exp.Expr) -> str:
    """The name a FROM item goes by: its alias, or a table's own name."""
    alias = item.args.get("alias")
    if isinstance(alias, exp.TableAlias) and alias.this is not None:
        return _fold(alias.this)
    return _fold(item.this) if isinstance(item, exp.Table) else ""


def _renamed(node: exp.Expr) -> set[str]:
    """Column names given in an alias, as in `AS t(a, b)` or `WITH t(a, b)`."""
    alias = node.args.get("alias")
    return {_fold(c) for c in alias.columns} if isinstance(alias, exp.TableAlias) else set()


def _first_select(query: exp.Expr) -> exp.Expr:
    """The select that names a query's columns; a set operation takes its first one's."""
    while isinstance(query, exp.Subquery | exp.SetOperation):
        query = query.this if isinstance(query, exp.Subquery) else query.left
    return query


def _projection_name(projection: exp.Expr) -> str:
    """The name PostgreSQL gives a select-list item, or "" where it makes one up (such
    as ?column? or count), which sqlglot's qualifier does not resolve either."""
    if isinstance(projection, exp.Alias):
        return _fold(projection.args.get("alias"))
    while isinstance(projection, exp.Cast | exp.Paren):
        projection = projection.this
    return _fold(projection.this) if isinstance(projection, exp.Column) else ""


def _is_output_name(node: exp.Expr, name: str) -> bool:
    """Whether `node` is a whole ORDER BY, GROUP BY or DISTINCT ON item naming an output
    column, which PostgreSQL then reads as that column (in GROUP BY, unless a FROM item
    has a column of the name, which is not a whole row either)."""
    holder = node.parent
    if isinstance(holder, exp.Ordered) or (
        isinstance(holder, exp.Tuple) and holder.arg_key == "on"
    ):
        holder = holder.parent
    if not isinstance(holder, exp.Order | exp.Group | exp.Distinct):
        return False
    query = holder.parent
    if not isinstance(query, exp.Query) or holder.arg_key not in {"order", "group", "distinct"}:
        return False
    select = _first_select(query)
    return isinstance(select, exp.Select) and name in {
        _projection_name(projection) for projection in select.expressions
    }


class _RowReferences:
    """Finds bare names that PostgreSQL reads as the whole row of a FROM item.

    PostgreSQL resolves a bare name to a column of a visible FROM item first, at this
    query level or any outer one, and only failing that to a FROM item, meaning its whole
    row. sqlglot's qualifier misses some of these (inside a LATERAL subquery it resolves
    the name to the subquery itself), so this reads the original tree. Every FROM item of
    an enclosing select counts as visible except the subquery the name sits in and, for
    a CTE body, its own query's FROM. Counting extra columns can only let a name through,
    never reject a valid one; the executor refuses whole-row results as a backstop.
    """

    def __init__(self, manifest: RoleManifest) -> None:
        self.manifest = manifest
        self._columns: dict[int, frozenset[str] | None] = {}

    def first(self, root: exp.Expr) -> str | None:
        """The first bare name in `root` that is a whole-row reference, if any."""
        aliases = {
            _item_alias(item)
            for select in root.find_all(exp.Select)
            for item in _from_items(select)
        }
        for column in root.find_all(exp.Column):
            if column.table or not isinstance(column.this, exp.Identifier):
                continue
            name = _fold(column.this)
            if name in aliases and not _is_output_name(column, name) and self._is_row(column, name):
                return name
        return None

    def _is_row(self, column: exp.Column, name: str) -> bool:
        aliases: set[str] = set()
        path: list[exp.Expr] = [column]
        while (parent := path[-1].parent) is not None:
            if isinstance(parent, exp.Select) and path[-1].arg_key != "with_":
                for item in _from_items(parent):
                    if not isinstance(item, exp.Table) and any(item is step for step in path):
                        continue  # a subquery in FROM cannot see itself
                    columns = self.columns(item)
                    if columns is None or name in columns:
                        return False  # (maybe) a column, which PostgreSQL prefers
                    aliases.add(_item_alias(item))
            path.append(parent)
        return name in aliases

    def columns(self, item: exp.Expr) -> frozenset[str] | None:
        """The column names a FROM item exposes, or None when they cannot be known here."""
        key = id(item)
        if key not in self._columns:
            self._columns[key] = self._exposed(item)
        return self._columns[key]

    def _exposed(self, item: exp.Expr) -> frozenset[str] | None:
        renamed = _renamed(item)  # renaming keeps the old names too: only ever more
        if isinstance(item, exp.Table) and item.args.get("db") is not None:
            relation = self.manifest.relations.get(_fold(item.this))
            return None if relation is None else frozenset(renamed | set(relation.columns))
        if isinstance(item, exp.Table):
            cte = _visible_ctes(item).get(_fold(item.this))
            body = None if cte is None else self.outputs(cte.this)
            return (
                None if cte is None or body is None else frozenset(renamed | _renamed(cte) | body)
            )
        if isinstance(item, exp.Subquery | exp.Lateral):
            body = self.outputs(item.this)
            return None if body is None else frozenset(renamed | body)
        if isinstance(item, exp.Values) and item.expressions:
            first = item.expressions[0]
            width = len(first.expressions) if isinstance(first, exp.Tuple) else 1
            return frozenset(renamed | {f"column{n}" for n in range(1, width + 1)})
        return None

    def outputs(self, query: exp.Expr) -> frozenset[str] | None:
        """The column names a query produces, or None when they cannot be known here."""
        select = _first_select(query)
        if not isinstance(select, exp.Select):
            return None
        names: set[str] = set()
        for projection in select.expressions:
            if isinstance(projection, exp.Star):
                sources = _from_items(select)
            elif isinstance(projection, exp.Column) and isinstance(projection.this, exp.Star):
                table = _fold(projection.args.get("table"))
                sources = [item for item in _from_items(select) if _item_alias(item) == table]
            else:
                names.add(_projection_name(projection))
                continue
            for source in sources:
                exposed = self.columns(source)
                if exposed is None:
                    return None
                names |= exposed
        return frozenset(names - {""})


def _column_detail(message: str) -> str:
    detail = message.split(". Line:", maxsplit=1)[0]
    for word in ("user", "current_role", "system_user"):
        if f"'{word}'" in detail:
            return f"{detail}; {word} is a PostgreSQL function and is not allowed"
    return detail


def name_values_columns(tree: exp.Expr) -> exp.Expr:
    """Give every VALUES list without column names the names PostgreSQL gives its
    columns, column1, column2 and so on; sqlglot's qualifier would call them _col_0 and
    so on. For a copy of the tree that is qualified, never for the SQL that runs."""
    for values in list(tree.find_all(exp.Values)):
        rows = values.expressions
        width = len(rows[0].expressions) if rows and isinstance(rows[0], exp.Tuple) else 1
        names = [exp.to_identifier(f"column{n}") for n in range(1, width + 1)]
        owner: exp.Expr = values
        if isinstance(values.parent, exp.CTE) and not values.args.get("alias"):
            owner = values.parent  # WITH v AS (VALUES ...): the CTE's columns
        alias = owner.args.get("alias")
        if isinstance(alias, exp.TableAlias):
            if not alias.columns:
                alias.set("columns", names)
        else:
            owner.set("alias", exp.TableAlias(this=exp.to_identifier("_values"), columns=names))
    return tree


@functools.cache
def default_validator() -> SqlValidator:
    """The validator the server uses: the reviewed manifest, and the metrics period's
    end as the reference date (a unit test ties that to the Synthea lock)."""
    return SqlValidator(load_role_columns(), load_metrics().period.end)
