"""The model gateway: OpenAI's Responses API behind the budget guard, a replay cache and
a scripted fake (docs/plans/phase-3.md, sections 1 and 4).

No test here reaches OpenAI: the adapter runs against a mocked HTTP transport.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import httpx2
import pytest
from pydantic import BaseModel, ConfigDict, SecretStr

from agent.llm.cache import CacheMissError, ReplayCache
from agent.llm.client import (
    IncompleteResponseError,
    LlmError,
    LlmRequest,
    ProviderQuotaError,
    ProviderUnavailableError,
)
from agent.llm.fake import ScriptedLlm
from agent.llm.ledger import BudgetExceededError, Caps, SpendLedger
from agent.llm.openai_client import MAX_INPUT_BYTES, OpenAiClient
from agent.llm.pricing import Price, PriceTable, UnknownModelError, Usage, cost, load_prices
from mcp_server.policy.output_filter import envelope

pytestmark = pytest.mark.anyio

MODEL = "gpt-6-luna"
FAKE_KEY = "sk-test-NOT-A-REAL-KEY-7f3a9c"
USAGE_JSON: dict[str, Any] = {
    "input_tokens": 1_500,
    "input_tokens_details": {
        "cached_tokens": 1_024,
        "cache_write_tokens": 128,
        "cache_write_tokens_details": {"ttl_30m_tokens": 128, "ttl_12h_tokens": 0},
    },
    "output_tokens": 60,
    "output_tokens_details": {"reasoning_tokens": 20},
    "total_tokens": 1_560,
}


class Pick(BaseModel):
    model_config = ConfigDict(extra="forbid")

    choice: Literal["a", "b"]
    note: str


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def request(**changes: Any) -> LlmRequest:
    fields: dict[str, Any] = {
        "purpose": "classify",
        "model": MODEL,
        "instructions": "Fixed rules and schema.",
        "input": "Which payer had the most claims?",
        "max_output_tokens": 200,
        "effort": "none",
    }
    return LlmRequest(**(fields | changes))


def response_json(
    text: str = '{"choice": "a", "note": "ok"}',
    *,
    status: str = "completed",
    tier: str = "default",
    usage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "id": "resp_test",
        "object": "response",
        "created_at": 1_764_720_000,
        "model": MODEL,
        "status": status,
        "service_tier": tier,
        "incomplete_details": {"reason": "max_output_tokens"} if status == "incomplete" else None,
        "output": [
            {
                "type": "message",
                "id": "msg_test",
                "status": "completed",
                "role": "assistant",
                "content": [{"type": "output_text", "text": text, "annotations": []}],
            }
        ],
        "parallel_tool_calls": True,
        "tool_choice": "auto",
        "tools": [],
        "usage": usage or USAGE_JSON,
    }


def error_json(status: int, code: str, *, kind: str, message: str = "refused") -> httpx2.Response:
    body = {"error": {"message": message, "type": kind, "code": code, "param": None}}
    return httpx2.Response(status, json=body, headers={"retry-after": "0"})


class Recorder:
    """A mocked OpenAI endpoint: answers each request with the next scripted reply."""

    def __init__(self, *replies: httpx2.Response) -> None:
        self.replies = list(replies)
        self.bodies: list[dict[str, Any]] = []

    def __call__(self, http_request: httpx2.Request) -> httpx2.Response:
        self.bodies.append(json.loads(http_request.content))
        return self.replies.pop(0)


def ledger(tmp_path: Path, total: str = "1.00", subject_daily: str | None = None) -> SpendLedger:
    caps = Caps(
        total_usd=Decimal(total),
        subject_daily_usd=Decimal(subject_daily) if subject_daily else None,
    )
    book = SpendLedger(tmp_path / "spend.jsonl", caps, run_id="test")
    if not book.path.exists():
        book.start(spent_before=Decimal(0))
    return book


def ledger_lines(book: SpendLedger) -> list[dict[str, Any]]:
    return [json.loads(line) for line in book.path.read_text(encoding="utf-8").splitlines()]


class Failing:
    """A mocked endpoint whose first `failures` requests raise `error`; the rest answer."""

    def __init__(self, error: Exception, failures: int = 1) -> None:
        self.error = error
        self.failures = failures
        self.attempts = 0

    def __call__(self, http_request: httpx2.Request) -> httpx2.Response:
        self.attempts += 1
        if self.attempts <= self.failures:
            raise self.error
        return httpx2.Response(200, json=response_json())


def client(
    tmp_path: Path,
    recorder: Callable[[httpx2.Request], httpx2.Response],
    *,
    prices: PriceTable | None = None,
    book: SpendLedger | None = None,
) -> OpenAiClient:
    async def no_wait(_: float) -> None:
        return None

    return OpenAiClient(
        api_key=SecretStr(FAKE_KEY),
        prices=prices or load_prices(),
        ledger=book or ledger(tmp_path),
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(recorder)),
        sleep=no_wait,
    )


# The OpenAI adapter


async def test_the_request_is_not_stored_and_its_output_is_capped(tmp_path: Path) -> None:
    recorder = Recorder(httpx2.Response(200, json=response_json()))
    result = await client(tmp_path, recorder).structured(request(), Pick)
    assert result.output == Pick(choice="a", note="ok")
    (body,) = recorder.bodies
    assert body["store"] is False
    assert body["max_output_tokens"] == 200
    assert body["model"] == MODEL
    assert body["service_tier"] == "default"
    assert body["reasoning"] == {"effort": "none"}
    assert body["instructions"] == "Fixed rules and schema."
    assert body["input"] == "Which payer had the most claims?"
    assert body["text"]["format"]["type"] == "json_schema"
    assert body["text"]["format"]["strict"] is True


async def test_the_call_settles_at_its_real_cost(tmp_path: Path) -> None:
    book = ledger(tmp_path)
    recorder = Recorder(httpx2.Response(200, json=response_json()))
    result = await client(tmp_path, recorder, book=book).structured(request(), Pick)
    usage = Usage(
        input_tokens=1_500,
        cached_tokens=1_024,
        output_tokens=60,
        reasoning_tokens=20,
        cache_write_30m_tokens=128,
    )
    expected = cost(load_prices().price(MODEL), usage)
    assert result.usage == usage
    assert result.cost_usd == expected
    assert book.totals().total == expected
    assert not result.replayed


async def test_an_empty_wallet_stops_at_once(tmp_path: Path) -> None:
    book = ledger(tmp_path)
    recorder = Recorder(
        error_json(429, "credit_balance_exhausted", kind="insufficient_quota"),
        httpx2.Response(200, json=response_json()),
    )
    with pytest.raises(ProviderQuotaError):
        await client(tmp_path, recorder, book=book).structured(request(), Pick)
    assert len(recorder.bodies) == 1, "an empty wallet must not be retried"
    assert book.totals().total == 0


async def test_a_rate_limit_is_retried_once(tmp_path: Path) -> None:
    recorder = Recorder(
        error_json(429, "rate_limit_exceeded", kind="requests"),
        httpx2.Response(200, json=response_json()),
    )
    result = await client(tmp_path, recorder).structured(request(), Pick)
    assert result.output.choice == "a"
    assert len(recorder.bodies) == 2


async def test_a_second_rate_limit_gives_up(tmp_path: Path) -> None:
    book = ledger(tmp_path)
    recorder = Recorder(
        error_json(429, "rate_limit_exceeded", kind="requests"),
        error_json(429, "rate_limit_exceeded", kind="requests"),
    )
    with pytest.raises(ProviderUnavailableError):
        await client(tmp_path, recorder, book=book).structured(request(), Pick)
    assert len(recorder.bodies) == 2
    assert book.totals().total == 0


async def test_an_incomplete_response_is_a_failure_that_is_still_paid_for(tmp_path: Path) -> None:
    book = ledger(tmp_path)
    recorder = Recorder(
        httpx2.Response(200, json=response_json('{"choice": "a", "no', status="incomplete"))
    )
    with pytest.raises(IncompleteResponseError):
        await client(tmp_path, recorder, book=book).structured(request(), Pick)
    assert book.totals().total > 0


async def test_the_key_never_appears_in_an_error(tmp_path: Path) -> None:
    leak = f"Incorrect API key provided: {FAKE_KEY}"
    recorder = Recorder(
        error_json(401, "invalid_api_key", kind="invalid_request_error", message=leak)
    )
    with pytest.raises(LlmError) as raised:
        await client(tmp_path, recorder).structured(request(), Pick)
    assert FAKE_KEY not in str(raised.value)
    assert raised.value.__cause__ is None
    assert raised.value.__suppress_context__


async def test_an_effort_the_model_refuses_is_raised_to_the_lowest_it_accepts(
    tmp_path: Path,
) -> None:
    price = Price(input=Decimal("1"), cached_input=Decimal("0.1"), output=Decimal("4"))
    prices = PriceTable(
        checked=dt.date(2026, 12, 3),
        source="https://example.test/pricing",
        models={"strict-model": {"standard": price}},
        efforts={"strict-model": ("low", "medium", "high")},
    )
    recorder = Recorder(httpx2.Response(200, json=response_json()))
    await client(tmp_path, recorder, prices=prices).structured(
        request(model="strict-model", effort="none"), Pick
    )
    assert recorder.bodies[0]["reasoning"] == {"effort": "low"}


async def test_an_unpriced_model_is_refused_before_any_request(tmp_path: Path) -> None:
    recorder = Recorder()
    with pytest.raises(UnknownModelError):
        await client(tmp_path, recorder).structured(request(model="gpt-unpriced"), Pick)
    assert recorder.bodies == []


async def test_a_call_over_the_cap_is_refused_before_any_request(tmp_path: Path) -> None:
    recorder = Recorder()
    tiny = ledger(tmp_path, total="0.0000001")
    with pytest.raises(BudgetExceededError):
        await client(tmp_path, recorder, book=tiny).structured(request(), Pick)
    assert recorder.bodies == []


async def test_a_response_on_an_unpriced_tier_stops_with_its_worst_case_counted(
    tmp_path: Path,
) -> None:
    book = ledger(tmp_path)
    recorder = Recorder(httpx2.Response(200, json=response_json(tier="priority")))
    with pytest.raises(LlmError):
        await client(tmp_path, recorder, book=book).structured(request(), Pick)
    assert book.totals().total > 0
    # The reservation already covered it, so no call ever settles above what it held.
    reserved, settled = (line for line in ledger_lines(book) if line["event"] != "open")
    assert Decimal(settled["usd"]) <= Decimal(reserved["usd"])


# Transport failures (review 3): a request that never left costs nothing and may be
# retried; one that may have reached OpenAI may have been billed, so it settles at its
# worst case and is not sent again.


@pytest.mark.parametrize(
    "error",
    [httpx2.ConnectError("refused"), httpx2.ConnectTimeout("slow"), httpx2.PoolTimeout("busy")],
)
async def test_a_call_that_never_left_costs_nothing_and_is_retried(
    tmp_path: Path, error: Exception
) -> None:
    book = ledger(tmp_path)
    endpoint = Failing(error)
    result = await client(tmp_path, endpoint, book=book).structured(request(), Pick)
    assert endpoint.attempts == 2
    assert book.totals().total == result.cost_usd


@pytest.mark.parametrize(
    "error",
    [
        httpx2.ReadError("reset"),
        httpx2.ReadTimeout("slow"),
        httpx2.WriteTimeout("slow"),
        httpx2.RemoteProtocolError("cut off"),
    ],
)
async def test_a_call_that_may_have_reached_openai_counts_its_worst_case_once(
    tmp_path: Path, error: Exception
) -> None:
    book = ledger(tmp_path)
    endpoint = Failing(error, failures=2)
    with pytest.raises(ProviderUnavailableError):
        await client(tmp_path, endpoint, book=book).structured(request(), Pick)
    assert endpoint.attempts == 1
    reserved, settled = (line for line in ledger_lines(book) if line["event"] != "open")
    assert Decimal(settled["usd"]) == Decimal(reserved["usd"]) > 0


async def test_a_server_error_counts_its_worst_case_and_is_retried_once(tmp_path: Path) -> None:
    book = ledger(tmp_path)
    recorder = Recorder(
        error_json(500, "server_error", kind="server_error"),
        httpx2.Response(200, json=response_json()),
    )
    result = await client(tmp_path, recorder, book=book).structured(request(), Pick)
    assert len(recorder.bodies) == 2
    failed, answered = book.calls()
    assert failed.settled
    assert failed.usd > 0
    assert answered.usd == result.cost_usd


async def test_a_prompt_over_the_size_limit_is_refused_before_any_reservation(
    tmp_path: Path,
) -> None:
    book = ledger(tmp_path)
    recorder = Recorder()
    huge = request(input="x" * (MAX_INPUT_BYTES + 1))
    with pytest.raises(LlmError):
        await client(tmp_path, recorder, book=book).structured(huge, Pick)
    assert recorder.bodies == []
    assert book.calls() == []


async def test_a_reservation_counts_bytes_not_characters(tmp_path: Path) -> None:
    # A byte-level tokenizer can spend a token on each byte, and a character outside
    # ASCII takes two to four of them, so a bound counted in characters would fall short
    # of the real cost (review 3).
    wide = "\N{CJK UNIFIED IDEOGRAPH-8A3A}" * 1_000  # three bytes each in UTF-8
    reserved: list[Decimal] = []
    for index, text in enumerate((wide, "x" * 3_000, "x" * 1_000)):
        (tmp_path / str(index)).mkdir()
        book = ledger(tmp_path / str(index))
        recorder = Recorder(httpx2.Response(200, json=response_json()))
        await client(tmp_path, recorder, book=book).structured(request(input=text), Pick)
        lines = ledger_lines(book)
        reserved.append(next(Decimal(line["usd"]) for line in lines if line["event"] == "reserve"))
    assert reserved[0] == reserved[1]  # the same bytes
    assert reserved[0] > reserved[2]  # the same characters, three times the bytes


async def test_each_call_counts_toward_its_user_s_share_of_the_day(tmp_path: Path) -> None:
    book = ledger(tmp_path, subject_daily="0.00001")
    recorder = Recorder(httpx2.Response(200, json=response_json()))
    with pytest.raises(BudgetExceededError) as refused:
        await client(tmp_path, recorder, book=book).structured(request(subject="alice"), Pick)
    assert refused.value.cap == "subject_daily"
    assert recorder.bodies == []


# The replay cache


async def test_the_same_request_replays_without_calling_the_model(tmp_path: Path) -> None:
    inner = ScriptedLlm({"classify": [Pick(choice="b", note="first")]})
    cache = ReplayCache(inner, tmp_path / "cache", mode="readwrite")
    first = await cache.structured(request(), Pick)
    second = await cache.structured(request(), Pick)
    assert first.output == second.output == Pick(choice="b", note="first")
    assert len(inner.requests) == 1
    assert second.replayed
    assert second.cost_usd == 0


@pytest.mark.parametrize(
    "change",
    [
        {"model": "gpt-5.6-luna"},
        {"instructions": "Other rules."},
        {"input": "Another question?"},
        {"max_output_tokens": 300},
        {"effort": "low"},
    ],
)
async def test_any_change_to_the_request_misses(tmp_path: Path, change: dict[str, Any]) -> None:
    inner = ScriptedLlm({"classify": [Pick(choice="a", note="1"), Pick(choice="a", note="2")]})
    cache = ReplayCache(inner, tmp_path / "cache", mode="readwrite")
    await cache.structured(request(), Pick)
    result = await cache.structured(request(**change), Pick)
    assert not result.replayed
    assert len(inner.requests) == 2


async def test_a_change_of_output_schema_misses(tmp_path: Path) -> None:
    class Other(BaseModel):
        model_config = ConfigDict(extra="forbid")

        choice: str

    inner = ScriptedLlm({"classify": [Pick(choice="a", note="1"), Other(choice="x")]})
    cache = ReplayCache(inner, tmp_path / "cache", mode="readwrite")
    await cache.structured(request(), Pick)
    result = await cache.structured(request(), Other)
    assert not result.replayed


async def test_the_user_asking_does_not_change_the_cache_key(tmp_path: Path) -> None:
    inner = ScriptedLlm({"classify": [Pick(choice="a", note="1")]})
    cache = ReplayCache(inner, tmp_path / "cache", mode="readwrite")
    await cache.structured(request(subject="alice"), Pick)
    assert (await cache.structured(request(subject="bob"), Pick)).replayed


def enveloped(rows: list[list[Any]]) -> str:
    data, _ = envelope({"columns": ["payer", "claims"], "rows": rows})
    return f"<question>\nWhich payer had the most claims?\n</question>\n{data}"


async def test_an_enveloped_request_replays_whatever_its_nonce(tmp_path: Path) -> None:
    """Every answer call carries a fresh envelope nonce, so a key over the raw input
    would never repeat (review 3): the key reads the envelope's own nonce as a
    placeholder."""
    inner = ScriptedLlm({"answer": [Pick(choice="a", note="1"), Pick(choice="b", note="2")]})
    cache = ReplayCache(inner, tmp_path / "cache", mode="readwrite")
    first, second = enveloped([["Acme", 10]]), enveloped([["Acme", 10]])
    assert first != second
    await cache.structured(request(purpose="answer", input=first), Pick)
    replay = await cache.structured(request(purpose="answer", input=second), Pick)
    assert replay.replayed
    assert len(inner.requests) == 1


@pytest.mark.parametrize(
    "other",
    [[["Beta", 10]], [["Acme", 11]], [["0123456789abcdef", 10]]],
)
async def test_different_data_in_the_envelope_misses(
    tmp_path: Path, other: list[list[Any]]
) -> None:
    inner = ScriptedLlm({"answer": [Pick(choice="a", note="1"), Pick(choice="b", note="2")]})
    cache = ReplayCache(inner, tmp_path / "cache", mode="readwrite")
    await cache.structured(request(purpose="answer", input=enveloped([["Acme", 10]])), Pick)
    result = await cache.structured(request(purpose="answer", input=enveloped(other)), Pick)
    assert not result.replayed


async def test_replay_only_mode_fails_on_a_miss(tmp_path: Path) -> None:
    # A working client behind the cache, so the test fails if replay mode ever fell
    # through to it (review 3).
    book = ledger(tmp_path)
    recorder = Recorder(httpx2.Response(200, json=response_json()))
    cache = ReplayCache(client(tmp_path, recorder, book=book), tmp_path / "cache", mode="replay")
    with pytest.raises(CacheMissError):
        await cache.structured(request(), Pick)
    assert recorder.bodies == []
    assert book.calls() == []


async def test_no_cache_entry_holds_the_api_key(tmp_path: Path) -> None:
    recorder = Recorder(httpx2.Response(200, json=response_json()))
    cache = ReplayCache(client(tmp_path, recorder), tmp_path / "cache", mode="readwrite")
    await cache.structured(request(), Pick)
    entries = list((tmp_path / "cache").rglob("*.json"))
    assert entries
    for entry in entries:
        assert FAKE_KEY not in entry.read_text(encoding="utf-8")


# The scripted fake


async def test_the_fake_answers_in_order_and_records_every_request() -> None:
    fake = ScriptedLlm({"classify": [Pick(choice="a", note="1"), Pick(choice="b", note="2")]})
    first = await fake.structured(request(), Pick)
    second = await fake.structured(request(input="again"), Pick)
    assert (first.output.choice, second.output.choice) == ("a", "b")
    assert [r.input for r in fake.requests] == ["Which payer had the most claims?", "again"]
    with pytest.raises(AssertionError):
        await fake.structured(request(), Pick)


# Patient rate-limit retries (Phase 5): a rate-limited call costs nothing, so a client
# built with more rate-limit attempts (the evaluation harness at the flex tier, whose
# capacity runs short) retries more, waiting longer each time. Every other failure is
# still retried once.


def patient(
    tmp_path: Path, recorder: Recorder, waits: list[float], *, book: SpendLedger | None = None
) -> OpenAiClient:
    async def wait(seconds: float) -> None:
        waits.append(seconds)

    return OpenAiClient(
        api_key=SecretStr(FAKE_KEY),
        prices=load_prices(),
        ledger=book or ledger(tmp_path),
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(recorder)),
        sleep=wait,
        rate_limit_attempts=4,
    )


async def test_patient_rate_limit_retries_wait_longer_each_time_and_cost_nothing(
    tmp_path: Path,
) -> None:
    book = ledger(tmp_path)
    waits: list[float] = []
    recorder = Recorder(
        *(error_json(429, "rate_limit_exceeded", kind="requests") for _ in range(3)),
        httpx2.Response(200, json=response_json()),
    )
    result = await patient(tmp_path, recorder, waits, book=book).structured(request(), Pick)
    assert result.output.choice == "a"
    assert len(recorder.bodies) == 4
    assert waits == sorted(waits)
    assert waits[0] < waits[-1]
    *limited, answered = book.calls()
    assert [call.usd for call in limited] == [0, 0, 0]
    assert answered.usd == result.cost_usd


async def test_patient_retries_still_give_up(tmp_path: Path) -> None:
    recorder = Recorder(
        *(error_json(429, "rate_limit_exceeded", kind="requests") for _ in range(4))
    )
    with pytest.raises(ProviderUnavailableError):
        await patient(tmp_path, recorder, []).structured(request(), Pick)
    assert len(recorder.bodies) == 4


async def test_patient_retries_still_retry_a_server_error_only_once(tmp_path: Path) -> None:
    recorder = Recorder(
        error_json(500, "server_error", kind="server_error"),
        error_json(500, "server_error", kind="server_error"),
        httpx2.Response(200, json=response_json()),
    )
    with pytest.raises(ProviderUnavailableError):
        await patient(tmp_path, recorder, []).structured(request(), Pick)
    assert len(recorder.bodies) == 2
