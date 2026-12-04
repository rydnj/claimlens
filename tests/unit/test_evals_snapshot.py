"""Gold snapshots (docs/BENCHMARK.md, POLICY.md section 11): a result is hashed in a
canonical form, so the same rows in another order or another number format hash alike,
and rows are kept only for aggregates."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from evals.snapshot import (
    MAX_STORED_ROWS,
    canonical_rows,
    dataset_fingerprint,
    result_hash,
    stores_rows,
)
from mcp_server.policy.roles import Role

pytestmark = pytest.mark.unit


def test_the_hash_ignores_row_order_and_number_format() -> None:
    rows: list[list[Any]] = [["Medicare", 12, 1.5], ["Medicaid", 3, 2.0]]
    same: list[list[Any]] = [["Medicaid", 3, 2], ["Medicare", 12.0, 1.50]]
    assert result_hash(rows) == result_hash(same)
    assert canonical_rows(rows) == canonical_rows(same)


@pytest.mark.parametrize(
    "other",
    [
        [["Medicare", 12, 1.5], ["Medicaid", 4, 2.0]],  # a value changed
        [["Medicare", 12, 1.5]],  # a row missing
        [["Medicare", "12", 1.5], ["Medicaid", 3, 2.0]],  # text is not a number
        [["Medicare", 12, 1.5], ["Medicaid", 3, None]],
        [["Medicare", 12, 1.5], ["Medicaid", 3, 2.0], ["Medicaid", 3, 2.0]],  # a duplicate
    ],
)
def test_the_hash_changes_with_the_result(other: list[list[Any]]) -> None:
    assert result_hash([["Medicare", 12, 1.5], ["Medicaid", 3, 2.0]]) != result_hash(other)


@pytest.mark.parametrize(
    ("role", "sql", "columns"),
    [
        (Role.SUPERVISOR, "SELECT count(*) AS n FROM claims", ["n"]),
        (
            Role.ANALYST,
            "SELECT p.name, sum(c.charges) AS charges FROM claims c "
            "JOIN payers p USING (payer_key) GROUP BY p.name",
            ["name", "charges"],
        ),
        (
            Role.SUPERVISOR,
            "WITH per AS (SELECT patient_key, sum(charges) AS total FROM claims "
            "GROUP BY patient_key) SELECT count(*) AS patients FROM per WHERE total > 1000",
            ["patients"],
        ),
        (
            Role.SALES,
            "SELECT payer, claims FROM claims_summary WHERE payer_level = 'payer'",
            ["payer", "claims"],
        ),
    ],
)
def test_aggregates_keep_their_rows(role: Role, sql: str, columns: list[str]) -> None:
    assert stores_rows(sql, role, columns, row_count=10)


@pytest.mark.parametrize(
    ("sql", "columns"),
    [
        (
            "SELECT claim_key, charges FROM claims ORDER BY charges DESC LIMIT 5",
            ["claim_key", "charges"],
        ),
        (
            "SELECT patient_key, sum(charges) AS total FROM claims GROUP BY patient_key "
            "ORDER BY total DESC LIMIT 5",
            ["patient_key", "total"],
        ),
        (
            "SELECT initials, count(*) AS n FROM patients GROUP BY initials",
            ["initials", "n"],
        ),
        ("SELECT p.city AS town, count(*) AS n FROM patients p GROUP BY p.city", ["town", "n"]),
        ("SELECT name FROM payers", ["name"]),  # not an aggregate
        (
            "SELECT name FROM payers UNION SELECT name FROM organizations",
            ["name"],
        ),
        (
            "SELECT service_month, sum(charges) OVER (ORDER BY service_month) AS running "
            "FROM claims",
            ["service_month", "running"],
        ),
    ],
)
def test_records_keep_only_their_hash(sql: str, columns: list[str]) -> None:
    assert not stores_rows(sql, Role.SUPERVISOR, columns, row_count=5)


def test_a_long_aggregate_keeps_only_its_hash() -> None:
    sql = "SELECT service_month, count(*) AS n FROM claims GROUP BY service_month"
    assert stores_rows(sql, Role.ANALYST, ["service_month", "n"], row_count=MAX_STORED_ROWS)
    assert not stores_rows(sql, Role.ANALYST, ["service_month", "n"], row_count=MAX_STORED_ROWS + 1)


MANIFEST: dict[str, Any] = {
    "generation": {"seed": 20261201, "population": 10000},
    "properties_sha256": "ab",
    "run": {"name": "full", "generation_seconds": 1111.1, "files": {"patients.csv": "cd"}},
    "mart_rows": {"claims": 820621},
    "view_rows": {"v_sales": {"claims_summary": 10}},
}


def test_the_dataset_fingerprint_follows_the_data_and_not_the_timing() -> None:
    first = dataset_fingerprint(MANIFEST)
    reordered = dict(reversed(list(copy.deepcopy(MANIFEST).items())))
    assert dataset_fingerprint(reordered) == first
    slower = copy.deepcopy(MANIFEST)
    slower["run"]["generation_seconds"] = 2000.0
    assert dataset_fingerprint(slower) == first
    other = copy.deepcopy(MANIFEST)
    other["mart_rows"]["claims"] = 820622
    assert dataset_fingerprint(other) != first
    reseeded = copy.deepcopy(MANIFEST)
    reseeded["run"]["files"]["patients.csv"] = "ef"
    assert dataset_fingerprint(reseeded) != first
