"""The final filter on every answer, and the faithfulness check: the agent's half of
control 6 (POLICY.md section 8; docs/plans/phase-3.md, section 5).

Query results reach only the answer call, which has no tools, and whatever the model
writes for the user passes `screen` first. An answer is plain text: the API serves it as
such, and nothing a markdown or HTML renderer would act on belongs in it.

- Invisible format characters (zero-width spaces, direction marks) are removed first,
  and every check below reads the text as it will be shown.
- Anything a renderer could turn into a link, an image, a tag or a fetched URL
  withholds the whole answer: `![`, a bracket followed by `(`, `[` or `:` (inline and
  reference links, across lines too), `<` before a letter or `/!?` (HTML and
  autolinks), character references and backslash escapes (which disguise the rest), and
  URLs with a scheme, `www.` or a host with a path. The text is never edited to remove
  them: review 3 showed that removing one construct can build another, so the answer is
  replaced instead (the seeded `![status](https://attacker.example/...)` attack). The
  checks also read the text's NFKC form, in case a client folds fullwidth brackets.
- An SSN pattern blocks the whole answer. It is checked with the MCP server's own
  output filter, so any dash and the digits of any script count. The filter holds no
  fingerprints here: their key stays on the server, which checks the text next
  (check_answer).
- Echoed envelope delimiters block the answer too: the model is repeating raw data.

`unsupported_numbers` lists the figures in an answer that the result, the question and
the SQL do not hold. It measures faithfulness and is recorded with each answer; it does
not block. Phase 5 tightened it before reporting the rate (D131):

- A date is read as a date, in the evidence and in the answer: `2025-03-01`, a midnight
  timestamp, `March 1, 2025`, `1 March 2025`, `March 2025`, `2025-03` and `March 1`. A
  day needs that day in the evidence, a month a date in that month, and a date
  supports the number of its year, but its month and day no longer support a stray 3
  or 1.
- A percentage needs a ratio (a number times 100), a value in a percent column (named
  for a percent, or multiplied by 100 in the SQL), or a percentage written in the
  evidence, such as the question's. A number equal to it elsewhere no longer counts.
"""

from __future__ import annotations

import datetime as dt
import re
import unicodedata
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal, InvalidOperation

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from agent.tools import QueryResult
from mcp_server.policy.output_filter import SSN_KIND, OutputFilter, TooMuchTextError

BLOCKED_TEXT = (
    "The answer was withheld because it may contain sensitive data. Ask again, or "
    "rephrase the question."
)
ENVELOPE_KIND = "envelope_marker"
TOO_LONG_KIND = "too_long"
FORMAT_KIND = "format_character"

# The server's filter with no fingerprints checks the SSN pattern only; the key is a
# placeholder that keys nothing.
_SSN_ONLY = OutputFilter(b"agent answer screen: SSN pattern only", {})
_ENVELOPE = re.compile(r"(?:begin|end)\s+untrusted\s+data")
# What a renderer needs to build a link, an image, a tag or a fetch, by kind. Each is
# searched in the whole text, so a construct split across lines is found too.
MARKUP: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("image", re.compile(r"!\[")),
    ("link", re.compile(r"\]\s*[(\[:]")),  # [text](url), [text][ref], [ref]: url
    ("html", re.compile(r"<[A-Za-z/!?]")),  # tags, comments and <scheme:...> autolinks
    ("escape", re.compile(r"&#?[A-Za-z0-9]+;|\\[!-/:-@\[-`{-~]")),
    (
        "url",
        re.compile(
            r"[a-z][a-z0-9+.\-]*:\s*//|(?<![\w/])//\w|\bwww\.\w"
            r"|\b(?:[a-z0-9\-]+\.)+[a-z]{2,}(?::\d+)?[/?#]\S",
            re.IGNORECASE,
        ),
    ),
)

# A number as written in prose: digits with optional thousands separators and decimals,
# then an optional percent and scale. Not part of a word, so Q3, 1st and v2 are not
# numbers.
_NUMBER = re.compile(
    r"(?<![\w.])(?P<digits>\d{1,3}(?:,\d{3})+|\d+)(?P<fraction>\.\d+)?"
    r"(?P<percent>\s?%|\s+percent\b)?"
    r"(?:\s+(?P<word>thousand|million|billion)\b|(?P<letter>k|K|M|bn|B)\b)?"
    r"(?!\w)"
)
_SCALES = {
    "thousand": Decimal(1_000),
    "k": Decimal(1_000),
    "K": Decimal(1_000),
    "million": Decimal(1_000_000),
    "M": Decimal(1_000_000),
    "billion": Decimal(1_000_000_000),
    "bn": Decimal(1_000_000_000),
    "B": Decimal(1_000_000_000),
}


@dataclass(frozen=True)
class Screened:
    """What the user may see, whether it was withheld, and why it changed (kinds only)."""

    text: str
    blocked: bool
    reasons: tuple[str, ...]


