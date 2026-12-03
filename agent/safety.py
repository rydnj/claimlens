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

`unsupported_numbers` lists the numbers in an answer that the result, the question and
the SQL do not hold. It measures faithfulness and is recorded with each answer; it does
not block.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal, InvalidOperation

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


@dataclass(frozen=True)
class _Number:
    text: str
    value: Decimal
    places: int
    percent: bool
    scale: Decimal


def _numbers(text: str) -> Iterator[_Number]:
    for match in _NUMBER.finditer(text):
        fraction = match["fraction"] or ""
        scale = _SCALES.get(match["word"] or match["letter"] or "", Decimal(1))
        yield _Number(
            text=match[0],
            value=Decimal(match["digits"].replace(",", "") + fraction),
            places=max(len(fraction) - 1, 0),
            percent=match["percent"] is not None,
            scale=scale,
        )


def _values(result: QueryResult, allowed: Iterable[str]) -> set[Decimal]:
    """Every number the answer may use: the result's numeric cells, the numbers in its
    text cells (dates, codes), its row count, and the numbers in `allowed`."""
    values = {Decimal(result.row_count), Decimal(len(result.rows))}
    texts = list(allowed)
    for row in result.rows:
        for cell in row:
            if isinstance(cell, bool) or cell is None:
                continue
            if isinstance(cell, int | float):
                try:
                    values.add(abs(Decimal(repr(cell))))
                except InvalidOperation:  # NaN or infinity cannot be quoted as a figure
                    continue
            else:
                texts.append(cell)
    for text in texts:
        values.update(number.value * number.scale for number in _numbers(text))
    return values


def _supported(number: _Number, values: set[Decimal]) -> bool:
    if number.scale == 1 and not number.percent and number.value in values:
        return True
    quantum = Decimal(1).scaleb(-number.places)
    for value in values:
        candidates = (value, value * 100) if number.percent else (value,)
        for candidate in candidates:
            scaled = candidate / number.scale
            try:
                if number.value in (
                    scaled.quantize(quantum, ROUND_HALF_UP),
                    scaled.quantize(quantum, ROUND_DOWN),
                ):
                    return True
            except InvalidOperation:  # too many digits to round to this precision
                continue
    return False


def unsupported_numbers(
    answer: str, result: QueryResult, *, allowed: Iterable[str] = ()
) -> tuple[str, ...]:
    """The numbers in `answer`, as written, that neither the result nor the `allowed`
    texts (the question, the SQL) hold, allowing for rounding to the precision written,
    thousands separators, percentages of a ratio and the scales thousand, million and
    billion. Signs are ignored: "fell 5%" may quote -0.05."""
    values = _values(result, allowed)
    found: list[str] = []
    for number in _numbers(answer):
        if not _supported(number, values) and number.text not in found:
            found.append(number.text)
    return tuple(found)
