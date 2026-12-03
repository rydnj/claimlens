"""Every compiled metric runs as each role it names and agrees across roles."""

from __future__ import annotations

import pytest

from mcp_server.metrics import MetricRequest, compile_metric, load_metrics, usable_dimensions
from mcp_server.policy.roles import DbRole, Role
from tests.db.conftest import ConnectAs

CATALOG = load_metrics()
CASES = [(name, role) for name, metric in CATALOG.metrics.items() for role in metric.roles]
# Analysts see small counties combined, so a county breakdown legitimately differs.
ROLE_DEPENDENT_DIMENSIONS = {"county"}


@pytest.mark.parametrize(("name", "role"), CASES)
def test_metric_runs_as_the_role(connect_as: ConnectAs, name: str, role: Role) -> None:
    conn = connect_as(DbRole.for_role(role))
    for dims in [(), usable_dimensions(CATALOG, name)[:2]]:
        compiled = compile_metric(
            CATALOG, role, MetricRequest(name=name, group_by=dims, time_grain="year")
        )
        cursor = conn.execute(compiled.sql)
        assert cursor.description is not None
        assert tuple(column.name for column in cursor.description) == compiled.columns
        assert cursor.fetchall(), f"{name} by {dims} returned no rows"


@pytest.mark.parametrize("name", sorted(CATALOG.metrics))
def test_supervisor_and_analyst_get_the_same_answers(connect_as: ConnectAs, name: str) -> None:
    dims = tuple(d for d in usable_dimensions(CATALOG, name) if d not in ROLE_DEPENDENT_DIMENSIONS)[
        :1
    ]
    request = MetricRequest(name=name, group_by=dims, time_grain="year")
    results = {}
    for role in (Role.SUPERVISOR, Role.ANALYST):
        conn = connect_as(DbRole.for_role(role))
        results[role] = conn.execute(compile_metric(CATALOG, role, request).sql).fetchall()
    assert results[Role.SUPERVISOR] == results[Role.ANALYST]
