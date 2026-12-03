"""The metrics layer: load semantic/metrics.yaml and compile metrics to SQL per role.

`get_metric` (Phase 2) returns the compiled SQL without running it; the agent runs it
through `run_readonly_sql`, so a metric takes the same validated path as any other
query (POLICY.md section 3). Every identifier in the SQL comes from the YAML file and
is checked against a strict name pattern when the file loads; the only caller-supplied
values are dimension names, which must be in the file, filter values, which are
rendered as SQL string literals by sqlglot, and month-aligned dates.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import sqlglot
import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlglot import exp

from mcp_server.policy.roles import Role

ROOT = Path(__file__).resolve().parent.parent
METRICS_PATH = ROOT / "semantic" / "metrics.yaml"
DIALECT = "postgres"
FACT = "f"
MAX_GROUP_BY = 4
MAX_FILTER_VALUES = 50
MAX_FILTER_VALUE_LENGTH = 200
NAME = re.compile(r"^[a-z][a-z0-9_]*$")

TimeGrain = Literal["month", "quarter", "year"]


class MetricError(ValueError):
    """A metric request the catalog cannot compile. `code` is stable for callers."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Period(_Model):
    start: dt.date
    end: dt.date


class Entity(_Model):
    description: str = Field(min_length=1)
    time_column: str
    joins: dict[str, str]


class Dimension(_Model):
    relation: str
    column: str
    description: str = Field(min_length=1)


class Ratio(_Model):
    numerator: str
    denominator: str
    decimals: int = Field(ge=0, le=6)


