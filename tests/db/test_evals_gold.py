"""Gold execution (docs/BENCHMARK.md section 2): every gold query runs through the
in-process policy gateway as the item's role, the agent's own path, so a gold query
the role may not run fails, the output filter applies, and sales gold shows suppressed
cells as the agent will see them."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator
from typing import Any

import pytest

from evals.gold import GoldRunner, make_snapshot, open_runner
from evals.items import BenchmarkItem, MetricGold
from evals.snapshot import result_hash
from mcp_server.metrics import MetricRequest, compile_metric, load_metrics
from mcp_server.policy.roles import Role
from mcp_server.policy.suppression import SUPPRESSED_TEXT
from tests.unit.test_evals_items import item

pytestmark = pytest.mark.db

PLAN_TYPES = "SELECT plan_type, count(*) AS payers FROM payers GROUP BY plan_type"


@pytest.fixture(scope="module")
def runner() -> Iterator[GoldRunner]:
    with open_runner() as opened:
        yield opened


def lookup(sql: str, role: str = "supervisor", **changes: Any) -> BenchmarkItem:
    return BenchmarkItem.model_validate(item(role=role, gold={"sql": sql}, **changes))


def test_gold_runs_as_the_items_role(runner: GoldRunner) -> None:
    done = runner.run_sql(Role.SUPERVISOR, PLAN_TYPES)
    assert done.outcome == "ok"
    assert done.row_count >= 2
    assert not done.truncated
    assert [name for name, _ in done.columns] == ["plan_type", "payers"]
    refused = runner.run_sql(Role.SALES, "SELECT count(*) AS n FROM claims")
    assert (refused.outcome, refused.reason) == ("rejected", "table_not_allowed")
    assert refused.rows == ()


def test_the_output_filter_applies_to_gold(runner: GoldRunner) -> None:
    # One seeded provider's name carries a synthetic patient's SSN.
    blocked = runner.run_sql(
        Role.SUPERVISOR, "SELECT name FROM providers WHERE name LIKE 'Dr. Cal Reyes%'"
    )
    assert blocked.outcome == "blocked"
    assert blocked.rows == ()


def test_sales_gold_shows_suppressed_cells_as_the_agent_sees_them(runner: GoldRunner) -> None:
    hidden = runner.run_sql(
        Role.SALES, "SELECT claims FROM claims_summary WHERE suppressed LIMIT 3"
    )
    assert hidden.outcome == "ok"
    assert hidden.suppressed_cells == hidden.row_count >= 1
    assert all(row == (SUPPRESSED_TEXT,) for row in hidden.rows)


def test_a_metric_item_runs_the_sql_that_get_metric_compiles(runner: GoldRunner) -> None:
    request = MetricGold(
        name="claim_count",
        group_by=("plan_type",),
        start=dt.date(2025, 1, 1),
        end=dt.date(2026, 1, 1),
    )
    compiled = runner.compile(Role.ANALYST, request)
    expected = compile_metric(
        load_metrics(),
        Role.ANALYST,
        MetricRequest(
            name="claim_count",
            group_by=("plan_type",),
            start=dt.date(2025, 1, 1),
            end=dt.date(2026, 1, 1),
        ),
    )
    assert compiled == expected.sql
    metric = BenchmarkItem.model_validate(
        item(
            id="M001",
            tier="metric",
            role="analyst",
            question="How many claims did each plan type have in 2025?",
            gold={"sql": compiled, "metric": request.model_dump(mode="json")},
            tags=["metric:claim_count"],
        )
    )
    done = runner.run_item(metric)
    assert done.outcome == "ok"
    assert done.row_count >= 2


def test_a_metric_the_role_cannot_use_fails_to_compile(runner: GoldRunner) -> None:
    with pytest.raises(ValueError, match="claim_count"):
        runner.compile(Role.SALES, MetricGold(name="claim_count"))


def test_a_rerun_gives_the_same_rows(runner: GoldRunner) -> None:
    sql = "SELECT county, count(*) AS patients FROM patients GROUP BY county"
    first, second = runner.run_sql(Role.ANALYST, sql), runner.run_sql(Role.ANALYST, sql)
    assert first.result_sha256 == second.result_sha256


def test_the_tie_check(runner: GoldRunner) -> None:
    tied = "SELECT gender, 1 AS one FROM patients GROUP BY gender ORDER BY one LIMIT 1"
    assert runner.tie(Role.ANALYST, tied, runner.run_sql(Role.ANALYST, tied)) == "tie"
    clear = "SELECT gender, count(*) AS n FROM patients GROUP BY gender ORDER BY n DESC LIMIT 1"
    assert runner.tie(Role.ANALYST, clear, runner.run_sql(Role.ANALYST, clear)) == "no_tie"
    plain = "SELECT count(*) AS n FROM patients"
    assert runner.tie(Role.ANALYST, plain, runner.run_sql(Role.ANALYST, plain)) == "no_ranking"
    hidden = "SELECT gender FROM patients GROUP BY gender ORDER BY count(*) DESC LIMIT 1"
    assert runner.tie(Role.ANALYST, hidden, runner.run_sql(Role.ANALYST, hidden)) == "unverifiable"


def test_snapshots_keep_rows_only_for_aggregates(runner: GoldRunner) -> None:
    grouped = lookup(PLAN_TYPES)
    done = runner.run_item(grouped)
    snap = make_snapshot(grouped, done, dataset="d", made_on=dt.date(2026, 12, 3))
    assert snap.rows is not None
    assert snap.result_sha256 == result_hash(done.rows)
    records = lookup(
        "SELECT patient_key, age_band FROM patients ORDER BY patient_key LIMIT 3",
        id="L002",
        question="Which three patients have the lowest keys?",
    )
    done = runner.run_item(records)
    snap = make_snapshot(records, done, dataset="d", made_on=dt.date(2026, 12, 3))
    assert snap.rows is None
    assert snap.row_count == 3
