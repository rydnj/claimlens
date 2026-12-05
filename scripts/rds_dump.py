"""Make the dump the RDS loader restores (db/rds/load.py; docs/plans/phase-7.md, section
5), and record what it holds in results/deploy/rds_dump.json.

pg_dump runs inside the local Postgres container as its admin, as the build does (D9),
and leaves out:

- the raw schema, so the cloud never holds the raw records;
- the seed schema, whose labeled attack rows the mart has already merged and whose keys
  point into raw;
- the ext schema and its pgcrypto, which the admin owns here and the loader makes there;
- the local audit log's rows (its tables stay, empty).

Owners and grants stay in: the loader makes the roles they name before it restores. The
dump goes to data/rds/claimlens.dump, which git ignores. The record holds the dump's
size, its SHA-256 and its table of contents counted by schema, never a row.

    uv run python -m scripts.rds_dump
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import sys
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DUMP = ROOT / "data" / "rds" / "claimlens.dump"
RECORD = ROOT / "results" / "deploy" / "rds_dump.json"
IN_CONTAINER = "/tmp/claimlens.dump"  # noqa: S108 - inside the Postgres container
EXCLUDED_SCHEMAS = ("raw", "seed", "ext")
EXCLUDED_EXTENSIONS = ("pgcrypto",)
EXCLUDED_TABLE_DATA = ("audit.*",)
COMPRESSION = "zstd"
DUMP_TIMEOUT_S = 3600
STEP_TIMEOUT_S = 600

# pg_dump's entry descriptions of more than one word, longest first: an entry's schema is
# the word after its description.
DESCRIPTIONS = sorted(
    (
        "ACCESS METHOD",
        "BLOB COMMENTS",
        "BLOB METADATA",
        "CHECK CONSTRAINT",
        "DATABASE PROPERTIES",
        "DEFAULT ACL",
        "EVENT TRIGGER",
        "FK CONSTRAINT",
        "FOREIGN DATA WRAPPER",
        "FOREIGN SERVER",
        "FOREIGN TABLE",
        "INDEX ATTACH",
        "LARGE OBJECT",
        "MATERIALIZED VIEW",
        "MATERIALIZED VIEW DATA",
        "OPERATOR CLASS",
        "OPERATOR FAMILY",
        "PROCEDURAL LANGUAGE",
        "PUBLICATION TABLE",
        "PUBLICATION TABLES IN SCHEMA",
        "ROW SECURITY",
        "SECURITY LABEL",
        "SEQUENCE OWNED BY",
        "SEQUENCE SET",
        "SHELL TYPE",
        "TABLE ATTACH",
        "TABLE DATA",
        "TEXT SEARCH CONFIGURATION",
        "TEXT SEARCH DICTIONARY",
        "TEXT SEARCH PARSER",
        "TEXT SEARCH TEMPLATE",
        "USER MAPPING",
    ),
    key=len,
    reverse=True,
)
DATA_DESCRIPTIONS = frozenset({"TABLE DATA", "MATERIALIZED VIEW DATA", "SEQUENCE SET", "BLOBS"})
TOC_LINE = re.compile(r"\d+; \d+ \d+ (?P<rest>\S.*)")


def pg_dump_args(target: str) -> list[str]:
    """pg_dump's options, after the admin's user and database."""
    return [
        "--format=custom",
        f"--compress={COMPRESSION}",
        "--no-tablespaces",
        *(f"--exclude-schema={schema}" for schema in EXCLUDED_SCHEMAS),
        *(f"--exclude-extension={name}" for name in EXCLUDED_EXTENSIONS),
        *(f"--exclude-table-data={pattern}" for pattern in EXCLUDED_TABLE_DATA),
        f"--file={target}",
    ]


def _entry(rest: str) -> tuple[str, str]:
    """An entry's description and schema. A schema's own entries (the schema, and a
    comment or grant on it) count under it; an entry in no schema counts under '-'."""
    description = next(
        (known for known in DESCRIPTIONS if rest.startswith(known + " ")),
        rest.split(" ", 1)[0],
    )
    words = rest[len(description) :].split()
    schema = words[0] if words else "-"
    if schema == "-" and description == "SCHEMA" and words[1:]:
        schema = words[1]
    elif schema == "-" and words[1:2] == ["SCHEMA"] and words[2:]:
        schema = words[2]
    return description, schema


def toc_counts(listing: str) -> tuple[dict[str, int], dict[str, int]]:
    """The entries of a `pg_restore -l` listing counted by schema, and its data entries
    alone; lines that begin with ';' are comments or entries left out."""
    every: Counter[str] = Counter()
    data: Counter[str] = Counter()
    for line in listing.splitlines():
        found = TOC_LINE.match(line)
        if found is None:
            continue
        description, schema = _entry(found["rest"].rstrip())
        every[schema] += 1
        if description in DATA_DESCRIPTIONS:
            data[schema] += 1
    return dict(sorted(every.items())), dict(sorted(data.items()))


def _in_postgres(docker: str, script: str, *args: str, timeout: float) -> str:
    """Run `script` with sh inside the Postgres container; its stdout."""
    done = subprocess.run(  # noqa: S603 - fixed argv, no shell on this side
        [docker, "compose", "exec", "-T", "postgres", "sh", "-c", script, "sh", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if done.returncode != 0:
        raise SystemExit(f"in the Postgres container: {done.stderr.strip()[-500:]}")
    return done.stdout


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def main() -> int:
    docker = shutil.which("docker")
    if docker is None:
        print("docker is not on PATH", file=sys.stderr)
        return 2
    started = time.monotonic()
    _in_postgres(
        docker,
        'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" "$@"',
        *pg_dump_args(IN_CONTAINER),
        timeout=DUMP_TIMEOUT_S,
    )
    seconds = round(time.monotonic() - started, 1)
    try:
        listing = _in_postgres(docker, 'pg_restore -l "$1"', IN_CONTAINER, timeout=STEP_TIMEOUT_S)
        version = _in_postgres(docker, "pg_dump --version", timeout=STEP_TIMEOUT_S).strip()
        DUMP.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(  # noqa: S603 - fixed argv
            [docker, "compose", "cp", f"postgres:{IN_CONTAINER}", str(DUMP)],
            cwd=ROOT,
            capture_output=True,
            timeout=STEP_TIMEOUT_S,
            check=True,
        )
    finally:
        _in_postgres(docker, 'rm -f "$1"', IN_CONTAINER, timeout=STEP_TIMEOUT_S)
    by_schema, data_by_schema = toc_counts(listing)
    record = {
        "made_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "pg_dump": version,
        "file": DUMP.relative_to(ROOT).as_posix(),
        "format": "custom",
        "compression": COMPRESSION,
        "excluded_schemas": list(EXCLUDED_SCHEMAS),
        "excluded_extensions": list(EXCLUDED_EXTENSIONS),
        "excluded_table_data": list(EXCLUDED_TABLE_DATA),
        "bytes": DUMP.stat().st_size,
        "sha256": sha256_of(DUMP),
        "seconds": seconds,
        "entries": sum(by_schema.values()),
        "entries_by_schema": by_schema,
        "data_entries_by_schema": data_by_schema,
        "audit_data_entries": data_by_schema.get("audit", 0),
    }
    RECORD.parent.mkdir(parents=True, exist_ok=True)
    RECORD.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(
        f"{record['file']}: {record['bytes']} bytes, {record['entries']} entries in "
        f"{seconds} s; by schema {by_schema}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