class Metric(_Model):
    label: str = Field(min_length=1)
    definition: str = Field(min_length=1)
    unit: str = Field(min_length=1)
    grain: str = Field(min_length=1)
    entity: str | None = None
    sql: str | None = None
    where: str | None = None
    ratio: Ratio | None = None
    roles: tuple[Role, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _simple_or_ratio(self) -> Metric:
        simple = self.entity is not None and self.sql is not None
        if simple == (self.ratio is not None):
            raise ValueError("a metric has either entity and sql, or ratio")
        if self.ratio is not None and self.where is not None:
            raise ValueError("a ratio metric takes its filters from its parts")
        return self


class Catalog(_Model):
    period: Period
    entities: dict[str, Entity]
    dimensions: dict[str, Dimension]
    metrics: dict[str, Metric]

    @model_validator(mode="after")
    def _references_resolve(self) -> Catalog:
        names = [*self.entities, *self.dimensions, *self.metrics]
        for entity in self.entities.values():
            names += [entity.time_column, *entity.joins, *entity.joins.values()]
        for dimension in self.dimensions.values():
            names += [dimension.relation, dimension.column]
        if bad := [name for name in names if not NAME.match(name)]:
            raise ValueError(f"names must match {NAME.pattern}: {bad}")
        for name, dimension in self.dimensions.items():
            known = dimension.relation in self.entities or any(
                dimension.relation in entity.joins for entity in self.entities.values()
            )
            if not known:
                raise ValueError(f"dimension {name} uses unknown relation {dimension.relation}")
        for name, metric in self.metrics.items():
            if metric.entity is not None and metric.entity not in self.entities:
                raise ValueError(f"metric {name} uses unknown entity {metric.entity}")
            if metric.ratio is not None:
                for part in (metric.ratio.numerator, metric.ratio.denominator):
                    if part not in self.metrics or self.metrics[part].ratio is not None:
                        raise ValueError(f"metric {name}: {part} must be a simple metric")
        if self.period.start >= self.period.end:
            raise ValueError("period.start must be before period.end")
        return self


class MetricRequest(BaseModel):
    """What a caller may ask for. Unknown properties, such as a role, are rejected."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    group_by: tuple[str, ...] = Field(default=(), max_length=MAX_GROUP_BY)
    filters: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    time_grain: TimeGrain | None = None
    start: dt.date | None = None
    end: dt.date | None = None


@dataclass(frozen=True)
class CompiledMetric:
    """A metric compiled for one role. `sql` runs only through run_readonly_sql."""

    name: str
    label: str
    definition: str
    unit: str
    grain: str
    sql: str
    columns: tuple[str, ...]


@dataclass(frozen=True)
class MetricSummary:
    """One catalog entry as `get_metric` lists it."""

    name: str
    label: str
    definition: str
    unit: str
    grain: str
    dimensions: tuple[str, ...]


def load_metrics(path: Path = METRICS_PATH) -> Catalog:
    """Parse and validate the metrics file."""
    return Catalog.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def _entities(catalog: Catalog, metric: Metric) -> list[str]:
    if metric.ratio is not None:
        return [
            entity
            for part in (metric.ratio.numerator, metric.ratio.denominator)
            for entity in _entities(catalog, catalog.metrics[part])
        ]
    if metric.entity is None:
        raise MetricError("internal", "a simple metric has no entity")
    return [metric.entity]


def usable_dimensions(catalog: Catalog, name: str) -> tuple[str, ...]:
    """Dimensions every entity of the metric can reach: its own columns or one join away."""
    metric = catalog.metrics[name]
    usable = []
    for dim_name, dimension in catalog.dimensions.items():
        if all(
            dimension.relation == entity or dimension.relation in catalog.entities[entity].joins
            for entity in _entities(catalog, metric)
        ):
            usable.append(dim_name)
    return tuple(usable)


def catalog_for(catalog: Catalog, role: Role) -> list[MetricSummary]:
    """The metrics a role may use, with the dimensions each one supports."""
    return [
        MetricSummary(
            name=name,
            label=metric.label,
            definition=metric.definition,
            unit=metric.unit,
            grain=metric.grain,
            dimensions=usable_dimensions(catalog, name),
        )
        for name, metric in catalog.metrics.items()
        if role in metric.roles
    ]


def _qualify(expression: str, alias: str) -> str:
    """Render a YAML expression with every bare column qualified by `alias`."""
    tree = sqlglot.parse_one(expression, read=DIALECT)
    for column in tree.find_all(exp.Column):
        if not column.table:
            column.set("table", exp.to_identifier(alias))
    return tree.sql(dialect=DIALECT)


def _literal(value: str) -> str:
    return exp.Literal.string(value).sql(dialect=DIALECT)


def _check_request(catalog: Catalog, role: Role, request: MetricRequest) -> Metric:
    metric = catalog.metrics.get(request.name)
    if metric is None:
        raise MetricError("unknown_metric", f"no metric named {request.name!r}")
    if role not in metric.roles:
        raise MetricError("metric_not_available", f"{request.name} is not available to {role}")
    usable = usable_dimensions(catalog, request.name)
    if len(set(request.group_by)) != len(request.group_by):
        raise MetricError("bad_dimension", "a dimension appears twice in group_by")
    for dim in (*request.group_by, *request.filters):
        if dim not in usable:
            raise MetricError("bad_dimension", f"{request.name} cannot use dimension {dim!r}")
    for dim, values in request.filters.items():
        if not values or len(values) > MAX_FILTER_VALUES:
            raise MetricError("bad_filter", f"{dim} needs 1 to {MAX_FILTER_VALUES} values")
        if any(len(value) > MAX_FILTER_VALUE_LENGTH or "\x00" in value for value in values):
            raise MetricError("bad_filter", f"a {dim} value is too long or contains NUL")
    return metric


def _period(catalog: Catalog, request: MetricRequest) -> tuple[dt.date, dt.date]:
    start = request.start or catalog.period.start
    end = request.end or catalog.period.end
    if start.day != 1 or end.day != 1:
        raise MetricError("bad_period", "start and end must be the first day of a month")
    if start >= end:
        raise MetricError("bad_period", "start must be before end")
    return start, end


@dataclass(frozen=True)
class _Plan:
    schema: str
    group_by: tuple[str, ...]
    filters: dict[str, tuple[str, ...]]
    time_grain: TimeGrain | None
    start: dt.date
    end: dt.date


# The builders below interpolate only names that matched NAME when the catalog loaded,
# dates, and literals that sqlglot rendered, so string assembly cannot inject SQL; the
# compiled query is re-parsed by sqlglot here and validated again by run_readonly_sql.


def _simple_sql(catalog: Catalog, metric: Metric, plan: _Plan, value: str) -> str:
    if metric.entity is None or metric.sql is None:
        raise MetricError("internal", "not a simple metric")
    entity = catalog.entities[metric.entity]

    def ref(dim: str) -> str:
        dimension = catalog.dimensions[dim]
        alias = FACT if dimension.relation == metric.entity else dimension.relation
        return f"{alias}.{dimension.column}"

    time_column = f"{FACT}.{entity.time_column}"
    keys: list[tuple[str, str]] = []
    if plan.time_grain == "month":
        keys.append((time_column, "period"))
    elif plan.time_grain is not None:
        keys.append((f"date_trunc('{plan.time_grain}', {time_column})::date", "period"))
    keys += [(ref(dim), dim) for dim in plan.group_by]

    relations = {catalog.dimensions[dim].relation for dim in (*plan.group_by, *plan.filters)} - {
        metric.entity
    }
    joins = [
        f"LEFT JOIN {plan.schema}.{rel} AS {rel} "
        f"ON {rel}.{entity.joins[rel]} = {FACT}.{entity.joins[rel]}"
        for rel in sorted(relations)
    ]
    where = [f"{time_column} >= DATE '{plan.start}'", f"{time_column} < DATE '{plan.end}'"]
    if metric.where is not None:
        where.append(_qualify(metric.where, FACT))
    for dim, values in sorted(plan.filters.items()):
        where.append(f"{ref(dim)} IN ({', '.join(_literal(v) for v in values)})")

    select = [f"{expression} AS {name}" for expression, name in keys]
    select.append(f"{_qualify(metric.sql, FACT)} AS {value}")
    sql = (
        f"SELECT {', '.join(select)} FROM {plan.schema}.{metric.entity} AS {FACT} "  # noqa: S608
        + " ".join(joins)
        + f" WHERE {' AND '.join(where)}"
    )
    if keys:
        positions = ", ".join(str(i) for i in range(1, len(keys) + 1))
        sql += f" GROUP BY {positions}"
    return sql


def _ratio_sql(catalog: Catalog, name: str, metric: Metric, plan: _Plan) -> str:
    if metric.ratio is None:
        raise MetricError("internal", "not a ratio metric")
    numerator = _simple_sql(catalog, catalog.metrics[metric.ratio.numerator], plan, "value")
    denominator = _simple_sql(catalog, catalog.metrics[metric.ratio.denominator], plan, "value")
    keys = (["period"] if plan.time_grain else []) + list(plan.group_by)
    on = " AND ".join(f"n.{key} IS NOT DISTINCT FROM d.{key}" for key in keys) or "TRUE"
    select = [f"d.{key}" for key in keys]
    select.append(
        f"round(coalesce(n.value, 0) / nullif(d.value, 0), {metric.ratio.decimals}) AS {name}"
    )
    columns = ", ".join(select)
    query = f"SELECT {columns} FROM denominator AS d LEFT JOIN numerator AS n ON {on}"  # noqa: S608
    return f"WITH numerator AS ({numerator}), denominator AS ({denominator}) {query}"


def compile_metric(catalog: Catalog, role: Role, request: MetricRequest) -> CompiledMetric:
    """Compile a metric for a role's own view schema. Raises MetricError."""
    metric = _check_request(catalog, role, request)
    start, end = _period(catalog, request)
    plan = _Plan(
        schema=role.view_schema,
        group_by=request.group_by,
        filters=dict(request.filters),
        time_grain=request.time_grain,
        start=start,
        end=end,
    )
    if metric.ratio is not None:
        sql = _ratio_sql(catalog, request.name, metric, plan)
    else:
        sql = _simple_sql(catalog, metric, plan, request.name)
    keys = (("period",) if plan.time_grain else ()) + plan.group_by
    if keys:
        sql += " ORDER BY " + ", ".join(str(i) for i in range(1, len(keys) + 1))
    pretty = sqlglot.transpile(sql, read=DIALECT, write=DIALECT, pretty=True)
    return CompiledMetric(
        name=request.name,
        label=metric.label,
        definition=metric.definition,
        unit=metric.unit,
        grain=metric.grain,
        sql=pretty[0],
        columns=(*keys, request.name),
    )
