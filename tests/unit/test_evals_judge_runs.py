"""Rating answers with the judge (evals/judge_runs.py): a few at once, a spend cap stops
it with nothing new started, and a rating the model cannot give is kept as an error.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from agent.llm.client import LlmError
from agent.llm.fake import ScriptedLlm
from agent.llm.ledger import BudgetExceededError
from evals.judge import Judgement, Shown
from evals.judge_runs import rate_each

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def rating() -> Judgement:
    return Judgement(
        reason="Fine.", answers_question=True, consistent_with_result=True, caveats="not_needed"
    )


def answers(count: int) -> dict[str, Shown]:
    return {
        f"L00{number}": Shown(
            question="How many claims?",
            answer="There were 10.",
            sql="SELECT 10",
            columns=("claims",),
            rows=((10,),),
            row_count=1,
            truncated=False,
            suppressed_cells=0,
        )
        for number in range(1, count + 1)
    }


async def test_each_answer_is_rated_and_saved_as_it_goes() -> None:
    saved: list[int] = []
    judged, finished = await rate_each(
        ScriptedLlm({"judge": [rating(), rating(), rating()]}),
        answers(3),
        judge_model="gpt-5.6-luna",
        run_id="p5_judge_x",
        done={},
        on_each=lambda found: saved.append(len(found)),
        concurrency=2,
    )
    assert finished
    assert set(judged) == {"L001", "L002", "L003"}
    assert all(value["verdict"] is True for value in judged.values())
    assert sorted(saved) == [1, 2, 3]


async def test_a_spend_cap_stops_it_and_starts_nothing_new() -> None:
    refused = BudgetExceededError("run", Decimal("0.1"), Decimal("0.1"), Decimal("0.01"))
    llm = ScriptedLlm({"judge": [rating(), refused, rating()]})
    judged, finished = await rate_each(
        llm,
        answers(4),
        judge_model="gpt-5.6-luna",
        run_id="p5_judge_x",
        done={},
        on_each=lambda found: None,
    )
    assert not finished
    assert list(judged) == ["L001"]
    assert len(llm.requests) == 2


async def test_a_failed_rating_is_kept_as_an_error_and_done_answers_are_skipped() -> None:
    done: dict[str, Any] = {"L001": {"verdict": False}}
    llm = ScriptedLlm({"judge": [LlmError("no usable answer"), rating()]})
    judged, finished = await rate_each(
        llm,
        answers(3),
        judge_model="gpt-5.6-luna",
        run_id="p5_judge_x",
        done=done,
        on_each=lambda found: None,
    )
    assert finished
    assert judged["L001"] == {"verdict": False}
    assert judged["L002"] == {"error": "judge_failed"}
    assert judged["L003"]["verdict"] is True
    assert all(
        request.subject and request.subject.startswith("p5:p5_judge_x:") for request in llm.requests
    )
