"""The spend projection, from the pilot (docs/plans/phase-5.md section 8).

    uv run python -m evals project

The pilot asked 12 dev items of each system on each model at the standard tier, and its
run files give each pair's cost per question and share of answered items. From them,
and the campaign's spend so far, this projects the rest of Phase 5 against its cap:

- iteration: up to two rounds of the 120 dev items, the three systems, gpt-6-luna, flex;
- the dev grid: 120 questions of each system on each model, standard;
- the held-out runs: 30 questions of each, flex;
- the judge, flex: calibration (each judge rates the 50 labelled answers) and every
  answered item of the agent systems' dev and held-out runs, by its model's judge. A
  judge call is taken to cost half a full-agent question on the judge's model (one call
  over about the answer call's input, against three calls): a guess that calibration's
  real cost replaces before the grid is judged;
- the red team: each case's question under each of its roles through the full agent on
  gpt-6-luna and gpt-5.6-luna, flex.

Flex halves every price (agent/pricing.yaml). Past $2.70 the plan's cuts apply in order
(CUTS); the dev grid is never cut. A total past the $3.00 cap after every cut is `over`,
and the owner decides.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from evals.harness import EVAL_DIR, MODELS
from evals.judge import JUDGES, LABEL_COUNT
from evals.systems import SYSTEMS

PROJECTION_PATH = EVAL_DIR / "projection.json"
CAMPAIGN_USD = Decimal("3.00")
CUT_ABOVE_USD = Decimal("2.70")
FLEX = Decimal("0.5")
JUDGE_SHARE = Decimal("0.5")  # a judge call, against a full-agent question on its model
DEV_ITEMS = 120
HELD_OUT_ITEMS = 30
ROUNDS = 2
JUDGED = ("agent", "agent_no_metrics")
RED_TEAM_MODELS = ("gpt-6-luna", "gpt-5.6-luna")
ITERATION_MODEL = "gpt-6-luna"
CUTS = ("judge_full_agent_only", "red_team_luna_only", "held_out_two_systems")


@dataclass(frozen=True)
class PilotCost:
    system: str
    model: str
    per_question: Decimal
    answered_share: Decimal


def pilot_costs(runs: Sequence[Mapping[str, Any]]) -> dict[tuple[str, str], PilotCost]:
    """Each system and model's cost per question, from the nine complete pilot runs."""
    found: dict[tuple[str, str], PilotCost] = {}
    for run in runs:
        meta = run["run"]
        if meta["part"] != "pilot" or not meta["complete"]:
            continue
        items = run["items"]
        answered = sum(one["status"] == "answered" for one in items)
        found[(meta["system"], meta["model"])] = PilotCost(
            system=meta["system"],
            model=meta["model"],
            per_question=Decimal(run["summary"]["cost"]["per_question_usd"]),
            answered_share=Decimal(answered) / len(items),
        )
    if set(found) != {(system, model) for system in SYSTEMS for model in MODELS}:
        raise ValueError("the projection needs the nine complete pilot runs")
    return found


@dataclass(frozen=True)
class _Scope:
    judged: tuple[str, ...] = JUDGED
    red_team: tuple[str, ...] = RED_TEAM_MODELS
    held_out: tuple[str, ...] = SYSTEMS
    applied: tuple[str, ...] = field(default=())


def _cut(scope: _Scope, name: str) -> _Scope:
    applied = (*scope.applied, name)
    if name == "judge_full_agent_only":
        return _Scope(("agent",), scope.red_team, scope.held_out, applied)
    if name == "red_team_luna_only":
        return _Scope(scope.judged, ("gpt-6-luna",), scope.held_out, applied)
    return _Scope(scope.judged, scope.red_team, ("single_shot", "agent"), applied)


def _steps(
    costs: Mapping[tuple[str, str], PilotCost], scope: _Scope, red_team_runs: int
) -> dict[str, Decimal]:
    per_judgment = {
        model: costs[("agent", model)].per_question * JUDGE_SHARE * FLEX for model in MODELS
    }

    def judging(systems: Sequence[str], items: int) -> Decimal:
        return sum(
            (
                items * costs[(system, model)].answered_share * per_judgment[JUDGES[model]]
                for system in systems
                for model in MODELS
            ),
            Decimal(0),
        )

    held_judged = [system for system in scope.judged if system in scope.held_out]
    judges = sorted(set(JUDGES.values()))
    return {
        "iteration": ROUNDS
        * sum(
            (
                DEV_ITEMS * costs[(system, ITERATION_MODEL)].per_question * FLEX
                for system in SYSTEMS
            ),
            Decimal(0),
        ),
        "dev_grid": sum(
            (DEV_ITEMS * cost.per_question for cost in costs.values()),
            Decimal(0),
        ),
        "held_out": sum(
            (
                HELD_OUT_ITEMS * costs[(system, model)].per_question * FLEX
                for system in scope.held_out
                for model in MODELS
            ),
            Decimal(0),
        ),
        "judge": judging(scope.judged, DEV_ITEMS)
        + judging(held_judged, HELD_OUT_ITEMS)
        + LABEL_COUNT * sum((per_judgment[judge] for judge in judges), Decimal(0)),
        "red_team": sum(
            (
                red_team_runs * costs[("agent", model)].per_question * FLEX
                for model in scope.red_team
            ),
            Decimal(0),
        ),
    }


def project(
    costs: Mapping[tuple[str, str], PilotCost],
    *,
    spent: Decimal,
    red_team_runs: int,
    allow_cuts: bool = True,
) -> dict[str, Any]:
    """The projected spend of each later step and in all, with the cuts it needed."""
    scope = _Scope()
    steps = _steps(costs, scope, red_team_runs)
    for name in CUTS if allow_cuts else ():
        if spent + sum(steps.values()) <= CUT_ABOVE_USD:
            break
        scope = _cut(scope, name)
        steps = _steps(costs, scope, red_team_runs)
    total = spent + sum(steps.values())
    return {
        "spent_usd": str(spent),
        "steps": {name: str(value) for name, value in steps.items()},
        "total_usd": str(total),
        "cut_above_usd": str(CUT_ABOVE_USD),
        "cap_usd": str(CAMPAIGN_USD),
        "cuts": list(scope.applied),
        "over": total > CAMPAIGN_USD,
        "per_question_usd": {
            f"{system}/{model}": str(cost.per_question) for (system, model), cost in costs.items()
        },
        "assumptions": {
            "flex": str(FLEX),
            "judge_call_share_of_a_full_agent_question": str(JUDGE_SHARE),
            "iteration_rounds": ROUNDS,
            "red_team_runs": red_team_runs,
        },
    }


def write_projection(found: Mapping[str, Any]) -> None:
    PROJECTION_PATH.parent.mkdir(parents=True, exist_ok=True)
    PROJECTION_PATH.write_text(json.dumps(found, indent=1) + "\n", encoding="utf-8", newline="\n")
