"""A scripted model for tests: no test spends money (docs/plans/phase-3.md, section 1)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal

from pydantic import BaseModel

from agent.llm.client import LlmRequest, LlmResult
from agent.llm.pricing import Usage

DEFAULT_USAGE = Usage(input_tokens=1_000, cached_tokens=0, output_tokens=50, reasoning_tokens=0)


class ScriptedLlm:
    """Answers each call with the next scripted item for its purpose, and records every
    request. A scripted exception is raised instead of answered. Running out of script,
    or scripting the wrong schema, fails the test."""

    def __init__(
        self,
        script: Mapping[str, Sequence[BaseModel | Exception]],
        *,
        usage: Usage = DEFAULT_USAGE,
        cost_usd: Decimal = Decimal(0),
    ) -> None:
        self._script = {purpose: list(items) for purpose, items in script.items()}
        self._usage = usage
        self._cost = cost_usd
        self.requests: list[LlmRequest] = []

    async def structured[T: BaseModel](self, request: LlmRequest, schema: type[T]) -> LlmResult[T]:
        self.requests.append(request)
        queue = self._script.get(request.purpose)
        if not queue:
            raise AssertionError(f"no scripted answer left for {request.purpose!r}")
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        if not isinstance(item, schema):
            raise TypeError(f"scripted {type(item).__name__} where {schema.__name__} was asked for")
        return LlmResult(
            output=item,
            model=request.model,
            usage=self._usage,
            cost_usd=self._cost,
            latency_s=0.0,
            replayed=False,
        )

    def remaining(self, purpose: str) -> int:
        """How many scripted answers for `purpose` are left."""
        return len(self._script.get(purpose, []))
