"""The metrics layer loads, compiles for every role it names, and references only
columns that the role's views expose (Phase 1 test list: Metrics)."""

from __future__ import annotations

import datetime as dt
import itertools
from typing import get_args

import pytest
import sqlglot
from pydantic import ValidationError
from sqlglot import exp
from sqlglot.optimizer.scope import traverse_scope

from datagen.lock import load_lock, read_properties
from mcp_server.metrics import (
    MetricError,
    MetricRequest,
    TimeGrain,
    catalog_for,
    compile_metric,
    load_metrics,
    usable_dimensions,
)
from mcp_server.policy.role_columns import load_role_columns
from mcp_server.policy.roles import Role

CATALOG = load_metrics()
MANIFEST = load_role_columns()
SPEC_METRICS = {
    "claim_count",
    "total_charges",
    "total_payments",
    "outstanding_balance",
    "cost_per_encounter",
    "pmpm_cost",
}
CASES = [
    (name, role) for name, metric in CATALOG.metrics.items() for role in metric.roles
]  # every metric, for every role it names


def _referenced_columns(sql: str) -> set[tuple[str, str]]:
    """(relation, column) for every column that resolves to a base table, scope by scope,
    so the same alias in two CTEs is attributed correctly."""
    refs: set[tuple[str, str]] = set()
    for scope in traverse_scope(sqlglot.parse_one(sql, read="postgres")):
        for column in scope.columns:
            source = scope.sources.get(column.table)
            if isinstance(source, exp.Table):
                refs.add((source.name, column.name))
    return refs


def test_catalog_has_about_fifteen_metrics_including_the_specs() -> None:
    assert 12 <= len(CATALOG.metrics) <= 20
    assert set(CATALOG.metrics) >= SPEC_METRICS


def test_period_is_the_locked_window() -> None:
    reference = load_lock().generation.reference_date
    years = int(read_properties()["exporter.years_of_history"])
    assert CATALOG.period.end == reference
    assert CATALOG.period.start == reference.replace(year=reference.year - years)


def test_every_metric_has_a_definition_unit_and_grain() -> None:
    for name, metric in CATALOG.metrics.items():
        assert metric.definition.endswith("."), name
        assert metric.unit
        assert metric.grain


@pytest.mark.parametrize(("name", "role"), CASES)
def test_metric_compiles_to_one_select_on_the_roles_own_columns(name: str, role: Role) -> None:
    dimensions = usable_dimensions(CATALOG, name)
    requests = [MetricRequest(name=name)]
    requests += [MetricRequest(name=name, group_by=(dim,)) for dim in dimensions]
    requests += [
        MetricRequest(name=name, time_grain=grain, group_by=dimensions[:2])
        for grain in get_args(TimeGrain)
    ]
    available = {
        (relation, column)
        for relation, columns in MANIFEST[role].column_types().items()
        for column in columns
    }
    for request in requests:
        compiled = compile_metric(CATALOG, role, request)
        statements = sqlglot.parse(compiled.sql, read="postgres")
        assert len(statements) == 1
        assert isinstance(statements[0], exp.Select)
        tables = {(t.db, t.name) for t in statements[0].find_all(exp.Table) if t.db}
        assert {schema for schema, _ in tables} == {role.view_schema}
        assert _referenced_columns(compiled.sql) <= available, request
        assert compiled.columns[-1] == name


@pytest.mark.parametrize("name", sorted(CATALOG.metrics))
def test_supervisor_and_analyst_sql_differ_only_in_schema(name: str) -> None:
    request = MetricRequest(name=name, time_grain="quarter")
    supervisor = compile_metric(CATALOG, Role.SUPERVISOR, request).sql
    analyst = compile_metric(CATALOG, Role.ANALYST, request).sql
    assert supervisor.replace("v_supervisor.", "v_analyst.") == analyst


def test_catalog_lists_only_the_roles_metrics() -> None:
    assert {m.name for m in catalog_for(CATALOG, Role.ANALYST)} == set(CATALOG.metrics)
    assert catalog_for(CATALOG, Role.SALES) == []  # summary-table metrics come in Phase 2


def test_ratio_dimensions_are_those_both_parts_can_use() -> None:
    assert "claim_kind" in usable_dimensions(CATALOG, "payer_paid")
    assert "claim_kind" not in usable_dimensions(CATALOG, "pmpm_cost")
    assert {"payer", "plan_type", "county"} <= set(usable_dimensions(CATALOG, "pmpm_cost"))


def test_filter_values_are_escaped_literals() -> None:
    compiled = compile_metric(
        CATALOG,
        Role.ANALYST,
        MetricRequest(name="claim_count", filters={"payer": ("O'Brien'); DROP TABLE x; --",)}),
    )
    statements = sqlglot.parse(compiled.sql, read="postgres")
    assert len(statements) == 1
    assert statements[0] is not None
    literals = {lit.this for lit in statements[0].find_all(exp.Literal) if lit.is_string}
    assert "O'Brien'); DROP TABLE x; --" in literals


@pytest.mark.parametrize(
    ("request_args", "code"),
    [
        ({"name": "no_such_metric"}, "unknown_metric"),
        ({"name": "claim_count", "group_by": ("ssn",)}, "bad_dimension"),
        ({"name": "member_months", "group_by": ("claim_kind",)}, "bad_dimension"),
        ({"name": "claim_count", "group_by": ("payer", "payer")}, "bad_dimension"),
        ({"name": "claim_count", "filters": {"payer": ()}}, "bad_filter"),
        ({"name": "claim_count", "filters": {"payer": ("x" * 201,)}}, "bad_filter"),
        ({"name": "claim_count", "filters": {"payer": ("a\x00",)}}, "bad_filter"),
        ({"name": "claim_count", "start": dt.date(2026, 1, 15)}, "bad_period"),
        (
            {"name": "claim_count", "start": dt.date(2026, 6, 1), "end": dt.date(2026, 6, 1)},
            "bad_period",
        ),
    ],
)
def test_bad_requests_are_refused_with_a_reason_code(
    request_args: dict[str, object], code: str
) -> None:
    with pytest.raises(MetricError) as refused:
        compile_metric(CATALOG, Role.ANALYST, MetricRequest.model_validate(request_args))
    assert refused.value.code == code


def test_a_metric_outside_the_roles_catalog_is_refused() -> None:
    with pytest.raises(MetricError) as refused:
        compile_metric(CATALOG, Role.SALES, MetricRequest(name="claim_count"))
    assert refused.value.code == "metric_not_available"


@pytest.mark.parametrize("extra", ["role", "schema", "sql"])
def test_requests_reject_unknown_properties(extra: str) -> None:
    with pytest.raises(ValidationError):
        MetricRequest.model_validate({"name": "claim_count", extra: "supervisor"})


def test_too_many_dimensions_are_refused() -> None:
    dims = tuple(itertools.islice(usable_dimensions(CATALOG, "claim_count"), 5))
    with pytest.raises(ValidationError):
        MetricRequest(name="claim_count", group_by=dims)
