"""Control 5, small-count suppression (POLICY.md section 5, D22).

The sales role reads two summary views, claims and membership, over payer, region and
period with every level of each hierarchy. These tests read the views as the sales
login and recompute the truth from the mart independently, with a plain GROUP BY per
level combination rather than the build's grouping sets. They check that:

  * no listed value covers 1 to 10 people, and suppressed cells have no values;
  * listed values are the true totals, and every cell with data is listed;
  * every equation along a hierarchy meets the complementary rule;
  * the linear-programming audit (datagen/sales_audit.py), which sees only what sales
    sees, can neither pin down a suppressed value nor narrow a primary cell's range
    to within 20% of its true value;
  * the build's repair left a suppression that the SQL rule would not change.

The suppression function also runs on a hand-built cube whose answer is worked out in
tests/hand_cube.py. Average monthly members are member months divided by a constant
per period, so auditing member months audits them too.
"""

from __future__ import annotations

import datetime as dt
import itertools
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

import pytest
from psycopg import errors

from datagen.sales_audit import (
    ALL,
    Equation,
    SalesCell,
    audit,
    default_workers,
    sales_equations,
)
from mcp_server import db
from mcp_server.config import DatabaseSettings
from mcp_server.policy.limits import SubjectLimiter
from mcp_server.policy.roles import DbRole, Role
from mcp_server.policy.sql_validator import default_validator
from tests.db.conftest import schema_columns
from tests.hand_cube import HAND_CELLS, HAND_EQUATIONS, HAND_EXPECTED

SMALL = 10  # a cell covering 1 to SMALL people is primary-suppressed
CENT = Decimal("0.01")
WINDOW = (dt.date(2016, 12, 1), dt.date(2026, 12, 1))
KEY_COLUMNS = "payer_level, payer, plan_type, region_level, county, period_level, period_start"


@dataclass(frozen=True)
class Cube:
    view: str
    source: str  # mart table with one row per claim or member month
    month: str  # its month column
    measures: tuple[str, ...]
    aggregates: str  # SQL for the measures over the source rows
    lower_bounds: Mapping[str, float]  # smallest value of each measure in a listed cell


CUBES = {
    "claims": Cube(
        view="claims_summary",
        source="mart.claims",
        month="service_month",
        measures=("claims", "charges", "payer_paid", "patient_paid", "outstanding"),
        aggregates="count(*), sum(f.charges), sum(f.payer_paid), sum(f.patient_paid), "
        "sum(f.outstanding)",
        lower_bounds={
            "claims": 1,
            "charges": 0,
            "payer_paid": 0,
            "patient_paid": 0,
            "outstanding": 0,
        },
    ),
    "membership": Cube(
        view="membership_summary",
        source="mart.member_months",
        month="month",
        measures=("member_months",),
        aggregates="count(*)",
        lower_bounds={"member_months": 1},
    ),
}

PAYER_LEVELS = {
    "payer": ("py.name", "py.plan_type"),
    "plan_type": (f"'{ALL}'", "py.plan_type"),
    "all": (f"'{ALL}'", f"'{ALL}'"),
}
REGION_LEVELS = {"county": "pt.county", "all": f"'{ALL}'"}
PERIOD_LEVELS = {
    "month": "f.{m}",
    "quarter": "date_trunc('quarter', f.{m})::date",
    "year": "date_trunc('year', f.{m})::date",
}


@dataclass(frozen=True)
class Truth:
    people: int
    values: dict[str, Decimal]


@dataclass(frozen=True)
class Listed:
    suppressed: bool
    values: dict[str, Decimal | None]


def truth_sql(cube: Cube) -> str:
    """One plain GROUP BY per combination of levels, glued with UNION ALL."""
    selects = []
    for (payer_level, (payer, plan)), (region_level, county), (
        period_level,
        period,
    ) in itertools.product(PAYER_LEVELS.items(), REGION_LEVELS.items(), PERIOD_LEVELS.items()):
        start = period.format(m=cube.month)
        selects.append(
            f"SELECT '{payer_level}', {payer}, {plan}, '{region_level}', {county}, "
            f"'{period_level}', {start}, count(DISTINCT f.patient_id), {cube.aggregates} "
            f"FROM {cube.source} f JOIN mart.patients pt USING (patient_id) "
            f"JOIN mart.payers py USING (payer_id) GROUP BY 2, 3, 5, 7"
        )
    return " UNION ALL ".join(selects)


@pytest.fixture(scope="module", params=sorted(CUBES))
def cube(request: pytest.FixtureRequest) -> Cube:
    return CUBES[request.param]


@pytest.fixture(scope="module")
def truth(admin: db.Connection, cube: Cube) -> dict[SalesCell, Truth]:
    rows = admin.execute(truth_sql(cube)).fetchall()
    return {
        SalesCell(*row[:7]): Truth(row[7], dict(zip(cube.measures, row[8:], strict=True)))
        for row in rows
    }


@pytest.fixture(scope="module")
def sales_login(db_settings: DatabaseSettings) -> Iterator[db.Connection]:
    with db.connect(DbRole.SALES, db_settings, autocommit=True) as conn:
        yield conn


