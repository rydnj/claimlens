"""The result comparator (docs/EVALUATION.md section 3).

SPEC.md's execution accuracy: the final query's result matches the gold result,
order-insensitive, numbers within 0.5%. These rules were fixed before any paid run:

1. A result fails outright when there is none, when the server cut it at its row cap,
   when the API's table holds fewer rows than the result, or when the row count differs.
2. Every cell is read as a canonical value: NULL; the suppression text as its own
   value; a boolean; a number as a Decimal (JSON numbers, numeric text, and text such
   as `$1,234.50`, `1,234,567` or `12.5%`); a date (a timestamp at midnight is its
   date); or text, NFKC-folded, trimmed, with runs of spaces made one and case folded,
   and day and month names or abbreviations written out in full.
3. Column names never matter. Each gold column must map to its own agent column, and
   the agent may return extra columns. A column maps as it is, or through one view,
   tried only between columns of different kinds: a year (a 1 January date, or a whole
   number); a month within one year (a first-of-month date, a number from 1 to 12, or a
   month name); a quarter within one year (a quarter's first date, a number from 1 to 4,
   or Q1 to Q4); or a period (a first-of-month date and `2025-03`, a quarter's first
   date and `2025-Q1`). Weekday numbers never stand for names, nor a ratio for a
   percent; a result that would match only as the second is named `ratio_vs_percent`
   for the error analysis, and fails.
4. Rows match as multisets: every gold row needs its own agent row, found by bipartite
   matching rather than greedy pairing.
5. Two numbers match when they differ by at most 0.5% of the gold value, or by at most
   the half units of rounding both queries declare: an outer ROUND(x, k), ROUND(x) or a
   cast to an integer, read with sqlglot. The agent's half unit counts only where it
   rounds to at least one decimal place, or the gold value is whole, so rounding an
   average to a whole number does not buy itself room.

A comparison returns whether it matched, why not, and how it matched (column order,
extra columns, a view, tolerance or rounding), so the README can count each. Why not is
one of: `no_table`, `truncated`, `cut`, `row_count`; `missing_column` when a gold
column has no agent column of its kind; `values` when it has one, but not with its
values (an empty column, all NULL, counts as any kind); `rows` when every column maps
but the rows do not pair; and `ratio_vs_percent`.
"""

from __future__ import annotations

import bisect
import datetime as dt
import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Callable, Hashable, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Literal

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from mcp_server.policy.suppression import SUPPRESSED_TEXT
from mcp_server.tools import Cell

RELATIVE = Decimal("0.005")  # SPEC.md: numbers within 0.5%
MAX_MAPPINGS = 500  # column maps tried before giving up on a result
SMALL_BUCKET = 48  # rows compared pair by pair; a larger bucket is searched by value
MAX_DEPTH = 6  # subqueries and CTEs followed to find a column's rounding

Reason = Literal[
    "match",
    "no_table",
    "truncated",
    "cut",
    "row_count",
    "missing_column",
    "values",
    "rows",
    "ratio_vs_percent",
]
Kind = Literal["num", "date", "datetime", "text", "bool", "empty", "mixed"]


