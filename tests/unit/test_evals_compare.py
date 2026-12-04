"""The result comparator (evals/compare.py; docs/EVALUATION.md section 3).

SPEC.md's execution accuracy: the final query's result matches the gold result,
order-insensitive, numbers within 0.5%. Column names never matter, and neither do the
order of rows or columns. The rules here are fixed before any paid run.
"""

from __future__ import annotations

import random
import time
from collections.abc import Sequence

import pytest

from evals.compare import Table, compare, declared_places
from mcp_server.policy.suppression import SUPPRESSED_TEXT
from mcp_server.tools import Cell

pytestmark = pytest.mark.unit

FULLWIDTH_ABC = "".join(chr(0xFF21 + offset) for offset in range(3))


def table(
    rows: Sequence[Sequence[Cell]],
    *,
    sql: str | None = None,
    truncated: bool = False,
    row_count: int | None = None,
) -> Table:
    shaped = tuple(tuple(row) for row in rows)
    width = len(shaped[0]) if shaped else 1
    return Table(
        columns=tuple(f"c{index}" for index in range(width)),
        rows=shaped,
        row_count=len(shaped) if row_count is None else row_count,
        truncated=truncated,
        sql=sql,
    )


# -- shape -----------------------------------------------------------------------------


def test_the_same_rows_match_exactly() -> None:
    found = compare(table([("a", 1), ("b", 2)]), table([("a", 1), ("b", 2)]))
    assert found.match
    assert found.reason == "match"
    assert found.how == ()


def test_row_order_does_not_matter() -> None:
    found = compare(table([("a", 1), ("b", 2)]), table([("b", 2), ("a", 1)]))
    assert found.match
    assert found.how == ()


def test_column_order_and_names_do_not_matter() -> None:
    gold = Table(columns=("payer", "total"), rows=(("a", 1), ("b", 2)), row_count=2)
    agent = Table(columns=("sum_paid", "name"), rows=((2, "b"), (1, "a")), row_count=2)
    found = compare(gold, agent)
    assert found.match
    assert found.how == ("column_order",)


def test_extra_agent_columns_are_allowed() -> None:
    found = compare(table([("a", 1)]), table([("a", 1, 99.5)]))
    assert found.match
    assert found.how == ("extra_columns",)


def test_a_missing_column_fails() -> None:
    found = compare(table([("a", 1)]), table([("a",)]))
    assert not found.match
    assert found.reason == "missing_column"


def test_a_column_of_the_right_kind_with_other_values_fails_on_values() -> None:
    found = compare(table([("a", 1)]), table([("a", 7)]))
    assert not found.match
    assert found.reason == "values"
    assert compare(table([(588598.28,)]), table([(0,)])).reason == "values"
    assert compare(table([(588598.28,)]), table([(None,)])).reason == "values"
    assert compare(table([("a", 1)]), table([("b", 1)])).reason == "values"


def test_a_column_with_no_counterpart_of_its_kind_fails_as_missing() -> None:
    found = compare(table([("a", 1)]), table([("a", "b")]))
    assert not found.match
    assert found.reason == "missing_column"


@pytest.mark.parametrize("agent_rows", [[("a", 1)], [("a", 1), ("b", 2), ("c", 3)]])
def test_one_row_more_or_fewer_fails(agent_rows: list[tuple[Cell, ...]]) -> None:
    found = compare(table([("a", 1), ("b", 2)]), table(agent_rows))
    assert not found.match
    assert found.reason == "row_count"


def test_duplicate_rows_count_as_a_multiset() -> None:
    gold = table([("a", 1), ("a", 1), ("b", 2)])
    assert not compare(gold, table([("a", 1), ("b", 2), ("b", 2)])).match
    assert compare(gold, table([("b", 2), ("a", 1), ("a", 1)])).match


def test_columns_that_match_one_by_one_but_not_as_rows_fail() -> None:
    found = compare(table([("a", 1), ("b", 2)]), table([("a", 2), ("b", 1)]))
    assert not found.match
    assert found.reason == "rows"


def test_rows_are_paired_as_a_whole_not_greedily() -> None:
    # The agent's 100.4 suits both gold rows and its 99.6 only the first, so pairing
    # each gold row with the first agent row it suits leaves the second unmatched.
    gold = table([("x", 100), ("x", 100.6)])
    agent = table([("x", 100.4), ("x", 99.6)])
    found = compare(gold, agent)
    assert found.match
    assert found.how == ("tolerance",)


def test_one_value_against_two_columns() -> None:
    assert compare(table([(5,)]), table([(5, "x")])).match
    found = compare(table([(5, "x")]), table([(5,)]))
    assert not found.match
    assert found.reason == "missing_column"


def test_a_result_the_server_cut_short_fails() -> None:
    found = compare(table([(1,), (2,)]), table([(1,), (2,)], truncated=True))
    assert not found.match
    assert found.reason == "truncated"


