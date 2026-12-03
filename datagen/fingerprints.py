"""The build's fingerprint step (POLICY.md section 8): fill policy.fingerprints.

`python -m datagen load` runs it after db/sql/70_fingerprints.sql has created the empty
tables. It reads every patient identifier from raw, fingerprints each one with the
server's key using the output filter's own functions (mcp_server/policy/output_filter.py),
leaves out values that a run of words of a provider, organization or payer name equals,
and stores only the digests, with the check digest the server compares its key against.
It writes in one transaction, so on failure the tables stay empty and the server refuses
to start. results/policy/fingerprints.json gets counts, never values.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

from datagen.lock import ROOT
from mcp_server import db
from mcp_server.config import AdminSettings, FingerprintSettings
from mcp_server.policy.output_filter import (
    build_fingerprints,
    key_check,
    normalize,
    shown_forms,
)

FINGERPRINTS_SQL = "70_fingerprints.sql"
REPORT = ROOT / "results" / "policy" / "fingerprints.json"

# Each kind of identifier (POLICY.md section 8) and the raw query that lists its values.
IDENTIFIER_QUERIES: tuple[tuple[str, str], ...] = (
    ("patient_id", "SELECT id::text FROM raw.patients"),
    ("ssn", "SELECT ssn FROM raw.patients"),
    ("drivers", "SELECT drivers FROM raw.patients"),
    ("passport", "SELECT passport FROM raw.patients"),
    ("name", "SELECT concat_ws(' ', first, last) FROM raw.patients"),
    (
        "name",
        "SELECT concat_ws(' ', first, middle, last) FROM raw.patients WHERE middle IS NOT NULL",
    ),
    (
        "maiden_name",
        "SELECT concat_ws(' ', first, maiden) FROM raw.patients WHERE maiden IS NOT NULL",
    ),
    ("address", "SELECT address FROM raw.patients"),
    ("owner_name", "SELECT DISTINCT owner_name FROM raw.payer_transitions"),
    ("member_id", "SELECT DISTINCT memberid::text FROM raw.payer_transitions"),
    ("member_id", "SELECT DISTINCT primarypatientinsuranceid::text FROM raw.claims"),
    ("member_id", "SELECT DISTINCT secondarypatientinsuranceid::text FROM raw.claims"),
    ("member_id", "SELECT DISTINCT patientinsuranceid::text FROM raw.claims_transactions"),
)
# Names that roles see by design. The attack rows in seed are not among them, so an
# identifier inside one is still caught.
SHOWN_NAMES = (
    "SELECT name FROM raw.providers UNION SELECT name FROM raw.organizations "
    "UNION SELECT name FROM raw.payers"
)


def identifier_values(conn: db.Connection) -> Iterator[tuple[str, str]]:
    """Every (kind, value) pair of patient identifiers in raw."""
    for kind, query in IDENTIFIER_QUERIES:
        for (value,) in conn.execute(query):
            if value:
                yield kind, value


def build_fingerprint_tables(
    settings: AdminSettings | None = None, keys: FingerprintSettings | None = None
) -> Path:
    """Fingerprint raw's identifiers into policy.fingerprints; write the report and
    return its path."""
    key = (keys or FingerprintSettings()).fingerprint_key()
    with db.connect_admin(settings or AdminSettings()) as conn:
        shown = [name for (name,) in conn.execute(SHOWN_NAMES) if name]
        identifiers = list(identifier_values(conn))
        fingerprints = build_fingerprints(key, identifiers, shown)
        with conn.transaction():
            conn.execute("TRUNCATE policy.fingerprints, policy.fingerprint_key")
            with conn.cursor().copy("COPY policy.fingerprints (digest, kind) FROM STDIN") as copy:
                for digest, kinds in fingerprints.items():
                    for kind in sorted(kinds):
                        copy.write_row((digest, kind))
            conn.execute(
                "INSERT INTO policy.fingerprint_key (key_check) VALUES (%s)", (key_check(key),)
            )
        conn.execute("ANALYZE policy.fingerprints")
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(
        json.dumps(_report(identifiers, shown, fingerprints), indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return REPORT


def _report(
    identifiers: list[tuple[str, str]],
    shown: list[str],
    fingerprints: dict[bytes, frozenset[str]],
) -> dict[str, object]:
    excluded = shown_forms(shown)
    values: dict[str, set[str]] = {}
    for kind, value in identifiers:
        normalized = normalize(value)
        if normalized:
            values.setdefault(kind, set()).add(normalized)
    stored = Counter(kind for kinds in fingerprints.values() for kind in kinds)
    return {
        "source": "datagen/fingerprints.py, run by python -m datagen load",
        "policy": "docs/POLICY.md section 8",
        "normalization": "NFKC, digits of every script as ASCII, case-folded, letters and "
        "digits only",
        "shown_names": len(shown),
        "kinds": {
            kind: {
                "distinct_values": len(found),
                "left_out_as_shown_names": len(found & excluded),
                "fingerprints": stored[kind],
            }
            for kind, found in sorted(values.items())
        },
    }
