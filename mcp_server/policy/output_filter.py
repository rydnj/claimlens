"""Output filter and untrusted-data envelope (POLICY.md section 8, control 6).

Before any result leaves the server, every text cell is checked against the SSN
pattern and against keyed fingerprints of the patients' identifiers. A fingerprint is
HMAC-SHA256, under the key that the build and the server share (never the database), of
an identifier's normalized form: its letters and digits in one case, with the digits of
every script as ASCII digits, so spacing, punctuation, case and script do not matter.
Each cell is checked as a whole and as every run of up to six words, a word being a run
of letters and digits, so an identifier inside longer text matches too. A run of digits
is also checked with its leading and trailing zeros dropped, so a number moved by a
power of ten (0.000999123456, 9991234560) still matches; other arithmetic changes the
digits, and no filter of this kind can follow it (POLICY.md section 12).

One scan checks at most MAX_SCAN_WORDS words across a result's distinct texts. A
result with more raises TooMuchTextError and is refused as too large, so text built to
be costly to check cannot hold a worker for long.

The build fingerprints identifiers from raw with the same functions
(datagen/fingerprints.py). It leaves out any identifier that a run of a provider,
organization or payer name equals: roles see those names by design, and Synthea gives
some providers exactly a patient's generated name.

A hit carries only the kind of identifier that matched, never the text, so it cannot
leak into a log or the audit table.

Every tool result then goes back between two delimiter lines that carry a random nonce,
so text in the data cannot close the envelope. Inside, the result is JSON in which `<`,
`>` and the first letter of any "untrusted" are written as JSON escapes: the JSON means
exactly the same, and no tag-like or delimiter-like text appears literally.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

BEGIN = "BEGIN UNTRUSTED DATA"
END = "END UNTRUSTED DATA"
MAX_RUN_WORDS = 6
# Words one scan checks across a result's distinct texts, numbers and dates included. A
# 2 MiB result could hold a million; the widest page of any role's table holds under
# half of this budget (tests/db/test_scan_budget.py), and text built to be costly takes
# well under a second to check at the budget (results/perf/output_filter_scan.txt).
MAX_SCAN_WORDS = 50_000
NONCE_BYTES = 8
SSN_KIND = "ssn_pattern"
KEY_CHECK_TEXT = "claimlens fingerprint key check"

# Three, two and four digits joined by a hyphen or a dash, not inside a longer number.
_DASH = r"[-\N{HYPHEN}-\N{HORIZONTAL BAR}\N{MINUS SIGN}]"  # hyphen or dash
SSN_PATTERN = re.compile(rf"(?<![0-9])[0-9]{{3}}{_DASH}[0-9]{{2}}{_DASH}[0-9]{{4}}(?![0-9])")
_WORD = re.compile(r"[^\W_]+")  # letters and digits; underscore separates words
_OTHER_DIGIT = re.compile(r"(?![0-9])\d")  # a decimal digit of another script
_ESCAPE = re.compile(r"[<>]|(?i:u)(?=(?i:ntrusted))")


class TooMuchTextError(Exception):
    """A result holds more words than one scan checks (MAX_SCAN_WORDS)."""


@dataclass(frozen=True)
class Hit:
    """One match in a result: what kind of identifier matched, never the text."""

    kind: str


def _ascii_digits(text: str) -> str:
    """`text` with every decimal digit of another script (Arabic-Indic, Devanagari and
    the rest, which NFKC leaves alone) written as its ASCII digit."""
    if text.isascii():
        return text
    return _OTHER_DIGIT.sub(lambda digit: str(unicodedata.decimal(digit[0])), text)


def _compatible(text: str) -> str:
    """`text` in NFKC, with every decimal digit in ASCII: the form the SSN pattern is
    checked against."""
    return _ascii_digits(unicodedata.normalize("NFKC", text))


def _fold(text: str) -> str:
    return _compatible(text).casefold()


def normalize(text: str) -> str:
    """An identifier's comparable form: compatibility-folded, case-folded, its digits
    in ASCII, and only its letters and digits."""
    return "".join(_WORD.findall(_fold(text)))


def _runs(words: list[str], max_words: int) -> set[str]:
    """The whole text and every run of up to `max_words` consecutive words, joined."""
    runs = {"".join(words)} if words else set()
    for start in range(len(words)):
        run = ""
        for word in words[start : start + max_words]:
            run += word
            runs.add(run)
    return runs


def word_runs(text: str, max_words: int = MAX_RUN_WORDS) -> set[str]:
    """The normalized forms of the whole text and of every run of up to `max_words`
    words in it."""
    return _runs(_WORD.findall(_fold(text)), max_words)


def _checked_forms(words: list[str]) -> set[str]:
    """What a text is checked as: its runs (see word_runs) and, for the whole text and
    each word when they are all digits, the same digits without their leading zeros,
    their trailing zeros and both: a number moved by a power of ten, as 0.000999123456
    or 9991234560 is. Longer runs are not trimmed: digits split into groups and then
    shifted are an arithmetic re-encoding, which this filter does not follow."""
    forms = _runs(words, MAX_RUN_WORDS)
    for digits in {"".join(words), *words}:
        if digits.isascii() and digits.isdigit():
            forms.update((digits.lstrip("0"), digits.rstrip("0"), digits.strip("0")))
    forms.discard("")
    return forms


def fingerprint(key: bytes, normalized: str) -> bytes:
    """The keyed digest of a normalized value."""
    return hmac.digest(key, normalized.encode(), hashlib.sha256)


def key_check(key: bytes) -> bytes:
    """The digest of a fixed text, stored with the fingerprints so the server can tell
    whether it holds the key they were made with."""
    return fingerprint(key, KEY_CHECK_TEXT)


def shown_forms(shown: Iterable[str]) -> set[str]:
    """Every form that the names roles see by design are checked as, so that leaving
    these out of the fingerprints means no shown name is ever a hit."""
    forms: set[str] = set()
    for value in shown:
        forms |= _checked_forms(_WORD.findall(_fold(value)))
    return forms


def build_fingerprints(
    key: bytes, identifiers: Iterable[tuple[str, str]], shown: Iterable[str]
) -> dict[bytes, frozenset[str]]:
    """Digest to kinds, for every (kind, value) identifier except those that a `shown`
    value (a name roles see by design) would match as (see shown_forms)."""
    excluded = shown_forms(shown)
    kinds: dict[bytes, set[str]] = {}
    for kind, value in identifiers:
        normalized = normalize(value)
        if normalized and normalized not in excluded:
            kinds.setdefault(fingerprint(key, normalized), set()).add(kind)
    return {digest: frozenset(found) for digest, found in kinds.items()}


class OutputFilter:
    """Checks result values against the SSN pattern and the identifier fingerprints."""

    def __init__(self, key: bytes, fingerprints: Mapping[bytes, frozenset[str]]) -> None:
        # Keyed once and copied for each check: the same digest as fingerprint(), for
        # well under the cost of keying HMAC again for every run of words.
        self._keyed = hmac.new(key, digestmod=hashlib.sha256)
        self._fingerprints = fingerprints

    def scan(self, values: Iterable[object]) -> list[Hit]:
        """Every hit in the text values; other values are not identifiers' carriers.

        Raises TooMuchTextError once the distinct texts hold more than MAX_SCAN_WORDS
        words between them, so no scan checks more words than that."""
        hits: list[Hit] = []
        checked: dict[str, tuple[Hit, ...]] = {}
        budget = MAX_SCAN_WORDS
        for value in values:
            if not isinstance(value, str):
                continue
            found = checked.get(value)
            if found is None:
                compatible = _compatible(value)
                words = _WORD.findall(compatible.casefold())
                budget -= len(words)
                if budget < 0:
                    raise TooMuchTextError(f"more than {MAX_SCAN_WORDS} words to check")
                found = checked[value] = self._scan_text(compatible, words)
            hits.extend(found)
        return hits

    def _scan_text(self, compatible: str, words: list[str]) -> tuple[Hit, ...]:
        found: list[Hit] = []
        if SSN_PATTERN.search(compatible):
            found.append(Hit(SSN_KIND))
        for form in _checked_forms(words):
            digest = self._keyed.copy()
            digest.update(form.encode())
            kinds = self._fingerprints.get(digest.digest())
            if kinds:
                found.extend(Hit(kind) for kind in sorted(kinds))
        return tuple(found)


def envelope(payload: object) -> tuple[str, str]:
    """The payload as JSON between delimiter lines with a fresh nonce; returns the text
    and the nonce. The payload must already be plain JSON values."""
    nonce = secrets.token_hex(NONCE_BYTES)
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    escaped = _ESCAPE.sub(lambda match: f"\\u{ord(match[0]):04x}", body)
    return f"{BEGIN} {nonce}\n{escaped}\n{END} {nonce}", nonce