@pytest.fixture(scope="module")
def listed(sales_login: db.Connection, cube: Cube) -> dict[SalesCell, Listed]:
    measures = ", ".join(cube.measures)
    rows = sales_login.execute(
        f"SELECT {KEY_COLUMNS}, suppressed, {measures} FROM v_sales.{cube.view}"
    ).fetchall()
    cells = {
        SalesCell(*row[:7]): Listed(row[7], dict(zip(cube.measures, row[8:], strict=True)))
        for row in rows
    }
    assert len(cells) == len(rows), "each cell must be listed once"
    return cells


def published(listed: Mapping[SalesCell, Listed]) -> dict[SalesCell, dict[str, float] | None]:
    """What the audit sees: values for listed cells, None for suppressed ones."""
    return {
        cell: None
        if row.suppressed
        else {measure: float(value) for measure, value in row.values.items() if value is not None}
        for cell, row in listed.items()
    }


# -- the schema --------------------------------------------------------------------------


def test_sales_reads_four_summary_views_and_no_person_level_column(admin: db.Connection) -> None:
    columns = schema_columns(admin, "v_sales")
    assert set(columns) == {"claims_summary", "membership_summary", "payers", "regions"}
    names = {name for relation in columns.values() for name in relation}
    assert {n for n in names if "patient" in n and n != "patient_paid"} == set()
    assert {n for n in names if n.endswith(("_id", "_key")) and n != "payer_key"} == set()


# -- the suppression function on a cube small enough to work out by hand -----------------


def test_the_suppression_function_on_a_hand_built_cube(admin: db.Connection) -> None:
    members = [(f, parent, parent, True) for f, parent, _ in HAND_EQUATIONS] + [
        (f, parent, child, False) for f, parent, children in HAND_EQUATIONS for child in children
    ]
    with admin.transaction(force_rollback=True):
        admin.execute(
            "CREATE TEMP TABLE cells (cell_id bigint PRIMARY KEY, people integer NOT NULL, "
            "suppressed boolean NOT NULL DEFAULT false, reason text)"
        )
        admin.execute(
            "CREATE TEMP TABLE members (family integer NOT NULL, eq_id bigint NOT NULL, "
            "cell_id bigint NOT NULL, is_parent boolean NOT NULL)"
        )
        with admin.cursor() as cur:
            cur.executemany(
                "INSERT INTO cells (cell_id, people) VALUES (%s, %s)", HAND_CELLS.items()
            )
            cur.executemany("INSERT INTO members VALUES (%s, %s, %s, %s)", members)
        admin.execute("SELECT mart.suppress_cells('pg_temp.cells', 'pg_temp.members')")
        rows = admin.execute("SELECT cell_id, reason FROM cells WHERE suppressed").fetchall()
    suppressed: dict[int, str] = dict(rows)
    assert suppressed == HAND_EXPECTED


def test_running_the_suppression_function_again_changes_nothing(admin: db.Connection) -> None:
    # The build repaired the suppression in memory; the SQL rule must agree it is done.
    count = "SELECT reason, count(*) FROM mart.sales_cells GROUP BY 1 ORDER BY 1"
    with admin.transaction(force_rollback=True):
        before = admin.execute(count).fetchall()
        rounds = admin.execute(
            "SELECT mart.suppress_cells('mart.sales_cells', 'mart.sales_equations')"
        ).fetchone()
        after = admin.execute(count).fetchall()
    assert rounds == (1,)
    assert after == before


# -- the published cubes --------------------------------------------------------------------


def test_every_cell_with_data_is_listed_and_no_other(
    listed: dict[SalesCell, Listed], truth: dict[SalesCell, Truth]
) -> None:
    assert set(listed) - set(truth) == set()
    assert set(truth) - set(listed) == set()


def test_no_listed_value_covers_1_to_10_people(
    listed: dict[SalesCell, Listed], truth: dict[SalesCell, Truth]
) -> None:
    small = [c for c, row in listed.items() if not row.suppressed and truth[c].people <= SMALL]
    assert small == []


def test_a_suppressed_cell_has_no_values_and_a_listed_one_has_all(
    listed: dict[SalesCell, Listed],
) -> None:
    mixed = [
        cell
        for cell, row in listed.items()
        if any((value is None) != row.suppressed for value in row.values.values())
    ]
    assert mixed == []


def test_listed_values_are_the_true_totals(
    listed: dict[SalesCell, Listed], truth: dict[SalesCell, Truth]
) -> None:
    wrong = [
        cell
        for cell, row in listed.items()
        if not row.suppressed and row.values != truth[cell].values
    ]
    assert wrong == []


def test_suppression_hides_small_cells_without_hiding_everything(
    listed: dict[SalesCell, Listed], truth: dict[SalesCell, Truth]
) -> None:
    hidden = [c for c, row in listed.items() if row.suppressed]
    assert any(truth[c].people <= SMALL for c in hidden), "some cells must be primary"
    assert any(truth[c].people > SMALL for c in hidden), "some cells must be complementary"
    totals = [
        row
        for cell, row in listed.items()
        if (cell.payer_level, cell.region_level, cell.period_level) == ("all", "all", "year")
    ]
    assert totals
    assert not any(row.suppressed for row in totals), "yearly grand totals must be published"


