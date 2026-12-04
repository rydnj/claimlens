"""The spend report (scripts/llm_spend.py) and the ledger's per-call view it reads."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from pathlib import Path

import pytest

from agent.llm.ledger import Caps, LedgerMissingError, SpendLedger
from agent.llm.pricing import Usage
from scripts.llm_spend import main, report

pytestmark = pytest.mark.anyio
NOW = dt.datetime(2026, 12, 3, 12, tzinfo=dt.UTC)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def started(path: Path, *, spent_before: str = "0", run_id: str = "report") -> SpendLedger:
    ledger = SpendLedger(
        path,
        Caps(total_usd=Decimal("9.00"), daily_usd=Decimal("0.25")),
        run_id=run_id,
        now=lambda: NOW,
    )
    ledger.start(spent_before=Decimal(spent_before))
    return ledger


async def test_the_report_sums_settled_and_unsettled_calls(tmp_path: Path) -> None:
    ledger = started(tmp_path / "spend.jsonl", spent_before="0.50", run_id="samples")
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
    assert summary["caps"]["spent_before_ledger_usd"] == "0.50"
    assert summary["caps"]["total_left_usd"] == "8.4987"
    assert summary["caps"]["today_usd"] == "0.0013"
    assert summary["by_purpose"]["plan"]["input_tokens"] == 4_000
    assert summary["by_run"]["samples"]["calls"] == 2


def test_a_started_ledger_with_no_calls_reports_nothing_spent(tmp_path: Path) -> None:
    summary = report(started(tmp_path / "spend.jsonl"))
    assert summary["total"]["calls"] == 0
    assert summary["caps"]["total_left_usd"] == "9.00"


def test_a_missing_ledger_is_not_reported_as_nothing_spent(tmp_path: Path) -> None:
    ledger = SpendLedger(tmp_path / "none.jsonl", Caps(total_usd=Decimal(9)), run_id="report")
    with pytest.raises(LedgerMissingError):
        report(ledger)


def test_init_starts_a_ledger_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "spend.jsonl"
    monkeypatch.setenv("CL_LLM_LEDGER_PATH", str(path))
    assert main(["--init", "--spent-before", "0.25"]) == 0
    assert main(["--json"]) == 0
    assert '"spent_before_ledger_usd": "0.25"' in capsys.readouterr().out
    assert main(["--init", "--spent-before", "0"]) == 2
    assert "already" in capsys.readouterr().err


def test_the_report_refuses_a_missing_ledger_with_the_way_to_start_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CL_LLM_LEDGER_PATH", str(tmp_path / "absent.jsonl"))
    assert main([]) == 2
    assert "--init" in capsys.readouterr().err
