"""Which result columns carry patient keys, for the audit's "who saw this patient"
(POLICY.md section 9, control 7).

Before a query runs, each output column is traced by position, never by name, back to
the role's views. A column that returns patient_key values as they are carries keys,
and they are recorded. A column where the key only counts, filters, groups, orders or
is compared carries none. A column that computes a new value from patient_key would
show keys the audit could not record, so the query is refused before it runs. After
it runs, the result's columns must line up with the traced ones, or the result is
withheld.
"""

from __future__ import annotations

from decimal import Decimal
from typing import get_args

import pytest

from mcp_server.metrics import MetricRequest, TimeGrain, compile_metric, usable_dimensions
from mcp_server.policy import patient_keys as pk
from mcp_server.policy.roles import Role
from mcp_server.policy.sql_validator import SqlValidator, default_validator
from tests.unit.test_sql_validator import ACCEPTED, CATALOG, METRIC_CASES


def plan_of(sql: str, role: Role = Role.ANALYST) -> pk.KeyPlan:
    validator = default_validator()
    return pk.key_plan(validator.validate(sql, role), validator.manifests[role])


def code_of(sql: str, role: Role) -> str | None:
    """The refusal code for `sql`, or None when it may run."""
    try:
        plan_of(sql, role)
    except pk.KeyTraceError as error:
        return error.code
    return None


def refusal(sql: str, role: Role = Role.ANALYST) -> pk.KeyTraceError:
    with pytest.raises(pk.KeyTraceError) as caught:
        plan_of(sql, role)
    return caught.value


# The reviewer's queries (DECISIONS.md D89) come first in each list.
KEYED: list[tuple[str, tuple[int, ...]]] = [
    ("SELECT max(patient_key) FROM claims", (0,)),  # PostgreSQL names the column max
    ('SELECT patient_key AS "Who" FROM claims', (0,)),
    ("SELECT count(*) AS k, patient_key AS k FROM claims GROUP BY patient_key", (1,)),
    ("SELECT CAST(patient_key AS double precision) AS patient_key FROM claims", (0,)),
    ("SELECT patient_key, charges FROM claims", (0,)),
    ("SELECT charges, patient_key AS who FROM claims", (1,)),
    ("SELECT patient_key, patient_key FROM claims", (0, 1)),
    ("SELECT min(patient_key) AS m, max(DISTINCT patient_key) FROM claims", (0, 1)),
    ("SELECT patient_key::text, patient_key::numeric, patient_key::int FROM claims", (0, 1, 2)),
    ("SELECT s.k FROM (SELECT CAST(patient_key AS text) AS k FROM claims) AS s", (0,)),
    ("WITH t AS (SELECT patient_key AS p FROM patients) SELECT p FROM t", (0,)),
    ("WITH t(a) AS (SELECT patient_key FROM claims) SELECT a FROM t", (0,)),
    ("SELECT patient_key FROM claims UNION SELECT patient_key FROM encounters", (0,)),
    ("SELECT claim_key FROM claims UNION ALL SELECT patient_key FROM encounters", (0,)),
    (
        "SELECT t.a FROM (SELECT patient_key FROM claims UNION SELECT claim_key FROM claims)"
        " AS t(a)",
        (0,),
    ),
    ("SELECT CASE WHEN charges > 0 THEN patient_key END AS z FROM claims", (0,)),
    ("SELECT coalesce(patient_key, 0), nullif(patient_key, 7) FROM claims", (0, 1)),
    ("SELECT greatest(patient_key, payer_key) FROM claims", (0,)),
    ("SELECT lag(patient_key) OVER (ORDER BY claim_key) FROM claims", (0,)),
    ("SELECT first_value(patient_key) OVER (PARTITION BY payer_key) FROM claims", (0,)),
    (
        "SELECT (SELECT max(c2.patient_key) FROM claims c2 WHERE c2.claim_key = c.claim_key)"
        " FROM claims c",
        (0,),
    ),
    ("SELECT l.p FROM claims c, LATERAL (SELECT c.patient_key AS p) AS l", (0,)),
    ("SELECT l.a FROM claims c, LATERAL (SELECT c.patient_key) AS l(a)", (0,)),
    ("SELECT v.x FROM (VALUES ((SELECT max(patient_key) FROM claims))) AS v(x)", (0,)),
]