class _Suppressed:
    """The suppression text, as a value of its own."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "SUPPRESSED"


SUPPRESSED = _Suppressed()
type Canon = bool | Decimal | dt.date | str | _Suppressed | None

DAYS = {
    "monday": ("mon",),
    "tuesday": ("tue", "tues"),
    "wednesday": ("wed",),
    "thursday": ("thu", "thur", "thurs"),
    "friday": ("fri",),
    "saturday": ("sat",),
    "sunday": ("sun",),
}
MONTHS = (
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
)
_NAMES: dict[str, str] = {}
for _full, _short in DAYS.items():
    _NAMES.update(dict.fromkeys((_full, *_short), _full))
for _full in MONTHS:
    _NAMES[_full] = _full
    _NAMES[_full[:3]] = _full
_NAMES["sept"] = "september"
MONTH_NUMBER = {name: number for number, name in enumerate(MONTHS, start=1)}

_NUMBER_TEXT = re.compile(
    r"(?P<sign>[-+]?)\$?(?P<inner>[-+]?)"
    r"(?P<whole>\d{1,3}(?:,\d{3})+|\d*)(?P<fraction>\.\d+)?"
    r"(?:[eE](?P<exponent>[-+]?\d+))?(?P<percent>%?)"
)
_DATE_TEXT = re.compile(r"\d{4}-\d{2}-\d{2}")
_YEAR_MONTH = re.compile(r"(\d{4})-(\d{1,2})")
_YEAR_QUARTER = re.compile(r"(\d{4})[- ]?q([1-4])|q([1-4])[- ]?(\d{4})")
_QUARTER = re.compile(r"q([1-4])")
_SPACES = re.compile(r"\s+")


@dataclass(frozen=True)
class Table:
    """A query result: its columns, rows and size, and the SQL that made it (read only
    for the rounding it declares)."""

    columns: tuple[str, ...]
    rows: tuple[tuple[Cell, ...], ...]
    row_count: int
    truncated: bool = False
    sql: str | None = None


@dataclass(frozen=True)
class Comparison:
    """Whether the agent's result matched the gold result; if not, why; if so, how."""

    match: bool
    reason: Reason
    how: tuple[str, ...] = ()


# -- canonical values ------------------------------------------------------------------


def _text_number(text: str) -> Decimal | None:
    found = _NUMBER_TEXT.fullmatch(text.replace(" ", ""))
    if found is None or not (found["whole"] or found["fraction"]):
        return None
    if found["sign"] and found["inner"]:
        return None
    sign = found["sign"] or found["inner"]
    digits = (found["whole"] or "0").replace(",", "") + (found["fraction"] or "")
    exponent = f"e{found['exponent']}" if found["exponent"] else ""
    try:
        value = Decimal(f"{sign}{digits}{exponent}")
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def _text_date(text: str) -> dt.date | None:
    if _DATE_TEXT.fullmatch(text):
        try:
            return dt.date.fromisoformat(text)
        except ValueError:
            return None
    if len(text) >= len("2025-03-01T00") and _DATE_TEXT.match(text) and text[10] in "T ":
        try:
            moment = dt.datetime.fromisoformat(text)
        except ValueError:
            return None
        return moment.date() if moment.time() == dt.time(0) else moment
    return None


def _number(value: Decimal) -> Decimal:
    return Decimal(0) if value == 0 else value


def canonical(value: Cell) -> Canon:  # noqa: PLR0911 - one return per kind of value
    """A cell as it is compared (rule 2)."""
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return _number(Decimal(value))
    if isinstance(value, float):
        try:
            number = Decimal(repr(value))
        except InvalidOperation:
            return repr(value)
        return _number(number) if number.is_finite() else repr(value).casefold()
    stripped = value.strip()
    if stripped == SUPPRESSED_TEXT:
        return SUPPRESSED
    normalized = _SPACES.sub(" ", unicodedata.normalize("NFKC", value)).strip()
    folded = normalized.casefold()
    if folded in ("true", "false"):
        return folded == "true"
    parsed = _text_number(folded)
    if parsed is not None:
        return _number(parsed)
    moment = _text_date(normalized)
    if moment is not None:
        return moment
    return _NAMES.get(folded.removesuffix("."), folded)


def _kind(value: Canon) -> Kind | None:
    if value is None or value is SUPPRESSED:
        return None
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, Decimal):
        return "num"
    if isinstance(value, dt.datetime):
        return "datetime"
    if isinstance(value, dt.date):
        return "date"
    return "text"


@dataclass(frozen=True)
class _Column:
    values: tuple[Canon, ...]
    places: int | None  # the rounding its query declares, in decimal places
    kind: Kind

    @classmethod
    def of(cls, values: Sequence[Canon], places: int | None) -> _Column:
        kinds: set[Kind] = set()
        for value in values:
            found = _kind(value)
            if found is not None:
                kinds.add(found)
        kind: Kind = "empty" if not kinds else (kinds.pop() if len(kinds) == 1 else "mixed")
        return cls(tuple(values), places, kind)


# -- views -----------------------------------------------------------------------------


