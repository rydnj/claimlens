"""Control 4: the order rows are stored in gives away no key (POLICY.md section 4).

A query without ORDER BY reads a table in the order its rows are stored, so any role can
number the rows it reads with `row_number() OVER ()`. If a table were stored in the order
of another role's key, that number would be the other role's key, and a table stored in
the order of Synthea's ids would number rows by the raw ids that D25 keeps out of reach.
Every table with a row per patient, encounter, claim, line or member month is therefore
stored in a keyed order of its own, which follows no key and no id.

Positions come from `ctid`, the physical place of each row, which is the order a
sequential scan returns.
"""

from __future__ import annotations

import pytest
from psycopg import sql

from mcp_server import db

# The most a correlation may reach by chance: the smallest table has 11,597 rows, for
# which an unrelated order gives a correlation within about 0.01 of zero.
CHANCE = 0.05

PATIENT = "JOIN mart.patients p ON p.patient_id = t.patient_id"
CLAIM = "JOIN mart.claims c ON c.claim_id = t.claim_id"
# (table, the value whose order the storage must not follow, the join that reaches it)
ORDERS = [
    ("patients", "t.patient_key_supervisor", ""),
    ("patients", "t.patient_key_analyst", ""),
    ("patients", "t.patient_id", ""),
    ("encounters", "t.encounter_key_supervisor", ""),
    ("encounters", "t.encounter_key_analyst", ""),
    ("encounters", "t.encounter_id", ""),
    ("encounters", "p.patient_key_supervisor", PATIENT),
    ("encounters", "p.patient_key_analyst", PATIENT),
    ("claims", "t.claim_key_supervisor", ""),
    ("claims", "t.claim_key_analyst", ""),
    ("claims", "t.claim_id", ""),
    ("claims", "p.patient_key_supervisor", PATIENT),
    ("claims", "p.patient_key_analyst", PATIENT),
    ("claim_lines", "c.claim_key_supervisor", CLAIM),
    ("claim_lines", "c.claim_key_analyst", CLAIM),
    ("claim_lines", "t.claim_id", ""),
    *[
        (table, value, PATIENT)
        for table in ("conditions", "procedures", "medications", "member_months")
        for value in ("p.patient_key_supervisor", "p.patient_key_analyst")
    ],
    *[
        (table, "t.patient_id", "")
        for table in ("conditions", "procedures", "medications", "member_months")
    ],
]


@pytest.mark.parametrize(
    ("table", "value", "join"), ORDERS, ids=[f"{table}-{value}" for table, value, _ in ORDERS]
)
def test_no_table_is_stored_in_the_order_of_a_key_or_an_id(
    admin: db.Connection, table: str, value: str, join: str
) -> None:
    query = sql.SQL(
        "SELECT corr(position, rank) FROM ("
        "  SELECT position, rank() OVER (ORDER BY value) AS rank FROM ("
        "    SELECT row_number() OVER (ORDER BY t.ctid) AS position, {value} AS value"
        "    FROM {table} t {join}"
        "  ) stored"
        ") ranked"
    ).format(
        value=sql.SQL(value),
        table=sql.Identifier("mart", table),
        join=sql.SQL(join),
    )
    row = admin.execute(query).fetchone()
    assert row is not None
    (correlation,) = row
    assert abs(correlation) < CHANCE, f"mart.{table} is stored in the order of {value}"
