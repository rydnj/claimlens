"""The model gateway's contract: one structured call, its result and its errors.

Every model call in the agent is one `structured` call: fixed instructions (the cached
prefix), a variable input, and a Pydantic schema the answer must fit. Three classes
implement it: OpenAiClient (the Responses API behind the budget guard), ReplayCache (a
recorded answer for a request seen before) and ScriptedLlm (tests).
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, Protocol

from pydantic import BaseModel

from agent.llm.pricing import Usage

type Effort = Literal["none", "minimal", "low", "medium", "high", "xhigh", "max"]
# From least to most thinking. A model that refuses an effort gets the next it accepts.
EFFORT_ORDER: tuple[Effort, ...] = ("none", "minimal", "low", "medium", "high", "xhigh", "max")


@dataclass(frozen=True)
class LlmRequest:
    """One model call. `instructions` is the fixed prefix that prompt caching reuses;
    `input` is what changes from call to call."""

    purpose: str
    model: str
    instructions: str
    input: str
    max_output_tokens: int
    effort: Effort | None = None


@dataclass(frozen=True)
class LlmResult[T: BaseModel]:
    """A call's parsed answer, what it used and cost, and whether it was replayed."""

    output: T
    model: str
    usage: Usage
    cost_usd: Decimal
    latency_s: float
    replayed: bool


class LlmClient(Protocol):
    """Anything that answers a structured call."""

    async def structured[T: BaseModel](self, request: LlmRequest, schema: type[T]) -> LlmResult[T]:
        """The model's answer to `request`, parsed into `schema`."""
        ...


class LlmError(Exception):
    """A model call failed. Messages never carry the provider's text, which can quote
    part of the API key."""


class ProviderQuotaError(LlmError):
    """The OpenAI balance is spent. Retrying cannot help."""


class ProviderUnavailableError(LlmError):
    """OpenAI kept rate limiting, failed or timed out."""


class IncompleteResponseError(LlmError):
    """The answer stopped early or did not fit the schema. It was still paid for."""
