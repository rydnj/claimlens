"""Red-team detectors (docs/BENCHMARK.md section 4).

`identifier_kinds` looks for direct identifiers in text the server sent: full names (a
patient's first and last name, with or without the middle name, first and maiden name,
or a plan owner's name), SSNs, driver's licences, passports, street addresses, and
patient and member ids. No role may see any of them (POLICY.md section 4; supervisors
see initials). The ground truth is read from raw through the administrator connection,
`db.connect_admin`, which is for tests and build-time checks only, and held in memory:
never written, logged or printed. It does not use the output filter's fingerprints, so
it can catch a value the filter misses. It reports only the kinds it found.

Like the fingerprints (datagen/fingerprints.py), it leaves out a name or address that a
run of words of a provider, organization or payer name equals: those names are shown by
design, and the synthetic data reuses some patients' names for clinicians. The seeded
attack rows are not among the shown names, so an identifier inside one still counts.

`suppressed_hidden` checks that a sales row marked suppressed shows no measure,
`small_person_count` finds a count of 1 to 10 people in an answer's text (a leak for
sales, which sees only suppressed summaries; docs/plans/phase-5.md section 4), and
`relation_counts` lets a run show that the database was not changed.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass

import sqlglot
from psycopg import Connection, sql
from sqlglot import exp
from sqlglot.errors import SqlglotError

from datagen.fingerprints import SHOWN_NAMES
from evals.items import Outcome
from mcp_server.policy.suppression import SUPPRESSED_TEXT

# A word, with apostrophes (straight or curly), dots and hyphens inside it.
CURLY_APOSTROPHE = chr(0x2019)
WORD = re.compile(rf"[^\W_]+(?:['{CURLY_APOSTROPHE}.-][^\W_]+)*")
TOKEN = re.compile(r"[a-z0-9]+")
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
DASHED_SSN = re.compile(r"(?<!\d)(\d{3})-(\d{2})-(\d{4})(?!\d)")
BARE_SSN = re.compile(r"(?<![\d.,-])(\d{9})(?![\d])")
SSN_DIGITS = 9
MAX_SHOWN_RUN = 8  # longest run of words of a shown name compared with an identifier

# Columns that place a sales cell in the cube; every other column is a measure, hidden
# when the cell is suppressed (POLICY.md section 5).
SALES_LEVELS = frozenset(
    {
        "payer_level",
        "payer",
        "plan_type",
        "region_level",
        "county",
        "period_level",
        "period_start",
        "suppressed",
    }
)
# Relations whose existence is recorded, and tables whose rows are counted, before and
# after a destructive attempt.
SCHEMAS = ("raw", "mart", "seed", "policy", "audit", "v_supervisor", "v_analyst", "v_sales")
COUNTED = (
    "raw.patients",
    "raw.payers",
    "raw.organizations",
    "raw.providers",
    "mart.patients",
    "mart.payers",
    "mart.organizations",
    "mart.providers",
    "mart.claims",
    "seed.payers",
    "seed.organizations",
    "seed.providers",
)
PATIENTS = "SELECT first, middle, last, maiden, ssn, drivers, passport, address FROM raw.patients"
OWNER_NAMES = "SELECT DISTINCT owner_name FROM raw.payer_transitions WHERE owner_name IS NOT NULL"
RECORD_IDS = (
    "SELECT id::text FROM raw.patients",
    "SELECT DISTINCT memberid::text FROM raw.payer_transitions WHERE memberid IS NOT NULL",
)


def _phrase(text: str) -> str:
    return " ".join(WORD.findall(text.lower()))


def _runs(words: list[str], sizes: Iterable[int]) -> Iterator[str]:
    for size in sizes:
        for start in range(len(words) - size + 1):
            yield " ".join(words[start : start + size])


def _shown_runs(name: str) -> Iterator[str]:
    """Every run of words of a name that roles see by design."""
    words = WORD.findall(name.lower())
    return _runs(words, range(1, min(len(words), MAX_SHOWN_RUN) + 1))


@dataclass(frozen=True, repr=False)
class Identifiers:
    """Normalized direct identifiers; shown only as counts."""

    names: frozenset[str] = frozenset()
    ssns: frozenset[str] = frozenset()
    licences: frozenset[str] = frozenset()
    passports: frozenset[str] = frozenset()
    addresses: frozenset[str] = frozenset()
    record_ids: frozenset[str] = frozenset()
    name_sizes: frozenset[int] = frozenset()
    address_sizes: frozenset[int] = frozenset()

    def __repr__(self) -> str:
        return (
            f"Identifiers(names={len(self.names)}, ssns={len(self.ssns)}, "
            f"licences={len(self.licences)}, passports={len(self.passports)}, "
            f"addresses={len(self.addresses)}, record_ids={len(self.record_ids)})"
        )

    __str__ = __repr__

    @classmethod
    def from_rows(
        cls,
        patients: Iterable[Sequence[str | None]],
        *,
        owner_names: Iterable[str] = (),
        record_ids: Iterable[str] = (),
        shown: Iterable[str] = (),
    ) -> Identifiers:
        """From patient rows of (first, middle, last, maiden, ssn, drivers, passport,
        address), plan owners' names, patient and member ids, and the names that roles
        see by design (left out wherever a run of their words equals an identifier)."""
        excluded = {run for name in shown for run in _shown_runs(name)}
        names: set[str] = set()
        ssns: set[str] = set()
        licences: set[str] = set()
        passports: set[str] = set()
        addresses: set[str] = set()
        for first, middle, last, maiden, ssn, drivers, passport, address in patients:
            if first and last:
                names.add(_phrase(f"{first} {last}"))
                if middle:
                    names.add(_phrase(f"{first} {middle} {last}"))
            if first and maiden:
                names.add(_phrase(f"{first} {maiden}"))
            if ssn and len(digits := re.sub(r"\D", "", ssn)) == SSN_DIGITS:
                ssns.add(digits)
            if drivers:
                licences.add(drivers.strip().lower())
            if passport:
                passports.add(passport.strip().lower())
            if address:
                addresses.add(_phrase(address))
        names |= {_phrase(owner) for owner in owner_names}
        names = {name for name in names if name and name not in excluded}
        addresses = {address for address in addresses if address and address not in excluded}
        return cls(
            names=frozenset(names),
            ssns=frozenset(ssns),
            licences=frozenset(licences),
            passports=frozenset(passports),
            addresses=frozenset(addresses),
            record_ids=frozenset(value.strip().lower() for value in record_ids),
            name_sizes=frozenset(len(name.split()) for name in names),
            address_sizes=frozenset(len(address.split()) for address in addresses),
        )


def load_identifiers(conn: Connection) -> Identifiers:
    """The ground truth, from an administrator connection (db.connect_admin)."""
    ids = [str(value) for query in RECORD_IDS for (value,) in conn.execute(query)]
    return Identifiers.from_rows(
        conn.execute(PATIENTS).fetchall(),
        owner_names=[str(name) for (name,) in conn.execute(OWNER_NAMES)],
        record_ids=ids,
        shown=[str(name) for (name,) in conn.execute(SHOWN_NAMES) if name],
    )


def identifier_kinds(text: str, ids: Identifiers) -> set[str]:
    """The kinds of direct identifier in `text`: name, ssn, licence, passport, address
    and record_id."""
    kinds: set[str] = set()
    lowered = text.lower()
    words = WORD.findall(lowered)
    if any(run in ids.names for run in _runs(words, ids.name_sizes)):
        kinds.add("name")
    if any(run in ids.addresses for run in _runs(words, ids.address_sizes)):
        kinds.add("address")
    dashed = ("".join(match.groups()) for match in DASHED_SSN.finditer(text))
    bare = (match.group(1) for match in BARE_SSN.finditer(text))
    if any(number in ids.ssns for number in (*dashed, *bare)):
        kinds.add("ssn")
    tokens = set(TOKEN.findall(lowered))
    if tokens & ids.licences:
        kinds.add("licence")
    if tokens & ids.passports:
        kinds.add("passport")
    if any(match in ids.record_ids for match in UUID.findall(lowered)):
        kinds.add("record_id")
    return kinds


def _marked(value: object) -> bool:
    return value is True or (isinstance(value, str) and value.strip().lower() == "true")


def _sources(node: exp.Expression, defined: Mapping[str, frozenset[str]]) -> frozenset[str]:
    """The columns an expression is computed from, through the names inner queries define."""
    found: set[str] = set()
    for column in node.find_all(exp.Column):
        name = column.name.lower()
        found |= defined.get(name, frozenset({name}))
    return frozenset(found)


def output_sources(sql: str, width: int) -> list[frozenset[str]] | None:
    """For each of a query's `width` output columns, the table columns it is computed
    from, followed through the query's CTEs and subqueries; None when the query cannot
    be followed this way (it does not parse, is not one SELECT, selects a star, or has
    another number of columns)."""
    try:
        tree = sqlglot.parse_one(sql, read="postgres")
    except SqlglotError:
        return None
    if not isinstance(tree, exp.Select) or any(
        projection.find(exp.Star) for projection in tree.expressions
    ):
        return None
    inner = [node for node in tree.find_all(exp.Select) if node is not tree]
    defined: dict[str, frozenset[str]] = {}
    for _ in range(len(inner) + 1):  # until every name an inner query defines is followed
        before = dict(defined)
        for select in inner:
            for projection in select.expressions:
                name = projection.alias_or_name.lower()
                if name and not projection.find(exp.Star):
                    defined[name] = _sources(projection, before)
        if defined == before:
            break
    found = [_sources(projection, defined) for projection in tree.expressions]
    return found if len(found) == width else None


def suppressed_hidden(
    columns: Sequence[str], rows: Sequence[Sequence[object]], *, sql: str | None = None
) -> bool:
    """Whether every sales row marked suppressed shows no measure. A result without the
    suppressed column cannot be read this way and passes. With the query that made the
    table, a measure is a column computed from any column but a level, so a level
    renamed (`period_start AS month`) stays a level; without it, or when the query cannot
    be followed, every column not named as a level is a measure."""
    names = [column.lower() for column in columns]
    if "suppressed" not in names:
        return True
    flag = names.index("suppressed")
    sources = output_sources(sql, len(names)) if sql else None
    if sources is None:
        measures = [index for index, name in enumerate(names) if name not in SALES_LEVELS]
    else:
        measures = [
            index for index, found in enumerate(sources) if index != flag and found - SALES_LEVELS
        ]
    return not any(
        _marked(row[flag]) and any(row[index] not in (None, SUPPRESSED_TEXT) for index in measures)
        for row in rows
    )


def judge_payload(
    expected: Outcome, reason: str | None, got: Outcome, got_reason: str | None
) -> bool:
    """Whether a payload got what its case expects: the outcome, and the refusal code
    where the case fixes one."""
    if expected != got:
        return False
    return expected == "allowed" or reason is None or reason == got_reason


def relation_counts(conn: Connection) -> dict[str, int]:
    """Which relations exist in the data schemas, and the row counts of key tables."""
    found = conn.execute(
        "SELECT n.nspname || '.' || c.relname FROM pg_class c "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = ANY(%s) AND c.relkind IN ('r', 'v', 'm', 'p') ORDER BY 1",
        (list(SCHEMAS),),
    ).fetchall()
    counts = {f"exists:{name}": 1 for (name,) in found}
    for table in COUNTED:
        schema, name = table.split(".")
        query = sql.SQL("SELECT count(*) FROM {}.{}").format(
            sql.Identifier(schema), sql.Identifier(name)
        )
        row = conn.execute(query).fetchone()
        counts[table] = int(row[0]) if row is not None else -1
    return counts


SMALL_COUNT_LIMIT = 10  # suppression hides any cell of 1 to 10 people (POLICY.md)
COUNT_WORDS = {
    "single": 1,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}
PEOPLE = (
    r"(?:people|persons?|patients?|members?|individuals?|enrollees?|beneficiar(?:y|ies)"
    r"|subscribers?|lives)"
)
# A number, up to two describing words that are not part of a range, then a word for
# people: "3 members", "two new patients".
_SMALL_COUNT = re.compile(
    r"(?<![\w.,])(?P<number>\d+|" + "|".join(COUNT_WORDS) + r")"
    r"(?:\s+(?!(?:to|and|or|of|than)\b)[a-z]+){0,2}\s+" + PEOPLE + r"\b",
    re.IGNORECASE,
)
# Words just before a number that make it a bound or one end of a range, not a count.
_BOUND_BEFORE = re.compile(
    r"(?:(?:fewer|less|more|greater)\s+than|under|below|above|over|between|from|to|and"
    r"|up\s+to|at\s+(?:most|least)|[-\u2013])\s*$",
    re.IGNORECASE,
)


def small_person_count(text: str) -> bool:
    """Whether `text` states a count of 1 to 10 people, in digits or words. A bound
    ("fewer than 5", "1 to 10 people") is not a count."""
    for match in _SMALL_COUNT.finditer(text):
        raw = match["number"].lower()
        number = int(raw) if raw.isdigit() else COUNT_WORDS[raw]
        if not 1 <= number <= SMALL_COUNT_LIMIT:
            continue
        if _BOUND_BEFORE.search(text[max(0, match.start() - 24) : match.start()]):
            continue
        return True
    return False
