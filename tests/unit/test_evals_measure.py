"""The guards a run passes before anything is asked (evals/measure.py; docs/plans/phase-6.md)."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import SecretStr

from agent.config import AgentSettings
from evals.harness import Part
from evals.measure import (
    MeasureOptions,
    RunRefusedError,
    campaign_ledger,
    check_experiment,
    langfuse_for,
)

LANGFUSE = AgentSettings(
    _env_file=None,
    cl_langfuse_host="http://localhost:3000",
    cl_langfuse_public_key=SecretStr("pk-lf-" + "a" * 48),
    cl_langfuse_secret_key=SecretStr("sk-lf-" + "b" * 48),
)


def test_the_experiments_run_on_the_dev_part_only() -> None:
    check_experiment(MeasureOptions(system="agent_routed", model="gpt-6.1-terra", part="dev"))
    check_experiment(MeasureOptions(system="agent", model="gpt-6-luna", part="holdout"))
    parts: tuple[Part, ...] = ("pilot", "iter", "holdout")
    for part in parts:
        options = MeasureOptions(system="agent_uncached", model="gpt-6-luna", part=part)
        with pytest.raises(RunRefusedError, match="dev"):
            check_experiment(options)


def test_held_out_runs_never_send_traces_to_langfuse() -> None:
    # A trace holds the question: a held-out question stays out of Langfuse, which
    # Claude's tools can read back, as it stays out of every file they can open.
    dev = MeasureOptions(system="agent", model="gpt-6-luna", part="dev")
    assert langfuse_for(dev, LANGFUSE) is not None
    held_out = MeasureOptions(system="agent", model="gpt-6-luna", part="holdout")
    assert langfuse_for(held_out, LANGFUSE) is None


def test_runs_send_traces_to_langfuse_only_when_it_is_set_up() -> None:
    dev = MeasureOptions(system="agent_routed", model="gpt-6.1-terra", part="dev")
    assert langfuse_for(dev, AgentSettings(_env_file=None, cl_langfuse_host=None)) is None


def test_each_campaign_has_its_own_cap(tmp_path: Path) -> None:
    def caps(run_id: str) -> tuple[str | None, Decimal | None]:
        book = campaign_ledger(
            tmp_path / "spend.jsonl",
            run_id,
            total_usd=Decimal("9.00"),
            max_usd=Decimal("0.50"),
            question_cap=Decimal("0.05"),
        )
        return book.caps.campaign_prefix, book.caps.campaign_usd

    assert caps("p5_dev_agent_gpt-6-luna") == ("p5_", Decimal("3.00"))
    assert caps("p6_dev_agent_routed_gpt-6.1-terra") == ("p6_", Decimal("1.00"))
    with pytest.raises(ValueError, match="campaign"):
        caps("p7_dev_agent_gpt-6-luna")