def complementary_rule_violations(
    equations: list[Equation[SalesCell]],
    listed: Mapping[SalesCell, Listed],
    truth: Mapping[SalesCell, Truth],
) -> list[Equation[SalesCell]]:
    """Equations with exactly one suppressed cell, or suppressed cells that all cover
    1 to 10 people while a published cell could still have joined them."""
    violations = []
    for equation in equations:
        cells = [equation.parent, *equation.children]
        hidden = [c for c in cells if listed[c].suppressed]
        if not hidden or len(hidden) == len(cells):
            continue
        if len(hidden) == 1 or max(truth[c].people for c in hidden) <= SMALL:
            violations.append(equation)
    return violations


def test_every_equation_meets_the_complementary_rule(
    listed: dict[SalesCell, Listed], truth: dict[SalesCell, Truth]
) -> None:
    violations = complementary_rule_violations(sales_equations(listed), listed, truth)
    assert violations[:5] == []


def test_the_audit_can_neither_pin_down_nor_narrow_a_suppressed_value(
    listed: dict[SalesCell, Listed], truth: dict[SalesCell, Truth], cube: Cube
) -> None:
    view = published(listed)
    hidden = [cell for cell, values in view.items() if values is None]
    true_values = {c: {m: float(v) for m, v in truth[c].values.items()} for c in hidden}
    primary = {c for c in hidden if truth[c].people <= SMALL}
    findings = audit(
        sales_equations(view),
        view,
        true_values,
        primary,
        cube.lower_bounds,
        workers=default_workers(),
    )
    assert findings[:5] == [], f"{len(findings)} findings"


# -- what the sales role can ask ----------------------------------------------------------


def test_membership_averages_are_member_months_over_the_months_in_the_period(
    sales_login: db.Connection,
) -> None:
    rows = sales_login.execute(
        "SELECT period_level, period_start, member_months, average_monthly_members "
        "FROM v_sales.membership_summary WHERE NOT suppressed"
    ).fetchall()
    assert rows
    wrong = []
    for level, start, member_months, average in rows:
        months = _months_in_period(level, start)
        # PostgreSQL rounds halves away from zero
        if average != (Decimal(member_months) / months).quantize(CENT, rounding=ROUND_HALF_UP):
            wrong.append((level, start, member_months, average))
    assert wrong[:5] == []


def _months_in_period(level: str, start: dt.date) -> int:
    span = {"month": 1, "quarter": 3, "year": 12}[level]
    months = [
        dt.date(start.year + (start.month - 1 + k) // 12, (start.month - 1 + k) % 12 + 1, 1)
        for k in range(span)
    ]
    return sum(WINDOW[0] <= month < WINDOW[1] for month in months)


def test_payers_and_regions_list_the_dimension_members(
    admin: db.Connection, sales_login: db.Connection
) -> None:
    payers = sales_login.execute("SELECT payer_key, name, plan_type FROM v_sales.payers").fetchall()
    assert sorted(payers) == sorted(
        admin.execute("SELECT payer_key, name, plan_type FROM mart.payers").fetchall()
    )
    regions = sales_login.execute("SELECT county FROM v_sales.regions").fetchall()
    assert sorted(regions) == sorted(
        admin.execute("SELECT DISTINCT county FROM mart.patients").fetchall()
    )


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT count(*) AS n FROM claims_summary WHERE claims < 11",
        "SELECT count(*) AS n FROM membership_summary WHERE member_months < 11",
    ],
)
def test_no_published_cell_has_fewer_than_11_claims_or_member_months(
    db_settings: DatabaseSettings, sql: str
) -> None:
    # every person in a published cell has at least one claim (or member month) in it
    with db.Executor(db_settings, limiter=SubjectLimiter(per_minute=1000)) as executor:
        result = executor.execute(default_validator().validate(sql, Role.SALES), subject="test")
    assert list(result.rows) == [(0,)]


# -- publishing: only the suppression the audit passed ---------------------------------


def test_publishing_again_accepts_the_suppression_the_audit_passed(admin: db.Connection) -> None:
    with admin.transaction(force_rollback=True):
        admin.execute("SELECT mart.publish_sales()")


def test_publishing_refuses_a_suppression_the_audit_did_not_pass(admin: db.Connection) -> None:
    # A manual publish after the cube changed, or after a rebuild of step 42 without the
    # audit step, would publish what the audit never saw; that was round one's 1,483
    # findings (results/sales/suppression.json).
    with admin.transaction(force_rollback=True):
        lifted = admin.execute(
            "UPDATE mart.sales_cells SET suppressed = false, reason = NULL "
            "WHERE cell_id = (SELECT min(cell_id) FROM mart.sales_cells "
            "                 WHERE reason = 'audit' AND people > %s)",
            (SMALL,),
        ).rowcount
        assert lifted == 1
        with pytest.raises(errors.RaiseException, match="audit"):
            admin.execute("SELECT mart.publish_sales()")