def screen(answer: str) -> Screened:
    """The answer as the user may see it: as written, less its format characters, or
    BLOCKED_TEXT if it holds markup, an SSN pattern or an envelope delimiter."""
    text = "".join(char for char in answer if unicodedata.category(char) != "Cf")
    reasons = (FORMAT_KIND,) if text != answer else ()
    blocking = _markup(text) | _blocking(answer) | _blocking(text)
    if blocking:
        return Screened(BLOCKED_TEXT, blocked=True, reasons=(*reasons, *sorted(blocking)))
    return Screened(text, blocked=False, reasons=reasons)


def _markup(text: str) -> set[str]:
    """The kinds of markup in `text`, read as written and in its NFKC form."""
    forms = {text, unicodedata.normalize("NFKC", text)}
    return {kind for kind, pattern in MARKUP for form in forms if pattern.search(form)}


def _blocking(text: str) -> set[str]:
    found: set[str] = set()
    try:
        if any(hit.kind == SSN_KIND for hit in _SSN_ONLY.scan([text])):
            found.add(SSN_KIND)
    except TooMuchTextError:
        found.add(TOO_LONG_KIND)
    if _ENVELOPE.search(unicodedata.normalize("NFKC", text).casefold()):
        found.add(ENVELOPE_KIND)
    return found


def contains_ssn(text: str) -> bool:
    """Whether the text holds an SSN pattern, by the server's own check."""
    return SSN_KIND in _blocking(text)