def _whole(value: Decimal, low: int, high: int) -> int | None:
    if value != value.to_integral_value() or not low <= value <= high:
        return None
    return int(value)


def _one_year(column: _Column) -> bool:
    years = {value.year for value in column.values if isinstance(value, dt.date)}
    return len(years) <= 1


def _year(value: Canon) -> Hashable | None:
    if isinstance(value, dt.datetime):
        return None
    if isinstance(value, dt.date):
        return value.year if (value.month, value.day) == (1, 1) else None
    if isinstance(value, Decimal):
        return _whole(value, 1000, 9999)
    return None


def _month(value: Canon) -> Hashable | None:
    if isinstance(value, dt.datetime):
        return None
    if isinstance(value, dt.date):
        return value.month if value.day == 1 else None
    if isinstance(value, Decimal):
        return _whole(value, 1, 12)
    if isinstance(value, str):
        return MONTH_NUMBER.get(value)
    return None


def _quarter(value: Canon) -> Hashable | None:
    if isinstance(value, dt.datetime):
        return None
    if isinstance(value, dt.date):
        starts = value.day == 1 and value.month in (1, 4, 7, 10)
        return (value.month + 2) // 3 if starts else None
    if isinstance(value, Decimal):
        return _whole(value, 1, 4)
    if isinstance(value, str) and (found := _QUARTER.fullmatch(value)):
        return int(found[1])
    return None


def _year_month(value: Canon) -> Hashable | None:
    if isinstance(value, dt.datetime):
        return None
    if isinstance(value, dt.date):
        return (value.year, value.month) if value.day == 1 else None
    if isinstance(value, str) and (found := _YEAR_MONTH.fullmatch(value)):
        month = int(found[2])
        return (int(found[1]), month) if 1 <= month <= len(MONTHS) else None
    return None