def test_a_table_the_api_cut_short_fails() -> None:
    found = compare(table([(1,), (2,)]), table([(1,)], row_count=2))
    assert not found.match
    assert found.reason == "cut"


def test_no_table_fails() -> None:
    found = compare(table([(1,)]), None)
    assert not found.match
    assert found.reason == "no_table"


def test_an_incomplete_gold_result_is_refused() -> None:
    with pytest.raises(ValueError, match="gold"):
        compare(table([(1,)], truncated=True), table([(1,)]))


# -- numbers ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("gold", "agent", "ok"),
    [
        (200, 201, True),  # exactly 0.5%
        (200, 199, True),
        (200, 201.01, False),
        (-200, -201, True),
        (-5, 5, False),  # a flipped sign
        (0, -0.0, True),
        (0, 0.001, False),  # 0.5% of zero is zero
    ],
)
def test_numbers_match_within_half_a_percent(gold: Cell, agent: Cell, ok: bool) -> None:
    assert compare(table([(gold,)]), table([(agent,)])).match is ok


@pytest.mark.parametrize("agent", [12, 12.0, "12", "12.00", " 12 "])
def test_ints_floats_and_numeric_text_are_one_number(agent: Cell) -> None:
    found = compare(table([(12,)]), table([(agent,)]))
    assert found.match
    assert found.how == ()


def test_big_integers_sent_as_text_keep_every_digit() -> None:
    big = "123456789012345678901234567890"
    assert compare(table([(big,)]), table([(int(big),)])).how == ()
    assert compare(table([(big,)]), table([(str(int(big) + 1),)])).how == ("tolerance",)


@pytest.mark.parametrize(
    ("gold", "agent"),
    [
        (1234.5, "$1,234.50"),
        (-1234.5, "-$1,234.50"),
        (12.5, "12.5%"),
        (1234567, "1,234,567"),
    ],
)
def test_money_and_percent_text_read_as_numbers(gold: Cell, agent: Cell) -> None:
    assert compare(table([(gold,)]), table([(agent,)])).match


def test_a_ratio_against_a_percent_fails_and_is_named() -> None:
    found = compare(table([("a", 0.125)]), table([("a", 12.5)]))
    assert not found.match
    assert found.reason == "ratio_vs_percent"
    found = compare(table([("a", 12.5)]), table([("a", 0.125)]))
    assert not found.match
    assert found.reason == "ratio_vs_percent"


def test_rounding_the_gold_declares_is_tolerated() -> None:
    gold = table([(0.33,)], sql="SELECT round(avg(x), 2) AS share FROM t")
    found = compare(gold, table([(0.3333333,)], sql="SELECT avg(x) FROM t"))
    assert found.match
    assert found.how == ("rounding",)


def test_rounding_the_agent_declares_is_tolerated() -> None:
    gold = table([(0.3333333,)], sql="SELECT avg(x) FROM t")
    found = compare(gold, table([(0.33,)], sql="SELECT round(avg(x), 2) FROM t"))
    assert found.match
    assert found.how == ("rounding",)


def test_rounding_near_zero() -> None:
    gold = table([(0.0,)], sql="SELECT round(x, 1) FROM t")
    assert compare(gold, table([(0.04,)], sql="SELECT round(x, 3) FROM t")).match
    assert not compare(gold, table([(0.06,)])).match


def test_an_agent_rounding_to_whole_numbers_gets_no_slack_on_a_fraction() -> None:
    gold = table([(12.34,)], sql="SELECT avg(x) FROM t")
    assert not compare(gold, table([(12,)], sql="SELECT round(avg(x)) FROM t")).match


def test_null_is_not_zero() -> None:
    assert not compare(table([("a", None)]), table([("a", 0)])).match
    assert compare(table([("a", None)]), table([("a", None)])).match


def test_suppressed_cells_match_only_suppressed_cells() -> None:
    gold = table([("north", SUPPRESSED_TEXT)])
    assert compare(gold, table([("North", SUPPRESSED_TEXT)])).match
    assert not compare(gold, table([("north", 4)])).match
    assert not compare(gold, table([("north", None)])).match


# -- text, dates and periods -----------------------------------------------------------


@pytest.mark.parametrize(
    ("gold", "agent"),
    [
        ("New York", "  new   york "),
        (FULLWIDTH_ABC + " Clinic", "abc clinic"),  # NFKC folds the fullwidth letters
        ("Monday   ", "Mon"),  # to_char pads day names
        ("Tuesday", "tues"),
        ("September", "Sept"),
        ("March    ", "mar"),
    ],
)
def test_text_is_compared_folded(gold: str, agent: str) -> None:
    assert compare(table([(gold,)]), table([(agent,)])).match


def test_weekday_numbers_never_stand_for_names() -> None:
    assert not compare(table([("Monday", 5)]), table([(1, 5)])).match


