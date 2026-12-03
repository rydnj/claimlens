"""The build's sales step (POLICY.md section 5, D22): audit, repair and publish.

`python -m datagen load` runs it after db/sql/42_v_sales.sql has built and suppressed
the two cubes. It reads them, checks that the in-memory rule reproduces the SQL
suppression, repairs the suppression until the audit finds nothing
(datagen/sales_repair.py), writes the added suppressions back, checks that
mart.suppress_cells would add nothing more, publishes, and writes
results/sales/suppression.json. It runs in one transaction: if any step fails, nothing
is written and the published tables stay empty.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict
from pathlib import Path

import numpy as np
import scipy
from psycopg import sql

from datagen.lock import ROOT
from datagen.sales_audit import MARGIN, Equation, default_workers
from datagen.sales_repair import (
    FAMILY_ORDER,
    SMALL,
    ComplementaryRule,
    CubeCells,
    Round,
    check_rule,
    repair,
)
from datagen.synthea import DatagenError
from mcp_server import db
from mcp_server.config import AdminSettings

SALES_SQL = "42_v_sales.sql"
REPORT = ROOT / "results" / "sales" / "suppression.json"
# Each audited measure and its smallest value in a listed cell (POLICY.md section 5).
CUBE_MEASURES: dict[str, dict[str, float]] = {
    "claims": {
        "claims": 1.0,
        "charges": 0.0,
        "payer_paid": 0.0,
        "patient_paid": 0.0,
        "outstanding": 0.0,
    },
    "membership": {"member_months": 1.0},
}
REASONS = ("primary", "complementary", "audit")


def read_cube(conn: db.Connection, name: str) -> CubeCells:
    """One cube's cells, people, true measures, equations and suppression, from mart."""
    measures = list(CUBE_MEASURES[name])
    query = sql.SQL(
        "SELECT cell_id, people, reason, {} FROM mart.sales_cells WHERE cube = %s ORDER BY cell_id"
    ).format(sql.SQL(", ").join(map(sql.Identifier, measures)))
    people: dict[int, int] = {}
    values: dict[int, dict[str, float]] = {}
    reasons: dict[int, str] = {}
    for cell, count, reason, *measured in conn.execute(query, (name,)):
        people[cell] = count
        values[cell] = {m: float(v) for m, v in zip(measures, measured, strict=True)}
        if reason is not None:
            reasons[cell] = reason
    children: dict[tuple[int, int], list[int]] = defaultdict(list)
    members = conn.execute(
        "SELECT e.family, e.eq_id, e.cell_id FROM mart.sales_equations e "
        "JOIN mart.sales_cells c USING (cell_id) "
        "WHERE c.cube = %s AND NOT e.is_parent ORDER BY e.family, e.eq_id, e.cell_id",
        (name,),
    )
    for family, eq_id, cell in members:
        children[(family, eq_id)].append(cell)
    equations = [
        Equation(FAMILY_ORDER[family - 1], eq_id, tuple(kids))
        for (family, eq_id), kids in children.items()
    ]
    return CubeCells(name, equations, people, values, dict(CUBE_MEASURES[name]), reasons)


def write_reasons(
    conn: db.Connection, name: str, before: Mapping[int, str], after: Mapping[int, str]
) -> None:
    """Suppress in mart the cells the repair added, with their reasons."""
    for reason in ("audit", "complementary"):
        cells = sorted(cell for cell, why in after.items() if why == reason and cell not in before)
        if not cells:
            continue
        updated = conn.execute(
            "UPDATE mart.sales_cells SET suppressed = true, reason = %s "
            "WHERE cube = %s AND cell_id = ANY(%s) AND NOT suppressed",
            (reason, name, cells),
        ).rowcount
        if updated != len(cells):
            raise DatagenError(f"{name}: meant to suppress {len(cells)} cells, did {updated}")


def audited_digest(cubes: Iterable[CubeCells]) -> str:
    """What mart.sales_suppression_digest() gives for the suppression these cubes hold:
    SHA-256 of every cell's id and t or f for suppressed, in cell order."""
    marks = sorted((cell, cell in cube.reasons) for cube in cubes for cell in cube.people)
    text = ",".join(f"{cell}:{'t' if suppressed else 'f'}" for cell, suppressed in marks)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def build_sales(
    settings: AdminSettings | None = None,
    *,
    workers: int | None = None,
    log: Callable[[str], None] = print,
) -> Path:
    """Audit, repair and publish both sales cubes; write the report and return its path."""
    cubes: dict[str, object] = {}
    repaired: list[tuple[CubeCells, dict[int, str]]] = []
    with db.connect_admin(settings or AdminSettings()) as conn:
        for name in CUBE_MEASURES:
            cube = read_cube(conn, name)
            if "audit" in cube.reasons.values():
                raise DatagenError("the sales cubes were repaired already; rebuild from step 42")
            rule = ComplementaryRule(cube.equations, cube.people)
            check_rule(cube, rule)
            before = dict(cube.reasons)
            rounds = repair(
                cube, rule, workers=default_workers() if workers is None else workers, log=log
            )
            repaired.append((cube, before))
            cubes[name] = _summary(cube, before, rounds)
        # The admin connection autocommits; the writes and the publish are one transaction.
        with conn.transaction():
            for cube, before in repaired:
                write_reasons(conn, cube.name, before, cube.reasons)
            again = conn.execute(
                "SELECT mart.suppress_cells('mart.sales_cells', 'mart.sales_equations')"
            ).fetchone()
            if again != (1,):
                raise DatagenError(
                    "mart.suppress_cells would still change the repaired suppression"
                )
            # publish_sales refuses any suppression but the one these cubes hold.
            conn.execute("DELETE FROM mart.sales_audited")
            conn.execute(
                "INSERT INTO mart.sales_audited (digest) VALUES (%s)",
                (audited_digest(cube for cube, _ in repaired),),
            )
            conn.execute("SELECT mart.publish_sales()")
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(_report(cubes), indent=2) + "\n", encoding="utf-8", newline="\n")
    return REPORT


def _summary(cube: CubeCells, before: Mapping[int, str], rounds: list[Round]) -> dict[str, object]:
    cells = len(cube.people)

    def counts(reasons: Mapping[int, str]) -> dict[str, object]:
        by_reason = Counter(reasons.values())
        return {
            "published": cells - len(reasons),
            "suppressed": {reason: by_reason[reason] for reason in REASONS},
            "suppressed_share": round(len(reasons) / cells, 4),
        }

    return {
        "cells": cells,
        **counts(cube.reasons),
        "before_repair": counts(before),
        "repair_rounds": [asdict(r) for r in rounds],
    }


def _report(cubes: dict[str, object]) -> dict[str, object]:
    return {
        "source": "datagen/sales_cube.py, run by python -m datagen load",
        "policy": "docs/POLICY.md section 5",
        "primary_when_people_at_most": SMALL,
        "primary_range_margin": MARGIN,
        "protected_from_exact_values": "every suppressed cell",
        "solver": {"scipy": str(scipy.__version__), "numpy": np.__version__},
        "cubes": cubes,
    }
