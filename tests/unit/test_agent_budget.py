"""The spend ledger and budget guard (docs/plans/phase-3.md, section 1).

The OpenAI wallet holds $10 and is not topped up, so no model call may cross a cap.
Before a call the client reserves its worst case; after it, the reservation settles at
the real cost. These tests pin the prices' arithmetic and every way the guard refuses.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
from decimal import Decimal
from pathlib import Path

import pytest

from agent.llm.ledger import BudgetExceededError, Caps, LedgerCorruptError, SpendLedger
from agent.llm.pricing import (
    PRICES_PATH,
    Price,
    UnknownModelError,
    Usage,
    cost,
    load_prices,
    worst_case,
)

pytestmark = pytest.mark.anyio

PRICE = Price(input=Decimal("1.00"), cached_input=Decimal("0.10"), output=Decimal("4.00"))
NOW = dt.datetime(2026, 12, 3, 12, 0, tzinfo=dt.UTC)
LEDGER_KEYS = {
    "event",
    "id",
    "at",
    "run",
    "model",
    "purpose",
    "usd",
    "input_tokens",
    "cached_tokens",
    "output_tokens",
    "reasoning_tokens",
}


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def ledger(
    path: Path,
    *,
    total: str = "1.00",
    daily: str | None = None,
    run: str | None = None,
    run_id: str = "run-a",
    now: dt.datetime = NOW,
) -> SpendLedger:
    caps = Caps(
        total_usd=Decimal(total),
        daily_usd=Decimal(daily) if daily else None,
        run_usd=Decimal(run) if run else None,
    )
    return SpendLedger(path, caps, run_id=run_id, now=lambda: now)


async def spend(book: SpendLedger, usd: str) -> None:
    reservation = await book.reserve(worst_case=Decimal(usd), model="m", purpose="plan")
    await book.settle(reservation, cost=Decimal(usd), usage=None)


# Prices


def test_cost_prices_cached_input_at_the_cached_rate_and_reasoning_as_output() -> None:
    usage = Usage(input_tokens=1_000, cached_tokens=400, output_tokens=200, reasoning_tokens=150)
    # 600 uncached at 1.00, 400 cached at 0.10 and 200 output at 4.00, per million tokens.
    # Reasoning tokens are part of the output count, so they are not added again.
    assert cost(PRICE, usage) == Decimal("0.00144")


def test_cache_writes_are_priced_at_their_own_rates() -> None:
    price = Price(
        input=Decimal("1.00"),
        cached_input=Decimal("0.10"),
        output=Decimal("4.00"),
        cache_write_30m=Decimal("1.25"),
        cache_write_12h=Decimal("2.50"),
    )
    usage = Usage(
        input_tokens=2_000,
        cached_tokens=1_000,
        output_tokens=0,
        reasoning_tokens=0,
        cache_write_30m_tokens=600,
        cache_write_12h_tokens=100,
    )
    # 300 plain at 1.00, 1,000 cached at 0.10, 600 written for 30 minutes at 1.25 and
    # 100 written for 12 hours at 2.50: 300 + 100 + 750 + 250 per million tokens.
    assert cost(price, usage) == Decimal("0.0014")


def test_the_worst_case_prices_every_input_token_at_the_dearest_rate() -> None:
    price = Price(
        input=Decimal("1.00"),
        cached_input=Decimal("0.10"),
        output=Decimal("4.00"),
        cache_write_30m=Decimal("1.25"),
        cache_write_12h=Decimal("2.50"),
    )
    bound = worst_case(price, input_bytes=1_000, max_output_tokens=10)
    heaviest = Usage(
        input_tokens=501,
        cached_tokens=0,
        output_tokens=10,
        reasoning_tokens=0,
        cache_write_12h_tokens=501,
    )
    assert bound >= cost(price, heaviest)


def test_a_model_without_a_price_is_refused() -> None:
    with pytest.raises(UnknownModelError):
        load_prices().price("no-such-model")


def test_an_unknown_tier_is_refused() -> None:
    table = load_prices()
    model = next(iter(table.models))
    with pytest.raises(UnknownModelError):
        table.price(model, tier="no-such-tier")


@pytest.mark.parametrize(("input_bytes", "max_output"), [(3, 1), (400, 50), (20_000, 800)])
def test_the_worst_case_is_never_below_the_real_cost(input_bytes: int, max_output: int) -> None:
    bound = worst_case(PRICE, input_bytes=input_bytes, max_output_tokens=max_output)
    # The most such a request can bill: a token for every two bytes, none of them
    # cached, and every output token the cap allows.
    heaviest = Usage(
        input_tokens=input_bytes // 2 + 1,
        cached_tokens=0,
        output_tokens=max_output,
        reasoning_tokens=0,
    )
    assert bound >= cost(PRICE, heaviest)


def test_every_price_names_its_source_and_the_date_it_was_checked() -> None:
    table = load_prices(PRICES_PATH)
    assert table.source.startswith("https://")
    assert table.checked <= dt.datetime.now(dt.UTC).date()
    assert table.models, "the table prices no model"
    for model, tiers in table.models.items():
        assert "standard" in tiers, model
        for tier, price in tiers.items():
            assert price.input > 0, (model, tier)
            assert price.output > 0, (model, tier)
            assert price.cached_input <= price.input, (model, tier)
        if "flex" in tiers:
            assert tiers["flex"].output <= tiers["standard"].output, model


# The guard


async def test_a_call_that_would_cross_the_total_cap_is_refused(tmp_path: Path) -> None:
    book = ledger(tmp_path / "spend.jsonl", total="0.10")
    await spend(book, "0.05")
    with pytest.raises(BudgetExceededError) as refused:
        await book.reserve(worst_case=Decimal("0.06"), model="m", purpose="plan")
    assert refused.value.cap == "total"


async def test_a_call_that_fits_exactly_under_the_cap_is_allowed(tmp_path: Path) -> None:
    book = ledger(tmp_path / "spend.jsonl", total="0.10")
    await spend(book, "0.04")
    await book.reserve(worst_case=Decimal("0.06"), model="m", purpose="plan")
    assert book.totals().total == Decimal("0.10")


async def test_the_daily_cap_counts_only_today(tmp_path: Path) -> None:
    path = tmp_path / "spend.jsonl"
    await spend(ledger(path, total="5", daily="0.10", now=NOW - dt.timedelta(days=1)), "0.09")
    today = ledger(path, total="5", daily="0.10")
    await spend(today, "0.09")
    with pytest.raises(BudgetExceededError) as refused:
        await today.reserve(worst_case=Decimal("0.02"), model="m", purpose="plan")
    assert refused.value.cap == "daily"


async def test_the_run_cap_counts_only_this_run(tmp_path: Path) -> None:
    path = tmp_path / "spend.jsonl"
    await spend(ledger(path, total="5", run="0.10", run_id="earlier"), "0.09")
    mine = ledger(path, total="5", run="0.10", run_id="mine")
    await spend(mine, "0.09")
    with pytest.raises(BudgetExceededError) as refused:
        await mine.reserve(worst_case=Decimal("0.02"), model="m", purpose="plan")
    assert refused.value.cap == "run"


async def test_a_reservation_settles_at_the_real_cost(tmp_path: Path) -> None:
    book = ledger(tmp_path / "spend.jsonl")
    reservation = await book.reserve(worst_case=Decimal("0.05"), model="m", purpose="plan")
    assert book.totals().total == Decimal("0.05")
    usage = Usage(input_tokens=10, cached_tokens=0, output_tokens=5, reasoning_tokens=0)
    await book.settle(reservation, cost=Decimal("0.01"), usage=usage)
    assert book.totals().total == Decimal("0.01")


async def test_an_unsettled_reservation_stays_counted(tmp_path: Path) -> None:
    path = tmp_path / "spend.jsonl"
    # Reserved, then the process died before the call settled.
    await ledger(path).reserve(worst_case=Decimal("0.30"), model="m", purpose="plan")
    assert ledger(path).totals().total == Decimal("0.30")


async def test_another_process_s_open_reservation_counts(tmp_path: Path) -> None:
    path = tmp_path / "spend.jsonl"
    first = ledger(path, total="0.10", run_id="first")
    second = ledger(path, total="0.10", run_id="second")
    await first.reserve(worst_case=Decimal("0.08"), model="m", purpose="plan")
    with pytest.raises(BudgetExceededError):
        await second.reserve(worst_case=Decimal("0.03"), model="m", purpose="plan")


async def test_concurrent_calls_in_one_process_cannot_overspend(tmp_path: Path) -> None:
    book = ledger(tmp_path / "spend.jsonl", total="0.10")
    results = await asyncio.gather(
        *(book.reserve(worst_case=Decimal("0.06"), model="m", purpose="plan") for _ in range(2)),
        return_exceptions=True,
    )
    assert sum(isinstance(result, BudgetExceededError) for result in results) == 1


async def test_an_unreadable_ledger_stops_spending(tmp_path: Path) -> None:
    path = tmp_path / "spend.jsonl"
    path.write_text('{"event": "reserve", "id": "x", "usd": "0.01"\n', encoding="utf-8")
    with pytest.raises(LedgerCorruptError):
        await ledger(path).reserve(worst_case=Decimal("0.01"), model="m", purpose="plan")


async def test_a_negative_or_unparsable_amount_stops_spending(tmp_path: Path) -> None:
    path = tmp_path / "spend.jsonl"
    line = {"event": "reserve", "id": "x", "at": NOW.isoformat(), "run": "r", "usd": "-5"}
    path.write_text(json.dumps(line) + "\n", encoding="utf-8")
    with pytest.raises(LedgerCorruptError):
        await ledger(path).reserve(worst_case=Decimal("0.01"), model="m", purpose="plan")


async def test_the_ledger_holds_amounts_and_counts_only(tmp_path: Path) -> None:
    path = tmp_path / "spend.jsonl"
    book = ledger(path)
    reservation = await book.reserve(worst_case=Decimal("0.02"), model="m", purpose="answer")
    usage = Usage(input_tokens=900, cached_tokens=512, output_tokens=40, reasoning_tokens=0)
    await book.settle(reservation, cost=Decimal("0.001"), usage=usage)
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert [line["event"] for line in lines] == ["reserve", "settle"]
    for line in lines:
        assert set(line) <= LEDGER_KEYS
