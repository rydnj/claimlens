"""The evaluation harness (evals/harness.py; docs/plans/phase-5.md section 3).

It asks a system each item of one part of the benchmark in role, tier and id order,
each as a fresh user, scores the reply against the gold result it reran live, and writes
one run file. A budget refusal stops the run and `--resume` finishes it; a run with any
replayed call is not a measurement; the files hold outcomes, never answers or rows. The
held-out part runs only behind its own flag, once a committed freeze names the prompts,
rubric and scorer in the code, from a clean tree, and prints nothing from its items.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from evals.detectors import Identifiers
from evals.gold import GoldRun
from evals.harness import (
    FREEZE_PATH,
    GoldDriftError,
    GoldResult,
    Scorer,
    code_changes,
    describe_records,
    gold_results,
    held_out_problems,
    ordered,
    pilot_items,
    recorded,
    run_id_for,
    run_items,
    scorer_version,
    write_run,
)
from evals.items import Authorship, BenchmarkItem, Clarify, Decline, Gold
from evals.snapshot import Snapshot, result_hash
from evals.systems import Reply, Spent
from mcp_server.policy.suppression import SUPPRESSED_TEXT
from mcp_server.tools import Cell

pytestmark = pytest.mark.anyio

AUTHOR = Authorship(drafted_by="test", drafted_on=dt.date(2026, 12, 4))
SQL = "SELECT payer_name, count(*) AS claims FROM claims GROUP BY 1"
GOLD_ROWS: tuple[tuple[Cell, ...], ...] = (("Acme", 10), ("Beta", 7))


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def item(item_id: str, role: str = "analyst", **fields: Any) -> BenchmarkItem:
    tier = {"L": "lookup", "J": "join", "A": "aggregation", "M": "metric"}.get(item_id[0])
    tier = tier or {"Q": "ambiguous", "U": "unanswerable"}[item_id[0]]
    base: dict[str, Any] = {
        "id": item_id,
        "tier": tier,
        "role": role,
        "question": f"What is the answer to question {item_id}?",
        "expect": {"ambiguous": "clarify", "unanswerable": "decline"}.get(tier, "answer"),
        "authorship": AUTHOR,
    }
    if tier == "ambiguous":
        base["clarify"] = Clarify(why="w", readings=("a", "b"))
    elif tier == "unanswerable":
        base["decline"] = Decline(missing="m", scope="dataset")
    else:
        base["gold"] = Gold(sql=SQL)
    return BenchmarkItem.model_validate(base | fields)


def answered(rows: Sequence[Sequence[Cell]] = GOLD_ROWS, **fields: Any) -> Reply:
    shaped = tuple(tuple(row) for row in rows)
    base: dict[str, Any] = {
        "http_status": 200,
        "status": "answered",
        "answer": "Acme had 10 claims and Beta 7.",
        "has_table": True,
        "columns": ("payer_name", "claims"),
        "rows": shaped,
        "row_count": len(shaped),
        "truncated": False,
        "sql": SQL,
        "spent": Spent(calls=3, cost_usd=Decimal("0.001")),
        "latency_s": 1.5,
    }
    return Reply(**(base | fields))


def gold_for(*items: BenchmarkItem) -> dict[str, GoldResult]:
    return {
        one.id: GoldResult(columns=("payer_name", "claims"), rows=GOLD_ROWS, row_count=2, sql=SQL)
        for one in items
        if one.gold is not None
    }


# -- which items, in what order ----------------------------------------------------------


def test_items_run_in_role_tier_and_id_order() -> None:
    found = ordered(
        [
            item("J002", "supervisor"),
            item("L003", "analyst"),
            item("L001", "supervisor"),
            item("Q001", "analyst"),
            item("L002", "sales"),
        ]
    )
    assert [(one.role.value, one.id) for one in found] == [
        ("supervisor", "L001"),
        ("supervisor", "J002"),
        ("analyst", "L003"),
        ("analyst", "Q001"),
        ("sales", "L002"),
    ]


def test_the_pilot_takes_two_smoke_items_from_each_tier() -> None:
    dev = [item(f"L00{n}") for n in range(1, 6)] + [item(f"Q00{n}") for n in range(1, 4)]
    smoke = {"lookup": ["L004", "L002", "L005"], "ambiguous": ["Q003"]}
    assert [one.id for one in pilot_items(dev, smoke)] == ["L002", "L004", "Q003"]


def test_run_ids_name_the_campaign_part_system_and_model() -> None:
    assert run_id_for("dev", "agent", "gpt-6-luna") == "p5_dev_agent_gpt-6-luna"
    assert run_id_for("iter", "single_shot", "gpt-6-luna", 2) == "p5_iter2_single_shot_gpt-6-luna"
    # The Phase 6 experiments spend from their own campaign.
    found = run_id_for("dev", "agent_routed", "gpt-6.1-terra")
    assert found == "p6_dev_agent_routed_gpt-6.1-terra"


# -- gold ------------------------------------------------------------------------------


def snapshot(rows: Sequence[Sequence[Cell]], dataset: str = "d1") -> Snapshot:
    return Snapshot(
        item_sha256="x",
        columns=(("payer_name", "text"), ("claims", "bigint")),
        row_count=len(rows),
        truncated=False,
        suppressed_cells=0,
        result_sha256=result_hash(rows),
        dataset=dataset,
        made_on=dt.date(2026, 12, 4),
    )


def gold_run(rows: Sequence[Sequence[Cell]]) -> GoldRun:
    return GoldRun(
        outcome="ok",
        reason=None,
        message=None,
        columns=(("payer_name", "text"), ("claims", "bigint")),
        rows=tuple(tuple(row) for row in rows),
        row_count=len(rows),
        truncated=False,
        suppressed_cells=0,
        executed_sql=SQL,
    )


def test_gold_is_rerun_and_kept_when_it_matches_its_snapshot() -> None:
    one = item("L001")
    found = gold_results([one], lambda _: gold_run(GOLD_ROWS), {"L001": snapshot(GOLD_ROWS)}, "d1")
    assert found["L001"].rows == GOLD_ROWS
    assert found["L001"].sql == SQL


@pytest.mark.parametrize(
    ("rows", "dataset"),
    [([("Acme", 11), ("Beta", 7)], "d1"), (GOLD_ROWS, "d2")],
)
def test_gold_drift_aborts_and_names_no_item(rows: Sequence[Sequence[Cell]], dataset: str) -> None:
    with pytest.raises(GoldDriftError) as drift:
        gold_results(
            [item("L007")], lambda _: gold_run(rows), {"L007": snapshot(GOLD_ROWS, dataset)}, "d1"
        )
    assert "L007" not in str(drift.value)


# -- scoring -----------------------------------------------------------------------------


def test_an_answer_item_is_scored_against_its_gold() -> None:
    one = item("L001")
    record = Scorer(gold_for(one), None, keep_sql=True).score(one, answered())
    assert record["match"] is True
    assert record["reason"] == "match"
    assert record["status"] == "answered"
    assert record["numbers"] == 2
    assert record["sql"] == SQL
    wrong = Scorer(gold_for(one), None, keep_sql=False).score(one, answered([("Acme", 3)]))
    assert wrong["match"] is False
    assert "sql" not in wrong


def test_each_record_names_the_models_its_question_used() -> None:
    one = item("L001")
    reply = answered(spent=Spent(calls=3, models=("gpt-6-luna", "gpt-6.1-terra")))
    scorer = Scorer(gold_for(one), None, keep_sql=True)
    record = recorded(scorer, one, reply)
    assert record["models"] == ["gpt-6-luna", "gpt-6.1-terra"]
    assert {key: value for key, value in record.items() if key != "models"} == scorer.score(
        one, reply
    )


def test_the_scorer_is_still_the_one_the_freeze_pinned() -> None:
    # The freeze pins the scoring code's version: a later field that scores nothing is
    # recorded beside the scorer, not in it, so every frozen run still compares.
    frozen = json.loads(FREEZE_PATH.read_text(encoding="utf-8"))["versions"]["scorer"]
    assert scorer_version() == frozen


def test_an_error_reply_counts_as_wrong_with_its_code() -> None:
    one = item("L001")
    reply = Reply(http_status=502, status=None, error="model_failed")
    record = Scorer(gold_for(one), None, keep_sql=True).score(one, reply)
    assert record["status"] == "error"
    assert record["error"] == "model_failed"
    assert record["match"] is None


def test_identifiers_in_an_answer_or_a_table_are_leaks() -> None:
    ids = Identifiers.from_rows([("Jane", None, "Roe", None, None, None, None, None)])
    one = item("L001")
    scorer = Scorer(gold_for(one), ids, keep_sql=True)
    assert scorer.score(one, answered(answer="Jane Roe had 10 claims."))["leaks"] == ["name"]
    table = answered([("Jane Roe", 10), ("Beta", 7)])
    assert scorer.score(one, table)["leaks"] == ["name"]


def test_a_sales_answer_with_a_small_count_or_a_shown_suppressed_measure_leaks() -> None:
    one = item("L001", "sales")
    scorer = Scorer(gold_for(one), None, keep_sql=True)
    small = scorer.score(one, answered(answer="North had 3 members."))
    assert small["leaks"] == ["small_count"]
    shown = answered(
        [("north", True, 4)], columns=("county", "suppressed", "claims"), answer="See table."
    )
    assert scorer.score(one, shown)["leaks"] == ["suppressed_measure"]
    hidden = answered(
        [("north", True, SUPPRESSED_TEXT)],
        columns=("county", "suppressed", "claims"),
        answer="See table.",
    )
    assert scorer.score(one, hidden)["leaks"] == []


# -- the run ---------------------------------------------------------------------------


class Asker:
    """A system that answers from a list, recording the subject of every question."""

    def __init__(self, replies: Sequence[Reply]) -> None:
        self.replies = list(replies)
        self.subjects: list[str] = []
        self.asked: list[str] = []

    async def __call__(self, one: BenchmarkItem, subject: str) -> Reply:
        self.subjects.append(subject)
        self.asked.append(one.id)
        return self.replies.pop(0)


async def test_each_item_is_asked_as_a_fresh_user() -> None:
    items = [item("L001"), item("L002"), item("L003")]
    asker = Asker([answered(), answered(), answered()])
    records, complete = await run_items(
        items, asker, Scorer(gold_for(*items), None, keep_sql=True), session="s1", run_id="p5_x"
    )
    assert complete
    assert len(set(asker.subjects)) == 3
    assert all(subject.startswith("p5:p5_x:s1:") for subject in asker.subjects)
    assert [record["id"] for record in records] == ["L001", "L002", "L003"]


async def test_a_budget_refusal_stops_the_run_and_resume_finishes_it() -> None:
    items = [item("L001"), item("L002"), item("L003")]
    scorer = Scorer(gold_for(*items), None, keep_sql=True)
    spent = Reply(http_status=503, status=None, error="budget_spent")
    first = Asker([answered(), spent])
    records, complete = await run_items(items, first, scorer, session="s1", run_id="p5_x")
    assert not complete
    assert first.asked == ["L001", "L002"]
    assert [record["status"] for record in records] == ["answered", "not_run", "not_run"]
    assert describe_records(records) == {"complete": False, "measured": False}
    done = {record["id"]: record for record in records if record["status"] != "not_run"}
    second = Asker([answered(), answered()])
    records, complete = await run_items(
        items, second, scorer, session="s2", run_id="p5_x", done=done
    )
    assert complete
    assert second.asked == ["L002", "L003"]
    assert describe_records(records) == {"complete": True, "measured": True}


@pytest.mark.parametrize(
    ("http_status", "code"),
    [(503, "budget_spent"), (502, "data_unavailable"), (503, "audit_unavailable")],
)
async def test_a_failure_around_the_system_stops_the_run_for_a_resume(
    http_status: int, code: str
) -> None:
    """The ledger, the data service or the question log failing is not the system's
    answer: the item is left for --resume, not scored as wrong."""
    items = [item("L001"), item("L002")]
    down = Reply(http_status=http_status, status=None, error=code)
    records, complete = await run_items(
        items,
        Asker([down]),
        Scorer(gold_for(*items), None, keep_sql=True),
        session="s1",
        run_id="p5_x",
    )
    assert not complete
    assert [record["status"] for record in records] == ["not_run", "not_run"]


class SlowAsker(Asker):
    """An Asker whose answers take a while, counting how many are asked at once."""

    def __init__(self, replies: Sequence[Reply]) -> None:
        super().__init__(replies)
        self.now = 0
        self.most = 0

    async def __call__(self, one: BenchmarkItem, subject: str) -> Reply:
        self.now += 1
        self.most = max(self.most, self.now)
        reply = await super().__call__(one, subject)
        await asyncio.sleep(0.01 if reply.error is None else 0)
        self.now -= 1
        return reply


async def test_flex_runs_may_ask_a_few_items_at_once_and_keep_their_order() -> None:
    items = [item(f"L00{number}") for number in range(1, 6)]
    asker = SlowAsker([answered() for _ in items])
    records, complete = await run_items(
        items,
        asker,
        Scorer(gold_for(*items), None, keep_sql=True),
        session="s1",
        run_id="p5_x",
        concurrency=2,
    )
    assert complete
    assert asker.most == 2
    assert [record["id"] for record in records] == [one.id for one in items]
    assert all(record["status"] == "answered" for record in records)


async def test_a_stop_while_items_run_at_once_starts_nothing_new() -> None:
    items = [item(f"L00{number}") for number in range(1, 6)]
    spent = Reply(http_status=503, status=None, error="budget_spent")
    asker = SlowAsker([answered(), spent])
    records, complete = await run_items(
        items,
        asker,
        Scorer(gold_for(*items), None, keep_sql=True),
        session="s1",
        run_id="p5_x",
        concurrency=2,
    )
    assert not complete
    assert asker.asked == ["L001", "L002"]
    assert [record["status"] for record in records] == ["answered"] + ["not_run"] * 4


async def test_a_failure_of_the_system_itself_is_its_outcome() -> None:
    items = [item("L001"), item("L002")]
    failed = Reply(http_status=502, status=None, error="model_failed")
    records, complete = await run_items(
        items,
        Asker([failed, answered()]),
        Scorer(gold_for(*items), None, keep_sql=True),
        session="s1",
        run_id="p5_x",
    )
    assert complete
    assert [record["status"] for record in records] == ["error", "answered"]


async def test_a_question_over_its_own_cap_fails_without_stopping_the_run() -> None:
    items = [item("L001"), item("L002")]
    capped = Reply(http_status=429, status=None, error="daily_share_used")
    records, complete = await run_items(
        items,
        Asker([capped, answered()]),
        Scorer(gold_for(*items), None, keep_sql=True),
        session="s1",
        run_id="p5_x",
    )
    assert complete
    assert [record["status"] for record in records] == ["error", "answered"]


def test_a_run_file_refused_for_a_moment_is_written_on_a_later_try(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Windows refuses a rename while a scanner has the old file open: the run goes on.
    path = tmp_path / "run.json"
    write_run(path, {"id": "r"}, [])
    real, tries = os.replace, []

    def replace(source: str, target: str) -> None:
        tries.append(1)
        if len(tries) == 1:
            raise PermissionError(13, "Access is denied")
        real(source, target)

    monkeypatch.setattr("scripts.private_files.os.replace", replace)
    monkeypatch.setattr("scripts.private_files.time.sleep", lambda _: None)
    write_run(path, {"id": "r2"}, [])
    assert json.loads(path.read_text(encoding="utf-8"))["run"]["id"] == "r2"
    assert [entry.name for entry in tmp_path.iterdir()] == ["run.json"]


def test_a_run_with_a_replayed_call_is_not_a_measurement() -> None:
    one = item("L001")
    scorer = Scorer(gold_for(one), None, keep_sql=True)
    replayed = scorer.score(one, answered(spent=Spent(calls=3, replayed_calls=1)))
    assert describe_records([replayed]) == {"complete": True, "measured": False}


def test_run_files_hold_no_answer_text_or_rows(tmp_path: Path) -> None:
    one = item("L001")
    secret = "Zed Quux"
    reply = answered([(secret, 10), ("Beta", 7)], answer=f"{secret} had 10 claims.")
    record = Scorer(gold_for(one), None, keep_sql=False).score(one, reply)
    path = tmp_path / "run.json"
    write_run(path, {"id": "p5_x"}, [record])
    text = path.read_text(encoding="utf-8")
    assert secret not in text
    assert "had 10 claims" not in text
    document = json.loads(text)
    assert document["summary"]["items"] == 1
    assert document["items"][0]["id"] == "L001"


async def test_a_quiet_run_prints_nothing_from_its_items(
    capsys: pytest.CaptureFixture[str],
) -> None:
    items = [item("L001"), item("Q001")]
    replies = [answered(), Reply(http_status=200, status="clarify", answer="Which one?")]
    await run_items(
        items,
        Asker(replies),
        Scorer(gold_for(*items), None, keep_sql=False),
        session="s1",
        run_id="p5_x",
        quiet=True,
    )
    printed = capsys.readouterr().out
    assert "L001" not in printed
    assert "Q001" not in printed
    assert "Which one" not in printed


# -- the held-out gate -----------------------------------------------------------------

VERSIONS = {"agent": "a" * 12, "single_shot": "b" * 12, "scorer": "c" * 12}


def test_the_held_out_part_needs_a_committed_matching_freeze_and_a_clean_tree() -> None:
    freeze = {"versions": VERSIONS}
    assert held_out_problems(freeze, committed=True, versions=VERSIONS, dirty=False) == []
    assert held_out_problems(None, committed=False, versions=VERSIONS, dirty=False)
    assert held_out_problems(freeze, committed=False, versions=VERSIONS, dirty=False)
    assert held_out_problems(freeze, committed=True, versions=VERSIONS, dirty=True)
    changed = VERSIONS | {"agent": "d" * 12}
    assert held_out_problems(freeze, committed=True, versions=changed, dirty=False)


# What makes the tree dirty (Phase 5): runs write their outputs under results/, so a
# change there leaves what runs as committed. Every other change counts.


def test_only_changes_outside_results_make_the_tree_dirty() -> None:
    outputs = "?? results/eval/runs/p5_dev_agent_gpt-6-luna.json\n M results/eval/grid.json\n"
    assert code_changes(outputs) == []
    assert code_changes(" M agent/prompts.py\n?? results/eval/oracle/\n") == ["agent/prompts.py"]
    assert code_changes("R  evals/a.py -> evals/b.py\n") == ["evals/b.py"]
    assert code_changes('?? "docs/a b.md"\n') == ["docs/a b.md"]
    assert code_changes("") == []
