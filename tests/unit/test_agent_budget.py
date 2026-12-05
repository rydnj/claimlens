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

from agent.llm.ledger import (
    BudgetExceededError,
    Caps,
    LedgerCorruptError,
    LedgerMissingError,
    SpendLedger,
)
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
    "who",  # a digest of the subject, for its share of the day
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
    subject_daily: str | None = None,
    run_id: str = "run-a",
    now: dt.datetime = NOW,
    started: bool = True,
) -> SpendLedger:
    """A ledger at `path`, started with nothing spent before unless `started` is False
    or the file is already there."""
    caps = Caps(
        total_usd=Decimal(total),
        daily_usd=Decimal(daily) if daily else None,
        run_usd=Decimal(run) if run else None,
        subject_daily_usd=Decimal(subject_daily) if subject_daily else None,
    )
    book = SpendLedger(path, caps, run_id=run_id, now=lambda: now)
    if started and not path.exists():
        book.start(spent_before=Decimal(0))
    return book


async def spend(book: SpendLedger, usd: str, *, subject: str | None = None) -> None:
    reservation = await book.reserve(
        worst_case=Decimal(usd), model="m", purpose="plan", subject=subject
    )
    await book.settle(reservation, cost=Decimal(usd), usage=None)


def opening_line() -> str:
    return json.dumps({"event": "open", "id": "open", "at": NOW.isoformat(), "usd": "0"}) + "\n"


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
    # The most such a request can bill: OpenAI's tokenizers are byte-level, so a prompt
    # holds at most one token per byte (review 3: a token per two bytes is an average,
    # not a bound), none of them cached, and every output token the cap allows.
    heaviest = Usage(
        input_tokens=input_bytes,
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
    path.write_text(
        opening_line() + '{"event": "reserve", "id": "x", "usd": "0.01"\n', encoding="utf-8"
    )
    with pytest.raises(LedgerCorruptError):
        await ledger(path).reserve(worst_case=Decimal("0.01"), model="m", purpose="plan")


async def test_a_negative_or_unparsable_amount_stops_spending(tmp_path: Path) -> None:
    path = tmp_path / "spend.jsonl"
    line = {"event": "reserve", "id": "x", "at": NOW.isoformat(), "run": "r", "usd": "-5"}
    path.write_text(opening_line() + json.dumps(line) + "\n", encoding="utf-8")
    with pytest.raises(LedgerCorruptError):
        await ledger(path).reserve(worst_case=Decimal("0.01"), model="m", purpose="plan")


async def test_the_ledger_holds_amounts_and_counts_only(tmp_path: Path) -> None:
    path = tmp_path / "spend.jsonl"
    book = ledger(path)
    reservation = await book.reserve(
        worst_case=Decimal("0.02"), model="m", purpose="answer", subject="analyst-7"
    )
    usage = Usage(input_tokens=900, cached_tokens=512, output_tokens=40, reasoning_tokens=0)
    await book.settle(reservation, cost=Decimal("0.001"), usage=usage)
    text = path.read_text(encoding="utf-8")
    lines = [json.loads(line) for line in text.splitlines()]
    assert [line["event"] for line in lines] == ["open", "reserve", "settle"]
    for line in lines:
        assert set(line) <= LEDGER_KEYS
    assert "analyst-7" not in text  # a subject is kept as a digest only


# A missing or emptied ledger would count as nothing spent and lift every cap (review 3),
# so a ledger must exist and begin with its opening line.


async def test_a_missing_ledger_stops_spending(tmp_path: Path) -> None:
    book = ledger(tmp_path / "absent.jsonl", started=False)
    with pytest.raises(LedgerMissingError):
        await book.reserve(worst_case=Decimal("0.01"), model="m", purpose="plan")
    with pytest.raises(LedgerMissingError):
        book.remaining()
    assert not (tmp_path / "absent.jsonl").exists()


@pytest.mark.parametrize(
    "content",
    [
        "",
        "\n\n",
        json.dumps({"event": "reserve", "id": "x", "at": NOW.isoformat(), "run": "r", "usd": "0"})
        + "\n",
    ],
)
async def test_a_ledger_that_does_not_begin_with_its_opening_line_stops_spending(
    tmp_path: Path, content: str
) -> None:
    path = tmp_path / "spend.jsonl"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(LedgerCorruptError):
        await ledger(path).reserve(worst_case=Decimal("0.01"), model="m", purpose="plan")


def test_a_second_opening_line_stops_spending(tmp_path: Path) -> None:
    path = tmp_path / "spend.jsonl"
    path.write_text(opening_line() * 2, encoding="utf-8")
    with pytest.raises(LedgerCorruptError):
        ledger(path).totals()


async def test_what_was_spent_before_the_ledger_counts_toward_the_total_only(
    tmp_path: Path,
) -> None:
    path = tmp_path / "spend.jsonl"
    book = ledger(path, total="1.00", daily="0.50", started=False)
    book.start(spent_before=Decimal("0.95"))
    totals = book.totals()
    assert (totals.total, totals.today, totals.run) == (Decimal("0.95"), Decimal(0), Decimal(0))
    with pytest.raises(BudgetExceededError) as refused:
        await book.reserve(worst_case=Decimal("0.06"), model="m", purpose="plan")
    assert refused.value.cap == "total"


def test_a_ledger_is_never_started_over_an_existing_one(tmp_path: Path) -> None:
    path = tmp_path / "spend.jsonl"
    ledger(path)
    before = path.read_bytes()
    with pytest.raises(FileExistsError):
        ledger(path, started=False).start(spent_before=Decimal(0))
    assert path.read_bytes() == before


@pytest.mark.parametrize("amount", ["-0.01", "NaN", "Infinity"])
def test_an_opening_balance_must_be_a_real_amount(tmp_path: Path, amount: str) -> None:
    with pytest.raises(ValueError, match="amount"):
        ledger(tmp_path / "spend.jsonl", started=False).start(spent_before=Decimal(amount))


# A new deployment's ledger (Phase 7): the deployed agent's ledger is new on its own
# file system, so it begins from what the wallet spent elsewhere (CL_LLM_SPENT_BEFORE),
# and the total cap still holds across both.


async def test_a_missing_ledger_is_begun_from_what_was_spent_before(tmp_path: Path) -> None:
    path = tmp_path / "spend.jsonl"
    book = ledger(path, total="9.00", started=False)
    assert book.start_if_missing(spent_before=Decimal("8.10")) is True
    assert book.totals().total == Decimal("8.10")
    with pytest.raises(BudgetExceededError) as refused:
        await book.reserve(worst_case=Decimal("0.91"), model="m", purpose="plan")
    assert refused.value.cap == "total"


async def test_an_existing_ledger_is_never_begun_again(tmp_path: Path) -> None:
    # A restarted agent finds its ledger and keeps counting from it: what was spent
    # since it began is never lost to a second opening line.
    path = tmp_path / "spend.jsonl"
    book = ledger(path, total="9.00", started=False)
    book.start_if_missing(spent_before=Decimal("8.10"))
    await spend(book, "0.30")
    before = path.read_bytes()
    assert book.start_if_missing(spent_before=Decimal(0)) is False
    assert path.read_bytes() == before
    assert book.totals().total == Decimal("8.40")


@pytest.mark.parametrize("amount", ["-0.01", "NaN"])
def test_what_was_spent_before_must_be_a_real_amount(tmp_path: Path, amount: str) -> None:
    path = tmp_path / "spend.jsonl"
    with pytest.raises(ValueError, match="amount"):
        ledger(path, started=False).start_if_missing(spent_before=Decimal(amount))
    assert not path.exists()


# One user's share of the day (review 3): without it, one user could spend the whole
# daily cap and stop the service for everyone until midnight.


async def test_one_subject_cannot_spend_past_its_share_of_the_day(tmp_path: Path) -> None:
    book = ledger(tmp_path / "spend.jsonl", total="5", daily="0.50", subject_daily="0.10")
    await spend(book, "0.08", subject="alice")
    with pytest.raises(BudgetExceededError) as refused:
        await book.reserve(worst_case=Decimal("0.03"), model="m", purpose="plan", subject="alice")
    assert refused.value.cap == "subject_daily"
    await book.reserve(worst_case=Decimal("0.03"), model="m", purpose="plan", subject="bob")
    assert book.remaining(subject="alice") == Decimal("0.02")


async def test_a_subject_s_share_resets_each_day(tmp_path: Path) -> None:
    path = tmp_path / "spend.jsonl"
    yesterday = ledger(path, total="5", subject_daily="0.10", now=NOW - dt.timedelta(days=1))
    await spend(yesterday, "0.09", subject="alice")
    today = ledger(path, total="5", subject_daily="0.10")
    await today.reserve(worst_case=Decimal("0.09"), model="m", purpose="plan", subject="alice")


def test_the_tightest_cap_is_named(tmp_path: Path) -> None:
    book = ledger(tmp_path / "spend.jsonl", total="5", daily="0.50", subject_daily="0.10")
    assert book.tightest(subject="alice") == ("subject_daily", Decimal("0.10"))
    assert book.tightest() == ("daily", Decimal("0.50"))


# The campaign cap (docs/plans/phase-5.md section 3). Every run of the Phase 5
# evaluation has a run id that starts with one prefix, and together those runs may not
# spend past the campaign's limit, whatever the day or the run.


def campaign_ledger(
    path: Path, *, run_id: str, campaign: str = "0.10", total: str = "5"
) -> SpendLedger:
    caps = Caps(total_usd=Decimal(total), campaign_prefix="p5_", campaign_usd=Decimal(campaign))
    book = SpendLedger(path, caps, run_id=run_id, now=lambda: NOW)
    if not path.exists():
        book.start(spent_before=Decimal(0))
    return book


async def test_the_campaign_cap_sums_every_run_of_the_campaign(tmp_path: Path) -> None:
    path = tmp_path / "spend.jsonl"
    await spend(campaign_ledger(path, run_id="p5_pilot"), "0.06")
    later = campaign_ledger(path, run_id="p5_dev_agent")
    await spend(later, "0.03")
    with pytest.raises(BudgetExceededError) as refused:
        await later.reserve(worst_case=Decimal("0.02"), model="m", purpose="plan")
    assert refused.value.cap == "campaign"


async def test_the_campaign_cap_ignores_runs_outside_the_campaign(tmp_path: Path) -> None:
    path = tmp_path / "spend.jsonl"
    for other in ("phase3-samples", "api-123", "p5", "xp5_pilot"):
        await spend(ledger(path, total="5", run_id=other), "0.50")
    book = campaign_ledger(path, run_id="p5_pilot")
    await book.reserve(worst_case=Decimal("0.10"), model="m", purpose="plan")  # fits exactly
    assert book.totals().campaign == Decimal("0.10")


async def test_the_campaign_cap_counts_unsettled_reservations(tmp_path: Path) -> None:
    path = tmp_path / "spend.jsonl"
    first = campaign_ledger(path, run_id="p5_a")
    await first.reserve(worst_case=Decimal("0.08"), model="m", purpose="plan")
    with pytest.raises(BudgetExceededError) as refused:
        await campaign_ledger(path, run_id="p5_b").reserve(
            worst_case=Decimal("0.03"), model="m", purpose="plan"
        )
    assert refused.value.cap == "campaign"


def test_the_campaign_cap_is_named_when_it_is_the_tightest(tmp_path: Path) -> None:
    book = campaign_ledger(tmp_path / "spend.jsonl", run_id="p5_a", campaign="0.30")
    assert book.tightest() == ("campaign", Decimal("0.30"))


def test_a_run_outside_its_campaign_is_refused(tmp_path: Path) -> None:
    # A campaign ledger whose run id lacks the prefix would spend without being counted.
    with pytest.raises(ValueError, match="campaign"):
        campaign_ledger(tmp_path / "spend.jsonl", run_id="pilot")


def test_a_campaign_cap_needs_both_its_prefix_and_its_limit() -> None:
    with pytest.raises(ValueError, match="campaign"):
        Caps(total_usd=Decimal(5), campaign_prefix="p5_")
    with pytest.raises(ValueError, match="campaign"):
        Caps(total_usd=Decimal(5), campaign_usd=Decimal(1))
