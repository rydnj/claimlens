"""The spend report (scripts/llm_spend.py) and the ledger's per-call view it reads."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from pathlib import Path

import pytest

from agent.llm.ledger import Caps, SpendLedger
from agent.llm.pricing import Usage
from scripts.llm_spend import report

pytestmark = pytest.mark.anyio
NOW = dt.datetime(2026, 12, 3, 12, tzinfo=dt.UTC)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


async def test_the_report_sums_settled_and_unsettled_calls(tmp_path: Path) -> None:
    ledger = SpendLedger(
        tmp_path / "spend.jsonl",
        Caps(total_usd=Decimal("9.00"), daily_usd=Decimal("0.25")),
        run_id="samples",
        now=lambda: NOW,
    )
    usage = Usage(input_tokens=4_000, cached_tokens=3_000, output_tokens=60, reasoning_tokens=5)
    first = await ledger.reserve(worst_case=Decimal("0.002"), model="gpt-6-luna", purpose="plan")
    await ledger.settle(first, cost=Decimal("0.0003"), usage=usage)
    await ledger.reserve(worst_case=Decimal("0.001"), model="gpt-6-luna", purpose="answer")

    calls = ledger.calls()
    assert [(call.purpose, call.settled, call.usd) for call in calls] == [
        ("plan", True, Decimal("0.0003")),
        ("answer", False, Decimal("0.001")),
    ]
    assert calls[0].cached_tokens == 3_000

    summary = report(ledger, today=NOW.date())
    assert summary["total"]["usd"] == "0.0013"
    assert summary["total"]["unsettled"] == 1
    assert summary["caps"]["total_left_usd"] == "8.9987"
    assert summary["caps"]["today_usd"] == "0.0013"
    assert summary["by_purpose"]["plan"]["input_tokens"] == 4_000
    assert summary["by_run"]["samples"]["calls"] == 2


def test_an_empty_ledger_reports_nothing_spent(tmp_path: Path) -> None:
    ledger = SpendLedger(tmp_path / "none.jsonl", Caps(total_usd=Decimal(9)), run_id="report")
    summary = report(ledger)
    assert summary["total"]["calls"] == 0
    assert summary["caps"]["total_left_usd"] == "9"