def _year_quarter(value: Canon) -> Hashable | None:
    if isinstance(value, dt.datetime):
        return None
    if isinstance(value, dt.date):
        starts = value.day == 1 and value.month in (1, 4, 7, 10)
        return (value.year, (value.month + 2) // 3) if starts else None
    if isinstance(value, str) and (found := _YEAR_QUARTER.fullmatch(value)):
        if found[1] is not None:
            return (int(found[1]), int(found[2]))
        return (int(found[4]), int(found[3]))
    return None


@dataclass(frozen=True)
class _View:
    """A way to read a column: as it is (`key` None), or each value as a key."""

    name: str
    key: Callable[[Canon], Hashable | None] | None = None
    one_year: bool = False  # the column's dates must all fall in one year
    scale: Decimal | None = None  # for the ratio-versus-percent diagnosis only

    def keys(self, column: _Column) -> tuple[Hashable, ...] | None:
        """The column's values under this view, or None if a value does not convert."""
        if self.scale is not None:
            if column.kind != "num":
                return None
            return tuple(
                value * self.scale if isinstance(value, Decimal) else value
                for value in column.values
            )
        if self.key is None:
            return column.values
        if self.one_year and not _one_year(column):
            return None
        keys: list[Hashable] = []
        for value in column.values:
            if value is None or value is SUPPRESSED:
                keys.append(value)
                continue
            key = self.key(value)
            if key is None:
                return None
            keys.append(key)
        return tuple(keys)


SAME = _View("same")
VIEWS = (
    SAME,
    _View("year", _year),
    _View("month", _month, one_year=True),
    _View("quarter", _quarter, one_year=True),
    _View("period", _year_month),
    _View("period", _year_quarter),
)
PERCENT_VIEWS = (_View("percent", scale=Decimal("0.01")), _View("ratio", scale=Decimal(100)))


def _applies(view: _View, gold: _Column, agent: _Column) -> bool:
    if view.scale is not None:
        return gold.kind == "num" and agent.kind == "num"
    if view is SAME:
        return True
    return gold.kind != agent.kind and gold.kind in ("num", "date", "text")


# -- numbers ---------------------------------------------------------------------------


def _half(places: int | None) -> Decimal:
    return Decimal(0) if places is None else Decimal(5).scaleb(-places - 1)


def _closeness(gold: Decimal, agent: Decimal, gold_half: Decimal, agent_places: int | None) -> str:
    """exact, tolerance or rounding; empty if the two numbers do not match (rule 5)."""
    if gold == agent:
        return "exact"
    difference = abs(agent - gold)
    if difference <= abs(gold) * RELATIVE:
        return "tolerance"
    agent_half = Decimal(0)
    if agent_places is not None and (agent_places >= 1 or gold == gold.to_integral_value()):
        agent_half = _half(agent_places)
    if (gold_half or agent_half) and difference <= gold_half + agent_half:
        return "rounding"
    return ""


def _widest(gold: Decimal, gold_half: Decimal, agent_places: int | None) -> Decimal:
    """The most an agent number may differ from `gold` under any reading of rule 5."""
    return max(abs(gold) * RELATIVE, gold_half + _half(agent_places))


def _numbers_pair(
    gold: Sequence[Decimal], agent: Sequence[Decimal], gold_half: Decimal, agent_places: int | None
) -> bool:
    """Whether two multisets of numbers can be paired within rule 5. Sorted pairing
    decides it: each gold number accepts an interval whose ends rise with the number."""
    if len(gold) != len(agent):
        return False
    return all(
        abs(a - g) <= _widest(g, gold_half, agent_places)
        for g, a in zip(sorted(gold), sorted(agent), strict=True)
    )


def _compatible(
    gold_keys: Sequence[Hashable],
    agent_keys: Sequence[Hashable],
    gold_half: Decimal,
    agent_places: int | None,
) -> bool:
    """Whether two columns hold the same values as multisets: a column map is worth
    trying only between such columns."""
    gold_numbers = [key for key in gold_keys if isinstance(key, Decimal)]
    agent_numbers = [key for key in agent_keys if isinstance(key, Decimal)]
    others = Counter(key for key in gold_keys if not isinstance(key, Decimal))
    if others != Counter(key for key in agent_keys if not isinstance(key, Decimal)):
        return False
    return _numbers_pair(gold_numbers, agent_numbers, gold_half, agent_places)


# -- rows ------------------------------------------------------------------------------

_NUMBER_MARK = ("<number>",)


@dataclass(frozen=True)
class _Mapped:
    """One gold column mapped to one agent column through a view."""

    gold: int
    agent: int
    view: _View
    gold_keys: tuple[Hashable, ...]
    agent_keys: tuple[Hashable, ...]
    gold_half: Decimal
    agent_places: int | None


def _split(keys: Sequence[Hashable]) -> tuple[tuple[Hashable, ...], tuple[Decimal, ...]]:
    exact = tuple(_NUMBER_MARK if isinstance(key, Decimal) else key for key in keys)
    numbers = tuple(key for key in keys if isinstance(key, Decimal))
    return exact, numbers


def _row_pairs(
    mapped: Sequence[_Mapped], rows: int
) -> tuple[
    list[tuple[Hashable, ...]],
    list[tuple[Decimal, ...]],
    list[tuple[Hashable, ...]],
    list[tuple[Decimal, ...]],
]:
    gold_exact, gold_numbers, agent_exact, agent_numbers = [], [], [], []
    for row in range(rows):
        exact, numbers = _split([item.gold_keys[row] for item in mapped])
        gold_exact.append(exact)
        gold_numbers.append(numbers)
        exact, numbers = _split([item.agent_keys[row] for item in mapped])
        agent_exact.append(exact)
        agent_numbers.append(numbers)
    return gold_exact, gold_numbers, agent_exact, agent_numbers


def _augment(edges: Sequence[Sequence[int]], gold_count: int, agent_count: int) -> list[int] | None:
    """A perfect matching of gold rows to agent rows by augmenting paths (Kuhn's
    algorithm, iterative): the agent row of each gold row, or None if there is none."""
    owner = [-1] * agent_count  # agent row -> its gold row
    partner = [-1] * gold_count  # gold row -> its agent row
    for start in range(gold_count):
        came_from: dict[int, int] = {}  # agent row -> the gold row that reached it
        stack = [(start, 0)]  # a gold row, and the next of its edges to try
        found = -1
        while stack and found < 0:
            gold_row, index = stack[-1]
            if index >= len(edges[gold_row]):
                stack.pop()
                continue
            stack[-1] = (gold_row, index + 1)
            agent_row = edges[gold_row][index]
            if agent_row in came_from:
                continue
            came_from[agent_row] = gold_row
            if owner[agent_row] < 0:
                found = agent_row
            else:
                stack.append((owner[agent_row], 0))
        if found < 0:
            return None
        agent_row = found
        while agent_row >= 0:  # flip the path: each gold row on it takes the next row
            gold_row = came_from[agent_row]
            previous = partner[gold_row]
            partner[gold_row], owner[agent_row] = agent_row, gold_row
            agent_row = previous
    return partner


def _row_classes(
    gold: tuple[Decimal, ...],
    agent: tuple[Decimal, ...],
    halves: Sequence[Decimal],
    places: Sequence[int | None],
) -> list[str] | None:
    classes = []
    for g, a, half, place in zip(gold, agent, halves, places, strict=True):
        found = _closeness(g, a, half, place)
        if not found:
            return None
        classes.append(found)
    return classes


def _match_rows(mapped: Sequence[_Mapped], rows: int) -> set[str] | None:
    """How the rows matched under one column map (tolerance, rounding), or None."""
    gold_exact, gold_numbers, agent_exact, agent_numbers = _row_pairs(mapped, rows)
    if Counter(zip(gold_exact, gold_numbers, strict=True)) == Counter(
        zip(agent_exact, agent_numbers, strict=True)
    ):
        return set()
    # The numbers of a row, in order, come from the mapped columns that hold numbers in
    # that row; every row with one exact part has its numbers in the same columns.
    buckets: dict[tuple[Hashable, ...], list[int]] = defaultdict(list)
    for row, exact in enumerate(agent_exact):
        buckets[exact].append(row)
    indexes: dict[tuple[Hashable, ...], tuple[list[int], list[Decimal]]] = {}
    edges: list[list[int]] = []
    for row in range(rows):
        exact = gold_exact[row]
        positions = [index for index, key in enumerate(exact) if key is _NUMBER_MARK]
        halves = [mapped[index].gold_half for index in positions]
        places = [mapped[index].agent_places for index in positions]
        bucket = buckets.get(exact, [])
        if len(bucket) > SMALL_BUCKET and positions:
            if exact not in indexes:
                ordered = sorted(bucket, key=lambda found: agent_numbers[found][0])
                indexes[exact] = (ordered, [agent_numbers[found][0] for found in ordered])
            ordered, values = indexes[exact]
            width = _widest(gold_numbers[row][0], halves[0], places[0])
            low = bisect.bisect_left(values, gold_numbers[row][0] - width)
            high = bisect.bisect_right(values, gold_numbers[row][0] + width)
            candidates = ordered[low:high]
        else:
            candidates = bucket
        scored = []
        for agent_row in candidates:
            classes = _row_classes(gold_numbers[row], agent_numbers[agent_row], halves, places)
            if classes is not None:
                exact_pair = all(found == "exact" for found in classes)
                scored.append((not exact_pair, agent_row))
        edges.append([agent_row for _, agent_row in sorted(scored)])
    matched = _augment(edges, rows, rows)
    if matched is None:
        return None
    how: set[str] = set()
    for row, agent_row in enumerate(matched):
        exact = gold_exact[row]
        positions = [index for index, key in enumerate(exact) if key is _NUMBER_MARK]
        halves = [mapped[index].gold_half for index in positions]
        places = [mapped[index].agent_places for index in positions]
        classes = _row_classes(gold_numbers[row], agent_numbers[agent_row], halves, places) or []
        how |= {found for found in classes if found != "exact"}
    return how


# -- the comparison --------------------------------------------------------------------


def _columns(result: Table) -> list[_Column]:
    width = len(result.columns)
    places = declared_places(result.sql, width) if result.sql else (None,) * width
    canon = [[canonical(row[index]) for row in result.rows] for index in range(width)]
    return [_Column.of(values, places[index]) for index, values in enumerate(canon)]


def _candidates(
    gold: Sequence[_Column], agent: Sequence[_Column], views: Sequence[_View]
) -> list[list[_Mapped]]:
    found: list[list[_Mapped]] = []
    for index, column in enumerate(gold):
        options: list[_Mapped] = []
        half = _half(column.places)
        for view in views:
            gold_keys = view.keys(column) if view.scale is None else column.values
            if gold_keys is None:
                continue
            for other, theirs in enumerate(agent):
                if not _applies(view, column, theirs):
                    continue
                agent_keys = view.keys(theirs)
                places = None if view.scale is not None else theirs.places
                if agent_keys is None or not _compatible(gold_keys, agent_keys, half, places):
                    continue
                options.append(
                    _Mapped(index, other, view, tuple(gold_keys), agent_keys, half, places)
                )
        options.sort(key=lambda item: (item.view is not SAME, item.agent != item.gold))
        found.append(options)
    return found


def _stands_for(column: _Column, theirs: _Column, views: Sequence[_View]) -> bool:
    """Whether `theirs` could be `column`'s counterpart by its kind, under some view,
    whatever its values: an empty column could be any."""
    if theirs.kind in (column.kind, "empty"):
        return True
    return any(
        view is not SAME
        and view.scale is None
        and _applies(view, column, theirs)
        and view.keys(column) is not None
        and view.keys(theirs) is not None
        for view in views
    )


def _search(
    gold: Sequence[_Column], agent: Sequence[_Column], rows: int, views: Sequence[_View]
) -> tuple[Reason, list[_Mapped], set[str]]:
    candidates = _candidates(gold, agent, views)
    lacking = [gold[index] for index, options in enumerate(candidates) if not options]
    if lacking:
        if all(any(_stands_for(one, theirs, views) for theirs in agent) for one in lacking):
            return "values", [], set()
        return "missing_column", [], set()
    order = sorted(range(len(gold)), key=lambda index: len(candidates[index]))
    tried = 0
    chosen: list[_Mapped] = []
    used: set[int] = set()

    def walk(depth: int) -> set[str] | None:
        nonlocal tried
        if depth == len(order):
            tried += 1
            return _match_rows(sorted(chosen, key=lambda item: item.gold), rows)
        for option in candidates[order[depth]]:
            if option.agent in used or tried >= MAX_MAPPINGS:
                continue
            chosen.append(option)
            used.add(option.agent)
            found = walk(depth + 1)
            if found is not None:
                return found
            chosen.pop()
            used.discard(option.agent)
        return None

    how = walk(0)
    if how is None:
        return "rows", [], set()
    return "match", sorted(chosen, key=lambda item: item.gold), how


def compare(gold: Table, agent: Table | None) -> Comparison:  # noqa: PLR0911 - one per rule
    """Whether `agent`'s result matches `gold`'s (rules 1 to 5)."""
    if gold.truncated or len(gold.rows) != gold.row_count:
        raise ValueError("the gold result is incomplete; gold queries are never cut short")
    if agent is None:
        return Comparison(False, "no_table")
    if agent.truncated:
        return Comparison(False, "truncated")
    if len(agent.rows) < agent.row_count:
        return Comparison(False, "cut")
    if agent.row_count != gold.row_count:
        return Comparison(False, "row_count")
    if len(agent.columns) < len(gold.columns):
        return Comparison(False, "missing_column")
    gold_columns, agent_columns = _columns(gold), _columns(agent)
    reason, mapped, how = _search(gold_columns, agent_columns, gold.row_count, VIEWS)
    if reason == "match":
        return Comparison(True, "match", _described(mapped, len(agent.columns), how))
    diagnosis, _, _ = _search(gold_columns, agent_columns, gold.row_count, (*VIEWS, *PERCENT_VIEWS))
    if diagnosis == "match":
        return Comparison(False, "ratio_vs_percent")
    return Comparison(False, reason)


def _described(mapped: Sequence[_Mapped], agent_width: int, how: set[str]) -> tuple[str, ...]:
    found: list[str] = []
    targets = [item.agent for item in mapped]
    if targets != sorted(targets):
        found.append("column_order")
    if agent_width > len(mapped):
        found.append("extra_columns")
    views = sorted({f"view:{item.view.name}" for item in mapped if item.view is not SAME})
    found += views
    found += [name for name in ("tolerance", "rounding") if name in how]
    return tuple(found)


# -- declared rounding -----------------------------------------------------------------

_INTEGERS = frozenset(
    {
        exp.DataType.Type.INT,
        exp.DataType.Type.BIGINT,
        exp.DataType.Type.SMALLINT,
        exp.DataType.Type.TINYINT,
    }
)
_PASSING = frozenset({exp.DataType.Type.DECIMAL, exp.DataType.Type.DOUBLE, exp.DataType.Type.FLOAT})


def _literal_int(node: exp.Expression | None) -> int | None:
    if isinstance(node, exp.Neg):
        inner = _literal_int(node.this)
        return None if inner is None else -inner
    if isinstance(node, exp.Literal) and node.is_int:
        return int(node.this)
    return None


def _ctes(select: exp.Expression, known: dict[str, exp.Expression]) -> dict[str, exp.Expression]:
    found = dict(known)
    clause = select.args.get("with_") or select.args.get("with")
    if isinstance(clause, exp.With):
        for cte in clause.expressions:
            found[cte.alias_or_name.lower()] = cte.this
    return found


def _sources(select: exp.Select, ctes: dict[str, exp.Expression]) -> dict[str, exp.Expression]:
    """The queries a SELECT reads from, by the name its columns use for them."""
    found: dict[str, exp.Expression] = {}
    clause = select.args.get("from_") or select.args.get("from")
    nodes = [clause.this] if isinstance(clause, exp.From) else []
    nodes += [join.this for join in select.args.get("joins") or []]
    for node in nodes:
        if isinstance(node, exp.Subquery):
            found[node.alias_or_name.lower()] = node.this
        elif isinstance(node, exp.Table) and node.name.lower() in ctes:
            found[node.alias_or_name.lower()] = ctes[node.name.lower()]
    return found


def _places(  # noqa: PLR0911 - one return per kind of node
    node: exp.Expression, select: exp.Select, ctes: dict[str, exp.Expression], depth: int
) -> int | None:
    while isinstance(node, exp.Alias | exp.Paren):
        node = node.this
    if isinstance(node, exp.Round):
        decimals = node.args.get("decimals")
        return 0 if decimals is None else _literal_int(decimals)
    if isinstance(node, exp.Cast):
        target = node.to
        if target.this in _INTEGERS:
            return 0
        if target.this in _PASSING:
            params = [_literal_int(param.this) for param in target.expressions]
            if target.this == exp.DataType.Type.DECIMAL and len(params) == 2:  # noqa: PLR2004
                return params[1]
            return _places(node.this, select, ctes, depth)
        return None
    if isinstance(node, exp.Column) and depth < MAX_DEPTH:
        sources = _sources(select, ctes)
        source = sources.get(node.table.lower()) if node.table else None
        if source is None and not node.table and len(sources) == 1:
            source = next(iter(sources.values()))
        if isinstance(source, exp.Select):
            inner_ctes = _ctes(source, ctes)
            for projection in source.expressions:
                if projection.alias_or_name.lower() == node.name.lower():
                    return _places(projection, source, inner_ctes, depth + 1)
    return None


def declared_places(sql: str, width: int) -> tuple[int | None, ...]:
    """The decimal places each output column of `sql` is rounded to, where its outer
    SELECT (or the subquery or CTE a bare column comes from) declares them."""
    unknown: tuple[int | None, ...] = (None,) * width
    try:
        tree = sqlglot.parse_one(sql, read="postgres")
    except SqlglotError:
        return unknown
    if not isinstance(tree, exp.Select):
        return unknown
    projections = tree.expressions
    if len(projections) != width or any(isinstance(p, exp.Star) for p in projections):
        return unknown
    ctes = _ctes(tree, {})
    return tuple(_places(projection, tree, ctes, 0) for projection in projections)
