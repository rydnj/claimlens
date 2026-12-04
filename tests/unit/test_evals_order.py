"""The tie check's SQL side (docs/BENCHMARK.md): a top-N gold query is rerun with one row
more, and the rows on either side of the cut are compared on the ORDER BY columns, which
must be output columns so the comparison can see them."""

from __future__ import annotations

import pytest
import sqlglot

from evals.gold import key_indices, ranking

pytestmark = pytest.mark.unit


def test_a_query_without_order_and_limit_is_no_ranking() -> None:
    assert ranking("SELECT count(*) AS n FROM claims") is None
    assert ranking("SELECT name FROM payers ORDER BY name") is None


def test_a_limit_without_order_is_flagged() -> None:
    found = ranking("SELECT name FROM payers LIMIT 3")
    assert found is not None
    assert found.limit == 3
    assert not found.ordered


def test_the_rerun_asks_for_one_row_more() -> None:
    found = ranking("SELECT name, n FROM t ORDER BY n DESC LIMIT 5")
    assert found is not None
    assert found.limit == 5
    rerun = sqlglot.parse_one(found.sql_with_limit(6), read="postgres")
    limit = rerun.args["limit"]
    assert limit.expression.this == "6"
    assert rerun.args["order"] is not None


@pytest.mark.parametrize(
    ("sql", "columns", "indices"),
    [
        ("SELECT name, n FROM t ORDER BY n DESC LIMIT 5", ["name", "n"], [1]),
        (
            "SELECT name, count(*) AS n FROM t GROUP BY name ORDER BY 2 DESC LIMIT 5",
            ["name", "n"],
            [1],
        ),
        (
            "SELECT name, count(*) FROM t GROUP BY name ORDER BY count(*) DESC LIMIT 5",
            ["name", "count"],
            [1],
        ),
        ("SELECT name, n FROM t ORDER BY n DESC, name LIMIT 5", ["name", "n"], [1, 0]),
        ("SELECT t.name, t.n FROM t ORDER BY t.n DESC LIMIT 5", ["name", "n"], [1]),
    ],
)
def test_order_keys_map_to_output_columns(sql: str, columns: list[str], indices: list[int]) -> None:
    found = ranking(sql)
    assert found is not None
    assert key_indices(found, columns) == indices


def test_an_order_key_outside_the_output_cannot_be_checked() -> None:
    found = ranking("SELECT name FROM t ORDER BY n DESC LIMIT 5")
    assert found is not None
    assert key_indices(found, ["name"]) is None


def test_an_offset_cannot_be_checked() -> None:
    found = ranking("SELECT name, n FROM t ORDER BY n DESC LIMIT 5 OFFSET 5")
    assert found is not None
    assert key_indices(found, ["name", "n"]) is None
