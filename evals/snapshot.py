"""Gold snapshots (docs/BENCHMARK.md section 2; POLICY.md section 11).

A snapshot records what an item's gold query returned when it was made: the columns, the
row count, a hash of the rows and the dataset it ran on. The hash is order-insensitive
and reads every number by its value, so 12, 12.0 and 12.00 hash alike while the text
"12" does not. Phase 5 reruns gold live and compares the agent's result within 0.5%;
the hash shows that the database is the one the items were reviewed against.

Rows are written to the repository only for an aggregate small enough to read: never
patient-level rows (POLICY.md section 11). Every sales table is a summary already.
"""

from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any

import sqlglot
from pydantic import BaseModel, ConfigDict
from sqlglot import exp
from sqlglot.errors import ParseError

from mcp_server.policy.roles import Role
from mcp_server.tools import Cell

MAX_STORED_ROWS = 50
# Output columns that name a record or a person, in any role's tables
# (mcp_server/policy/role_columns.yaml); a result with one keeps only its hash.
RECORD_COLUMNS = frozenset(
    {
        "patient_key",
        "encounter_key",
        "claim_key",
        "line_no",
        "initials",
        "city",
        "zip",
        "zip3",
        "start_at",
        "stop_at",
        "service_at",
        "performed_at",
        "onset_date",
        "resolved_date",
    }
)
# Manifest fields that change from one build to the next without the data changing.
VOLATILE = {"run": ("generation_seconds",)}


class Snapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    item_sha256: str
    columns: tuple[tuple[str, str], ...]
    row_count: int
    truncated: bool
    suppressed_cells: int
    result_sha256: str
    rows: tuple[tuple[Cell, ...], ...] | None = None  # aggregates only
    dataset: str
    made_on: dt.date


def _number(value: int | float) -> object:
    if isinstance(value, float) and not math.isfinite(value):
        return {"n": repr(value)}
    number = Decimal(repr(value)) if isinstance(value, float) else Decimal(value)
    if number == 0:
        return {"n": "0"}
    return {"n": format(number.normalize(), "f")}


def canonical_cell(value: Cell) -> object:
    """A cell as it is hashed: numbers by value, everything else as it is."""
    if value is None or isinstance(value, bool | str):
        return value
    return _number(value)


def canonical_rows(rows: Sequence[Sequence[Cell]]) -> list[str]:
    """Each row as canonical JSON, sorted, so row order does not matter."""
    return sorted(
        json.dumps(
            [canonical_cell(value) for value in row],
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        for row in rows
    )


def result_hash(rows: Sequence[Sequence[Cell]]) -> str:
    return hashlib.sha256("\n".join(canonical_rows(rows)).encode("utf-8")).hexdigest()


def _aggregated(projection: exp.Expression) -> bool:
    """Whether the projection reduces rows: an aggregate outside any window, and no
    column read outside an aggregate."""
    reduces = any(agg.find_ancestor(exp.Window) is None for agg in projection.find_all(exp.AggFunc))
    bare = any(
        column.find_ancestor(exp.AggFunc) is None or column.find_ancestor(exp.Window) is not None
        for column in projection.find_all(exp.Column)
    )
    return reduces and not bare


def _groups_rows(sql: str) -> bool:
    """Whether the outer query returns groups of rows: grouped by no record column, or
    aggregated as a whole. A set operation, or a query that does not parse, does not."""
    try:
        tree = sqlglot.parse_one(sql, read="postgres")
    except ParseError:
        return False
    if not isinstance(tree, exp.Select):
        return False
    group = tree.args.get("group")
    if group is not None:
        return not any(
            column.name.lower() in RECORD_COLUMNS for column in group.find_all(exp.Column)
        )
    return all(_aggregated(projection) for projection in tree.expressions)


def stores_rows(sql: str, role: Role, columns: Sequence[str], row_count: int) -> bool:
    """Whether a gold result may be committed as rows, not only as its hash."""
    if row_count > MAX_STORED_ROWS:
        return False
    if any(column.lower() in RECORD_COLUMNS for column in columns):
        return False
    return role is Role.SALES or _groups_rows(sql)


def dataset_fingerprint(manifest: Mapping[str, Any]) -> str:
    """A short fingerprint of the dataset manifest (results/dataset/manifest.json),
    without the fields that change between identical builds."""
    data = copy.deepcopy(dict(manifest))
    for section, fields in VOLATILE.items():
        part = data.get(section)
        if isinstance(part, dict):
            for field in fields:
                part.pop(field, None)
    text = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def load_snapshots(path: Path) -> dict[str, Snapshot]:
    """A tier's snapshots by item id; a missing file has none."""
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {key: Snapshot.model_validate(value) for key, value in data["snapshots"].items()}


def save_snapshots(path: Path, tier: str, snapshots: Mapping[str, Snapshot]) -> None:
    """Write a tier's snapshots, sorted by item id, as generated JSON."""
    data = {
        "generated": "by uv run python -m evals gold; do not edit by hand",
        "tier": tier,
        "snapshots": {key: snapshots[key].model_dump(mode="json") for key in sorted(snapshots)},
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, indent=1, ensure_ascii=False, allow_nan=False) + "\n"
    path.write_text(text, encoding="utf-8", newline="\n")