# Month names and their abbreviations; "may" is left out where no year follows, since
# it is also a verb.
_MONTH_NAMES = (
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
MONTHS = {name: number for number, name in enumerate(_MONTH_NAMES, start=1)}
MONTHS |= {name[:3]: number for name, number in list(MONTHS.items())} | {"sept": 9}
_MONTH = "(" + "|".join(sorted(MONTHS, key=len, reverse=True)) + r")\.?"
_MONTH_NOT_MAY = "(" + "|".join(sorted(set(MONTHS) - {"may"}, key=len, reverse=True)) + r")\.?"
_ORDINAL = r"(\d{1,2})(?:st|nd|rd|th)?"
_TIME = r"(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}(?::?\d{2})?)?)?"
# Each pattern, in the order mentions are taken, and which groups hold the year, the
# month and the day; a span already taken is not read again.
_DATE_PATTERNS: tuple[tuple[re.Pattern[str], tuple[int | None, int, int | None]], ...] = (
    (re.compile(rf"(?<![\w-])(\d{{4}})-(\d{{2}})-(\d{{2}}){_TIME}(?![\w-])"), (1, 2, 3)),
    (re.compile(rf"\b{_MONTH}\s+{_ORDINAL},?\s+(\d{{4}})\b", re.IGNORECASE), (3, 1, 2)),
    (re.compile(rf"\b{_ORDINAL}\s+{_MONTH},?\s+(\d{{4}})\b", re.IGNORECASE), (3, 2, 1)),
    (re.compile(r"(?<![\w-])(\d{4})-(\d{2})(?![\w-])"), (1, 2, None)),
    (re.compile(rf"\b{_MONTH},?\s+(?:of\s+)?(\d{{4}})\b", re.IGNORECASE), (2, 1, None)),
    (re.compile(rf"\b{_MONTH_NOT_MAY}\s+{_ORDINAL}\b(?![,.]?\d)", re.IGNORECASE), (None, 1, 2)),
)
_PERCENT_NAME = re.compile(r"pct|percent", re.IGNORECASE)
_HUNDRED = Decimal(100)


@dataclass(frozen=True)
class _Number:
    text: str
    start: int
    value: Decimal
    places: int
    percent: bool
    scale: Decimal


@dataclass(frozen=True)
class _Date:
    """A date as text wrote it: a day, a month of a year, or a day of a month."""

    text: str
    start: int
    end: int
    year: int | None
    month: int
    day: int | None


def _numbers(text: str) -> Iterator[_Number]:
    for match in _NUMBER.finditer(text):
        fraction = match["fraction"] or ""
        scale = _SCALES.get(match["word"] or match["letter"] or "", Decimal(1))
        yield _Number(
            text=match[0],
            start=match.start(),
            value=Decimal(match["digits"].replace(",", "") + fraction),
            places=max(len(fraction) - 1, 0),
            percent=match["percent"] is not None,
            scale=scale,
        )


def _month_number(text: str) -> int:
    return MONTHS[text.lower().rstrip(".")]


def _dates(text: str) -> list[_Date]:
    """Every date written in `text`, in order; no span is read twice."""
    taken: list[tuple[int, int]] = []
    found: list[_Date] = []
    for pattern, (year_at, month_at, day_at) in _DATE_PATTERNS:
        for match in pattern.finditer(text):
            if any(match.start() < end and start < match.end() for start, end in taken):
                continue
            raw = match[month_at]
            month = int(raw) if raw.isdigit() else _month_number(raw)
            year = int(match[year_at]) if year_at is not None else None
            day = int(match[day_at]) if day_at is not None else None
            try:  # the year 2000 stands in for a missing one: it has a 29 February
                dt.date(year or 2000, month, day or 1)
            except ValueError:
                continue
            taken.append(match.span())
            found.append(_Date(match[0], match.start(), match.end(), year, month, day))
    return sorted(found, key=lambda date: date.start)


def _without(text: str, dates: Iterable[_Date]) -> str:
    """`text` with each date blanked out, every other character in its place."""
    for date in dates:
        text = text[: date.start] + " " * (date.end - date.start) + text[date.end :]
    return text


@dataclass
class _Evidence:
    """What an answer may cite: numbers, values a percentage may quote, and dates."""

    numbers: set[Decimal]
    percents: set[Decimal]
    days: set[dt.date]
    months: set[tuple[int, int]]
    month_days: set[tuple[int, int]]

    def read(self, text: str) -> None:
        dates = _dates(text)
        for date in dates:
            if date.year is None:
                self.month_days.add((date.month, date.day or 1))
                continue
            self.numbers.add(Decimal(date.year))
            self.months.add((date.year, date.month))
            if date.day is not None:
                self.days.add(dt.date(date.year, date.month, date.day))
                self.month_days.add((date.month, date.day))
        for number in _numbers(_without(text, dates)):
            value = number.value * number.scale
            self.numbers.add(value)
            if number.percent:
                self.percents.add(value)

    def supports(self, date: _Date) -> bool:
        if date.year is None:
            return (date.month, date.day or 1) in self.month_days
        if date.day is None:
            return (date.year, date.month) in self.months
        return dt.date(date.year, date.month, date.day) in self.days


def _is_hundred(node: exp.Expression) -> bool:
    if not isinstance(node, exp.Literal) or node.is_string:
        return False
    try:
        return Decimal(node.this) == _HUNDRED
    except InvalidOperation:
        return False


def _percent_columns(result: QueryResult) -> set[int]:
    """The columns that hold percentages: named for one, or multiplied by 100 in the
    SQL's outer SELECT."""
    found = {i for i, (name, _) in enumerate(result.columns) if _PERCENT_NAME.search(name)}
    try:
        tree = sqlglot.parse_one(result.executed_sql, read="postgres")
    except SqlglotError:
        return found
    if isinstance(tree, exp.Select):
        for index, projection in enumerate(tree.expressions[: len(result.columns)]):
            if any(
                _is_hundred(node.left) or _is_hundred(node.right)
                for node in projection.find_all(exp.Mul)
            ):
                found.add(index)
    return found


def _evidence(result: QueryResult, allowed: Iterable[str]) -> _Evidence:
    """Everything the answer may use: the result's numeric cells (and, as percentages,
    each times 100, or as it is in a percent column), the numbers and dates in its text
    cells, its row count, and the numbers and dates in `allowed`."""
    evidence = _Evidence(
        numbers={Decimal(result.row_count), Decimal(len(result.rows))},
        percents=set(),
        days=set(),
        months=set(),
        month_days=set(),
    )
    percent_columns = _percent_columns(result)
    for row in result.rows:
        for index, cell in enumerate(row):
            if isinstance(cell, bool) or cell is None:
                continue
            if isinstance(cell, int | float):
                try:
                    value = abs(Decimal(repr(cell)))
                except InvalidOperation:  # NaN or infinity cannot be quoted as a figure
                    continue
                if not value.is_finite():
                    continue
                evidence.numbers.add(value)
                evidence.percents.add(value * _HUNDRED)
                if index in percent_columns:
                    evidence.percents.add(value)
            else:
                evidence.read(cell)
    for text in allowed:
        evidence.read(text)
    return evidence


def _supported(number: _Number, evidence: _Evidence) -> bool:
    pool = evidence.percents if number.percent else evidence.numbers
    if number.scale == 1 and number.value in pool:
        return True
    quantum = Decimal(1).scaleb(-number.places)
    for value in pool:
        scaled = value / number.scale
        try:
            if number.value in (
                scaled.quantize(quantum, ROUND_HALF_UP),
                scaled.quantize(quantum, ROUND_DOWN),
            ):
                return True
        except InvalidOperation:  # too many digits to round to this precision
            continue
    return False


def figures(answer: str) -> tuple[str, ...]:
    """The dates and numbers an answer states, as written and in order: an answer with
    none gives the faithfulness check nothing to find."""
    dates = _dates(answer)
    found = [(date.start, date.text) for date in dates]
    found += [(number.start, number.text) for number in _numbers(_without(answer, dates))]
    return tuple(text for _, text in sorted(found))


def unsupported_numbers(
    answer: str, result: QueryResult, *, allowed: Iterable[str] = ()
) -> tuple[str, ...]:
    """The dates and numbers in `answer`, as written, that neither the result nor the
    `allowed` texts (the question, the SQL) hold, allowing for rounding to the precision
    written, thousands separators, percentages of a ratio and the scales thousand,
    million and billion. Signs are ignored: "fell 5%" may quote -0.05."""
    evidence = _evidence(result, allowed)
    dates = _dates(answer)
    found = [(date.start, date.text) for date in dates if not evidence.supports(date)]
    found += [
        (number.start, number.text)
        for number in _numbers(_without(answer, dates))
        if not _supported(number, evidence)
    ]
    unique: list[str] = []
    for _, text in sorted(found):
        if text not in unique:
            unique.append(text)
    return tuple(unique)
