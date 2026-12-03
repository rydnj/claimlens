"""The ten hand-checked metrics stay as the owner signed them off (docs/METRICS_CHECK.md).

The owner compared each metric with an independent query on raw and signed off on
2026-12-03 (results/metrics/owner_signoff.json, DECISIONS.md D98). These tests pin that
sign-off: the record on file is the one signed off, the database holds the run it was
made on, and each metric still compiles to the same SQL and returns the same rows when
run as its role's own login.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from mcp_server import db
from mcp_server.metrics import MetricRequest, compile_metric, load_metrics
from mcp_server.policy.roles import DbRole, Role
from scripts.metrics_check import RESULTS, SIGNOFF, jsonable, signed_off
from tests.db.conftest import ConnectAs

REPORT: dict[str, Any] = json.loads(RESULTS.read_text(encoding="utf-8"))
SIGNED: dict[str, Any] = json.loads(SIGNOFF.read_text(encoding="utf-8"))
CATALOG = load_metrics()


def test_every_check_on_record_is_signed_off_as_it_stands() -> None:
    numbers = [check["number"] for check in REPORT["checks"]]
    assert numbers == list(range(1, 11))
    assert sorted(SIGNED["checks"], key=int) == [str(number) for number in numbers]
    assert [c["number"] for c in REPORT["checks"] if not signed_off(c, SIGNED)] == []


def test_the_database_holds_the_run_the_checks_were_made_on(admin: db.Connection) -> None:
    row = admin.execute("SELECT run FROM raw.load_info").fetchone()
    assert row is not None
    assert row[0] == REPORT["run"] == SIGNED["run"]


@pytest.mark.parametrize(
    "check", REPORT["checks"], ids=lambda c: f"{c['number']}-{c['metric']}-{c['role']}"
)
def test_a_signed_off_metric_still_returns_its_signed_off_rows(
    connect_as: ConnectAs, check: dict[str, Any]
) -> None:
    role = Role(check["role"])
    compiled = compile_metric(CATALOG, role, MetricRequest.model_validate(check["request"]))
    assert compiled.sql == check["metric_sql"]  # the metric's definition has not moved
    cursor = connect_as(DbRole.for_role(role)).execute(compiled.sql)
    assert cursor.description is not None
    assert [column.name for column in cursor.description] == check["metric_columns"]
    assert [[jsonable(value) for value in row] for row in cursor.fetchall()] == check["metric_rows"]
