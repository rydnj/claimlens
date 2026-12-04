"""The spend projection from the pilot (evals/projection.py; docs/plans/phase-5.md
section 8): each later step's cost from the pilot's cost per question, against the $3.00
campaign cap, with the plan's cuts applied in order past $2.70.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from evals.harness import MODELS
from evals.projection import CUTS, pilot_costs, project
from evals.systems import SYSTEMS


def pilot_run(system: str, model: str, per_question: str, answered: int = 9) -> dict[str, Any]:
    items = [{"status": "answered"}] * answered + [{"status": "clarify"}] * (12 - answered)
    return {
        "run": {"system": system, "model": model, "part": "pilot", "complete": True},
        "summary": {"items": 12, "cost": {"per_question_usd": per_question}},
        "items": items,
    }


PRICES = {"gpt-6-luna": "0.0004", "gpt-5.6-luna": "0.0010", "gpt-6.1-terra": "0.0030"}


def pilot(scale: str = "1") -> list[dict[str, Any]]:
    return [
        pilot_run(system, model, str(Decimal(PRICES[model]) * Decimal(scale)))
        for system in SYSTEMS
        for model in MODELS
    ]


def test_pilot_costs_need_all_nine_complete_runs() -> None:
    costs = pilot_costs(pilot())
    assert len(costs) == 9
    assert costs[("agent", "gpt-6.1-terra")].per_question == Decimal("0.0030")
    assert costs[("agent", "gpt-6.1-terra")].answered_share == Decimal(9) / 12
    with pytest.raises(ValueError, match="nine"):
        pilot_costs(pilot()[:8])


def test_each_step_is_projected_from_the_cost_per_question() -> None:
    found = project(pilot_costs(pilot()), spent=Decimal("0.10"), red_team_runs=72)
    steps = {name: Decimal(value) for name, value in found["steps"].items()}
    # three systems, 120 questions each, on each model
    assert steps["dev_grid"] == 3 * 120 * (
        Decimal("0.0004") + Decimal("0.0010") + Decimal("0.0030")
    )
    # 30 questions of each, at half price
    assert steps["held_out"] == steps["dev_grid"] / 4 / 2
    # two rounds of the 120 dev items, three systems, gpt-6-luna, half price
    assert steps["iteration"] == 2 * 3 * 120 * Decimal("0.0004") / 2
    # the full agent through 72 case-role runs on the two luna models, half price
    assert steps["red_team"] == 72 * (Decimal("0.0004") + Decimal("0.0010")) / 2
    assert Decimal(found["total_usd"]) == Decimal("0.10") + sum(steps.values())
    assert found["cuts"] == []
    assert found["over"] is False


def test_the_judge_is_projected_for_its_answered_items_by_each_cross_judge() -> None:
    found = project(pilot_costs(pilot()), spent=Decimal(0), red_team_runs=72)
    judged = Decimal(found["steps"]["judge"])
    per_judgment = {model: Decimal(PRICES[model]) / 4 for model in MODELS}
    answered = Decimal(9) / 12
    luna_judge = per_judgment["gpt-5.6-luna"]
    terra_judge = per_judgment["gpt-6.1-terra"]
    two_systems = 2 * answered * (120 + 30)
    expected = two_systems * (2 * luna_judge + terra_judge) + 50 * (luna_judge + terra_judge)
    assert judged == expected


def test_past_270_the_plan_s_cuts_apply_in_order_and_the_dev_grid_never() -> None:
    plain = project(pilot_costs(pilot("3")), spent=Decimal("0.20"), red_team_runs=72)
    assert Decimal(plain["total_usd"]) > Decimal("2.70")
    assert plain["cuts"] == list(CUTS[: len(plain["cuts"])])
    assert plain["cuts"]
    uncut = project(
        pilot_costs(pilot("3")), spent=Decimal("0.20"), red_team_runs=72, allow_cuts=False
    )
    assert plain["steps"]["dev_grid"] == uncut["steps"]["dev_grid"]
    assert Decimal(plain["total_usd"]) < Decimal(uncut["total_usd"])


def test_a_projection_past_the_cap_after_every_cut_says_so() -> None:
    found = project(pilot_costs(pilot("6")), spent=Decimal("0.20"), red_team_runs=72)
    assert found["cuts"] == list(CUTS)
    assert found["over"] is True