@pytest.mark.parametrize(("sql", "expected"), KEYED)
def test_columns_that_return_patient_keys_carry_them(sql: str, expected: tuple[int, ...]) -> None:
    assert plan_of(sql).keys == expected


UNKEYED = [
    "SELECT count(DISTINCT patient_key) AS n FROM claims",
    "SELECT count(*) OVER (PARTITION BY patient_key) AS n FROM claims",
    "SELECT row_number() OVER (ORDER BY patient_key) FROM claims",
    "SELECT count(*) FILTER (WHERE patient_key > 5) FROM claims",
    "SELECT CASE WHEN patient_key = 5 THEN 'x' END AS z FROM claims",
    "SELECT CASE patient_key WHEN 5 THEN 'x' END AS z FROM claims",
    "SELECT patient_key = 5 AS hit, patient_key IN (1, 2) AS other FROM claims",
    "SELECT claim_key, charges FROM claims",
    "SELECT claim_key FROM claims WHERE patient_key = 5",
    "SELECT payer_key, count(*) FROM claims GROUP BY payer_key, patient_key",
    "SELECT string_agg(claim_key::text, ',' ORDER BY patient_key) FROM claims",
    "SELECT count(x) FROM (SELECT patient_key + 1 AS x FROM claims) AS t",
    "SELECT EXISTS (SELECT 1 FROM encounters e WHERE e.patient_key = c.patient_key) FROM claims c",
    "SELECT c.claim_key FROM claims c WHERE c.patient_key IN (SELECT patient_key FROM patients)",
    "SELECT count(c.*) AS n FROM claims c",
]


@pytest.mark.parametrize("sql", UNKEYED)
def test_columns_where_the_key_is_counted_filtered_or_compared_carry_none(sql: str) -> None:
    assert plan_of(sql).keys == ()


TRANSFORMED = [
    "SELECT patient_key + 0 FROM claims",
    "SELECT string_agg(patient_key::text, ',') FROM claims",
    "SELECT sum(patient_key) FROM claims GROUP BY patient_key",
    "SELECT avg(patient_key) AS a FROM claims",
    "SELECT stddev_pop(patient_key) FROM claims",
    "SELECT max(patient_key) + 0 FROM claims",
    "SELECT abs(patient_key) FROM claims",
    "SELECT substring(patient_key::text, 1, 3) FROM claims",
    "SELECT patient_key::text || '' FROM claims",
    "SELECT patient_key::varchar(2) FROM claims",
    "SELECT patient_key::numeric(10, 2) FROM claims",
    "SELECT percentile_disc(0.5) WITHIN GROUP (ORDER BY patient_key) FROM claims",
    "SELECT lag(claim_key, patient_key) OVER (ORDER BY claim_key) FROM claims",
    "SELECT x * 2 FROM (SELECT patient_key AS x FROM claims) AS t",
    "WITH claims AS (SELECT patient_key + 1 AS patient_key FROM claims)"
    " SELECT patient_key FROM claims",
    "SELECT charges, CASE WHEN charges > 0 THEN patient_key + 1 END FROM claims",
]


@pytest.mark.parametrize("sql", TRANSFORMED)
def test_a_column_computed_from_patient_keys_is_refused_before_it_runs(sql: str) -> None:
    error = refusal(sql)
    assert error.code == "patient_key_transformed"
    assert "patient_key" in error.detail


def test_the_refusal_names_the_column() -> None:
    error = refusal("SELECT charges, patient_key + 0 AS shifted FROM claims")
    assert "column 2" in error.detail
    assert "shifted" in error.detail


def test_a_star_select_carries_its_patient_key_column() -> None:
    columns = list(default_validator().manifests[Role.ANALYST].relations["claims"].columns)
    plan = plan_of("SELECT * FROM claims")
    assert plan.keys == (columns.index("patient_key"),)
    assert plan.columns(columns) == plan.keys


def test_a_join_using_patient_key_carries_it_once() -> None:
    plan = plan_of("SELECT * FROM claims c JOIN patients p USING (patient_key)")
    assert plan.keys == (0,)


