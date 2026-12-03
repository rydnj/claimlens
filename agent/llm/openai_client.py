"""OpenAI's Responses API behind the budget guard (docs/plans/phase-3.md, sections 1 and 4).

Each call:

1. prices the model on its tier from the pinned table, refusing an unpriced one;
2. reserves the call's worst case in the ledger, refusing it past a cap;
3. sends it with `store: false`, a bounded output, an explicit reasoning effort and the
   standard ("default") or Flex service tier;
4. settles the reservation at the real cost from the response's usage, read before the
   answer is parsed, so an answer that cannot be parsed is still paid for.

Retries: one, after a rate limit or a server or connection error. Never after a spent
balance, which retrying cannot fix, and never after a timeout, which may have run and
been billed; a timeout settles at the worst case.

The SDK's own retries are off, so every attempt passes through the ledger. Errors carry
fixed messages, never the provider's text, which can quote part of the key.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable, Mapping
from decimal import Decimal
from typing import Any, Literal

import httpx2
import openai
from openai import AsyncOpenAI
from openai.types.shared_params import Reasoning
from pydantic import BaseModel, SecretStr

from agent.llm.client import (
    EFFORT_ORDER,
    Effort,
    IncompleteResponseError,
    LlmError,
    LlmRequest,
    LlmResult,
    ProviderQuotaError,
    ProviderUnavailableError,
)
from agent.llm.ledger import Reservation, SpendLedger
from agent.llm.pricing import STANDARD, Price, PriceTable, Usage, cost, worst_case

MAX_ATTEMPTS = 2
DEFAULT_RETRY_WAIT_S = 2.0
MAX_RETRY_WAIT_S = 20.0
QUOTA_CODES = frozenset({"insufficient_quota", "credit_balance_exhausted"})
# The service tier to ask for, by priced tier, and the priced tier a response's reported
# service tier is billed at. Anything else (priority, fast) is never asked for.
REQUEST_TIER: dict[str, Literal["default", "flex"]] = {"standard": "default", "flex": "flex"}
BILLED_TIER = {"default": STANDARD, "flex": "flex"}
# A tier the table does not price is billed at up to twice the standard rate.
UNPRICED_TIER_FACTOR = 2


class OpenAiClient:
    """Structured calls to OpenAI, each reserved and settled in the spend ledger."""

    def __init__(
        self,
        *,
        api_key: SecretStr,
        prices: PriceTable,
        ledger: SpendLedger,
        tier: str = STANDARD,
        timeout_s: float = 60.0,
        http_client: httpx2.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if tier not in REQUEST_TIER:
            raise ValueError(f"unknown service tier {tier!r}; use one of {sorted(REQUEST_TIER)}")
        self._client = AsyncOpenAI(
            api_key=api_key.get_secret_value(),
            max_retries=0,
            timeout=timeout_s,
            http_client=http_client,
        )
        self._prices = prices
        self._ledger = ledger
        self._tier = tier
        self._sleep = sleep
        self._clock = clock

    async def structured[T: BaseModel](self, request: LlmRequest, schema: type[T]) -> LlmResult[T]:
        price = self._prices.price(request.model, self._tier)
        effort = self._effort(request.model, request.effort)
        bound = worst_case(
            price,
            input_bytes=_input_bytes(request, schema),
            max_output_tokens=request.max_output_tokens,
        )
        reasoning: Reasoning | openai.Omit = {"effort": effort} if effort else openai.omit
        for attempt in range(1, MAX_ATTEMPTS + 1):
            reservation = await self._ledger.reserve(
                worst_case=bound, model=request.model, purpose=request.purpose
            )
            started = self._clock()
            try:
                raw = await self._client.responses.with_raw_response.parse(
                    model=request.model,
                    instructions=request.instructions,
                    input=request.input,
                    text_format=schema,
                    max_output_tokens=request.max_output_tokens,
                    store=False,
                    service_tier=REQUEST_TIER[self._tier],
                    reasoning=reasoning,
                )
            except openai.RateLimitError as error:
                await self._ledger.settle(reservation, cost=Decimal(0), usage=None)
                if _is_quota(error):
                    raise ProviderQuotaError("the OpenAI balance is spent") from None
                if attempt == MAX_ATTEMPTS:
                    raise ProviderUnavailableError("OpenAI kept rate limiting the call") from None
                await self._sleep(_retry_after(error))
                continue
            except (openai.InternalServerError, openai.APIConnectionError) as error:
                # A timed-out request may have run and been billed.
                timed_out = isinstance(error, openai.APITimeoutError)
                await self._ledger.settle(
                    reservation, cost=bound if timed_out else Decimal(0), usage=None
                )
                if timed_out or attempt == MAX_ATTEMPTS:
                    raise ProviderUnavailableError("OpenAI did not answer the call") from None
                await self._sleep(DEFAULT_RETRY_WAIT_S)
                continue
            except openai.APIStatusError as error:
                await self._ledger.settle(reservation, cost=Decimal(0), usage=None)
                raise LlmError(f"OpenAI refused the call (HTTP {error.status_code})") from None
            latency = self._clock() - started
            body = raw.http_response.json()
            usage = _usage(body.get("usage"))
            await self._settle(reservation, request.model, body, usage, bound)
            if body.get("status") != "completed" or usage is None:
                raise IncompleteResponseError("the model's answer stopped before it was complete")
            try:
                parsed = raw.parse().output_parsed
            except Exception:  # any parse failure is the same failure here
                parsed = None
            if not isinstance(parsed, schema):
                raise IncompleteResponseError("the model's answer did not fit its schema")
            return LlmResult(
                output=parsed,
                model=request.model,
                usage=usage,
                cost_usd=cost(self._billed_price(request.model, body), usage),
                latency_s=latency,
                replayed=False,
            )
        raise AssertionError("unreachable: every attempt returns, raises or retries")

    def _effort(self, model: str, wanted: Effort | None) -> Effort | None:
        """The effort to send: the wanted one if the model accepts it, else the next one
        up that it does. A model that lists no efforts gets none sent."""
        accepted = self._prices.efforts.get(model, ())
        if wanted is None or not accepted:
            return None
        for effort in EFFORT_ORDER[EFFORT_ORDER.index(wanted) :]:
            if effort in accepted:
                return effort
        return next(effort for effort in reversed(EFFORT_ORDER) if effort in accepted)

    def _billed_price(self, model: str, body: Mapping[str, Any]) -> Price:
        tier = BILLED_TIER.get(str(body.get("service_tier")))
        if tier is None:
            raise LlmError("OpenAI served the call on a tier with no price in the table")
        return self._prices.price(model, tier)

    async def _settle(
        self,
        reservation: Reservation,
        model: str,
        body: Mapping[str, Any],
        usage: Usage | None,
        bound: Decimal,
    ) -> None:
        """Settle at the real cost, or conservatively when the response does not say."""
        try:
            price = self._billed_price(model, body)
        except LlmError:
            await self._ledger.settle(reservation, cost=bound * UNPRICED_TIER_FACTOR, usage=usage)
            raise
        spent = bound if usage is None else cost(price, usage)
        await self._ledger.settle(reservation, cost=spent, usage=usage)


def _input_bytes(request: LlmRequest, schema: type[BaseModel]) -> int:
    schema_text = json.dumps(schema.model_json_schema(), separators=(",", ":"))
    return sum(len(text.encode()) for text in (request.instructions, request.input, schema_text))


def _usage(found: object) -> Usage | None:
    """The response's token usage, or None if it does not report one."""
    if not isinstance(found, Mapping):
        return None
    details = found.get("input_tokens_details") or {}
    writes = details.get("cache_write_tokens_details") or {}
    output = found.get("output_tokens_details") or {}
    try:
        return Usage(
            input_tokens=int(found["input_tokens"]),
            cached_tokens=int(details.get("cached_tokens") or 0),
            output_tokens=int(found["output_tokens"]),
            reasoning_tokens=int(output.get("reasoning_tokens") or 0),
            cache_write_30m_tokens=int(writes.get("ttl_30m_tokens") or 0),
            cache_write_12h_tokens=int(writes.get("ttl_12h_tokens") or 0),
        )
    except (KeyError, TypeError, ValueError):
        return None


def _is_quota(error: openai.APIStatusError) -> bool:
    return error.code in QUOTA_CODES or error.type in QUOTA_CODES


def _retry_after(error: openai.APIStatusError) -> float:
    try:
        wait = float(error.response.headers.get("retry-after", DEFAULT_RETRY_WAIT_S))
    except ValueError:
        wait = DEFAULT_RETRY_WAIT_S
    return min(max(wait, 0.0), MAX_RETRY_WAIT_S)