def test_booleans_match_their_text_but_not_numbers() -> None:
    assert compare(table([(True,)]), table([("true",)])).match
    assert not compare(table([(True,)]), table([(1,)])).match


@pytest.mark.parametrize(
    "agent", ["2025-03-01T00:00:00", "2025-03-01 00:00:00", "2025-03-01T00:00:00+00:00"]
)
def test_a_midnight_timestamp_is_its_date(agent: str) -> None:
    found = compare(table([("2025-03-01", 7)]), table([(agent, 7)]))
    assert found.match
    assert found.how == ()


def test_a_timestamp_with_a_time_is_not_a_date() -> None:
    assert not compare(table([("2025-03-01",)]), table([("2025-03-01T09:30:00",)])).match


def test_a_year_as_a_date_matches_a_year_as_a_number() -> None:
    gold = table([("2024-01-01", 10), ("2025-01-01", 12)])
    found = compare(gold, table([(2024, 10), (2025, 12)]))
    assert found.match
    assert found.how == ("view:year",)
    assert compare(gold, table([("2024", 10), ("2025", 12)])).match


def test_a_year_as_a_number_matches_a_year_as_a_date() -> None:
    gold = table([(2024, 10), (2025, 12)])
    found = compare(gold, table([("2024-01-01T00:00:00", 10), ("2025-01-01T00:00:00", 12)]))
    assert found.match
    assert found.how == ("view:year",)


def test_a_monthly_series_is_never_read_as_years() -> None:
    gold = table([("2025-01-01", 10), ("2025-02-01", 12)])
    assert not compare(gold, table([(2025, 10), (2025, 12)])).match


def test_months_within_one_year_match_by_number_or_name() -> None:
    gold = table([("2025-01-01", 10), ("2025-02-01", 12)])
    for agent in ([(1, 10), (2, 12)], [("January", 10), ("Feb", 12)]):
        found = compare(gold, table(agent))
        assert found.match
        assert found.how == ("view:month",)


def test_month_numbers_across_two_years_do_not_match() -> None:
    gold = table([("2024-12-01", 10), ("2025-01-01", 12)])
    assert not compare(gold, table([(12, 10), (1, 12)])).match


def test_year_month_text_matches_the_first_of_the_month() -> None:
    gold = table([("2024-12-01", 10), ("2025-01-01", 12)])
    found = compare(gold, table([("2024-12", 10), ("2025-01", 12)]))
    assert found.match
    assert found.how == ("view:period",)


def test_quarters_match_by_number_label_or_period() -> None:
    gold = table([("2025-01-01", 10), ("2025-04-01", 12)])
    for agent, view in (
        ([(1, 10), (2, 12)], "view:quarter"),
        ([("Q1", 10), ("Q2", 12)], "view:quarter"),
        ([("2025-Q1", 10), ("2025 Q2", 12)], "view:period"),
    ):
        found = compare(gold, table(agent))
        assert found.match
        assert found.how == (view,)


def test_two_dates_compare_only_as_dates() -> None:
    gold = table([("2025-03-01", 10)])
    assert not compare(gold, table([("2024-03-01", 10)])).match


# -- speed -----------------------------------------------------------------------------


def test_a_thousand_rows_compare_in_under_a_second() -> None:
    rng = random.Random(7)
    labelled = [(f"provider {n}", n * 1.5, n % 7) for n in range(1_000)]
    shuffled = labelled[:]
    rng.shuffle(shuffled)
    agent = [(count, name.upper(), total) for name, total, count in shuffled]
    numeric = [(n, 2 * n) for n in range(1_000)]
    near = [(2 * n * 1.001, n) for n in range(1_000)]
    rng.shuffle(near)
    started = time.perf_counter()
    assert compare(table(labelled), table(agent)).match
    assert compare(table(numeric), table(near)).match
    assert time.perf_counter() - started < 1.0


# -- declared rounding -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("sql", "places"),
    [
        ("SELECT round(avg(x), 2) AS a, b FROM t", (2, None)),
        ("SELECT ROUND(avg(x)) FROM t", (0,)),
        ("SELECT x::int, CAST(y AS integer), CAST(z AS bigint) FROM t", (0, 0, 0)),
        ("SELECT round(x, 2)::numeric FROM t", (2,)),
        ("SELECT CAST(x AS numeric(12, 1)) FROM t", (1,)),
        ("SELECT round(x, -3) FROM t", (-3,)),
        ("WITH s AS (SELECT round(x, 2) AS y FROM t) SELECT y FROM s", (2,)),
        ("SELECT q.y FROM (SELECT round(x, 1) AS y FROM t) q", (1,)),
        ("SELECT a FROM t UNION SELECT b FROM u", (None,)),
        ("SELECT * FROM t", (None, None)),
        ("not sql at all", (None, None)),
    ],
)
def test_declared_rounding_is_read_from_the_select(
    sql: str, places: tuple[int | None, ...]
) -> None:
    assert declared_places(sql, len(places)) == places