def test_supervisor_keys_count_too() -> None:
    sql = "SELECT p.initials, c.patient_key FROM claims c JOIN patients p USING (patient_key)"
    assert plan_of(sql, Role.SUPERVISOR).keys == (1,)


def test_sales_has_no_patient_keys_to_trace() -> None:
    plan = plan_of("SELECT * FROM claims_summary", Role.SALES)
    assert plan.keys == ()
    assert plan.columns(["anything", "at", "all"]) == ()


# -- after the query runs -------------------------------------------------------------


def test_the_result_must_line_up_with_the_traced_columns() -> None:
    plan = plan_of("SELECT patient_key, charges AS c FROM claims")
    assert plan.columns(["patient_key", "c"]) == (0,)
    for names in (["patient_key"], ["c", "patient_key"], ["patient_key", "c", "x"]):
        with pytest.raises(pk.KeyTraceError) as caught:
            plan.columns(names)
        assert caught.value.code == "untraceable"


def test_names_postgresql_makes_up_are_not_compared() -> None:
    plan = plan_of("SELECT max(patient_key), 1, count(*) + 0, 'a' FROM claims")
    assert plan.columns(["max", "?column?", "?column?", "?column?"]) == (0,)


def test_values_columns_are_named_as_postgresql_names_them() -> None:
    assert plan_of("SELECT * FROM (VALUES (1, 2)) v").columns(["column1", "column2"]) == ()
    union = plan_of("VALUES (1) UNION SELECT patient_key FROM claims")
    assert union.columns(["column1"]) == (0,)


def test_a_whole_row_is_refused_unless_it_is_only_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    """The validator refuses whole-row references; the tracer does not rely on that."""
    monkeypatch.setattr(SqlValidator, "_check_columns", staticmethod(lambda root, manifest: None))
    for sql in ("SELECT c::text AS k FROM claims c", "SELECT c.*::text AS k FROM claims c"):
        assert refusal(sql).code == "untraceable"
    assert plan_of("SELECT count(c) AS n FROM claims c").keys == ()


# -- every query the server is meant to answer still runs -----------------------------


@pytest.mark.parametrize(
    ("role", "sql"), [(role, sql) for role, sql in ACCEPTED if role is not Role.SALES]
)
def test_every_accepted_query_can_be_traced(role: Role, sql: str) -> None:
    assert code_of(sql, role) != "untraceable"


@pytest.mark.parametrize(("name", "role"), METRIC_CASES)
def test_every_compiled_metric_traces_without_a_refusal(name: str, role: Role) -> None:
    dimensions = usable_dimensions(CATALOG, name)
    requests = [MetricRequest(name=name)]
    requests += [MetricRequest(name=name, group_by=(dim,)) for dim in dimensions]
    requests += [
        MetricRequest(name=name, time_grain=grain, group_by=dimensions[:2])
        for grain in get_args(TimeGrain)
    ]
    for request in requests:
        plan_of(compile_metric(CATALOG, role, request).sql, role)


# -- the keys themselves --------------------------------------------------------------


def test_patient_keys_are_the_distinct_key_values_in_first_seen_order() -> None:
    rows: list[list[object]] = [
        [3, "a"],
        [None, "b"],
        [3, "c"],
        [Decimal(7), "d"],
        ["12", "e"],
        ["x", "f"],
        [True, "g"],
        [Decimal("1.5"), "h"],
        [21.0, "i"],  # a key cast to double precision
        [2.5, "j"],
        [" 30 ", "k"],
    ]
    assert pk.patient_keys(rows, (0,)) == [3, 7, 12, 21, 30]


@pytest.mark.parametrize(
    "value",
    [
        0,
        -4,
        2**63,
        Decimal("1E+400"),
        Decimal("NaN"),
        Decimal("Infinity"),
        float("inf"),
        float("nan"),
        1e300,
        "9" * 20,
        "-5",
        "١٢",  # digits, but not ASCII ones
    ],
)
def test_values_outside_the_bigint_key_range_are_not_keys(value: object) -> None:
    assert pk.patient_keys([[value]], (0,)) == []


def test_no_key_columns_means_no_keys() -> None:
    assert pk.patient_keys([[1, 2]], ()) == []
