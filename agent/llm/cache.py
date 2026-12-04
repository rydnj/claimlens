"""A replay cache for model calls (docs/plans/phase-3.md, section 1).

A request is keyed by everything that can change its answer: the model, the
instructions, the input (with any envelope's random nonce read as a placeholder), the
output cap, the reasoning effort and the answer's schema.
A request seen before replays its recorded answer, at no cost; a new one goes to the
model and is recorded. In `replay` mode a new request fails instead (CacheMissError),
which is how a test run or CI proves it spends nothing.

An entry holds the request's purpose, the model, the parsed answer, its usage, what it
cost then and how long it took. It never holds the API key or any header. Answers can
quote query results, so the folder is its owner's alone, like `.dev/`.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from dataclasses import asdict
from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from agent.llm.client import LlmClient, LlmError, LlmRequest, LlmResult
from agent.llm.pricing import Usage
from mcp_server.policy.output_filter import BEGIN, NONCE_BYTES
from scripts.private_files import restrict_to_owner

type CacheMode = Literal["readwrite", "replay"]
ENTRY_FORMAT = 1
NONCE_PLACEHOLDER = "<nonce>"
_OPENING_NONCE = re.compile(rf"^{re.escape(BEGIN)} ([0-9a-f]{{{2 * NONCE_BYTES}}})$", re.MULTILINE)


class CacheMissError(LlmError):
    """Replay-only mode met a request with no recorded answer."""


def without_nonces(text: str) -> str:
    """`text` with each untrusted-data envelope's nonce replaced by a placeholder.

    Every envelope gets a fresh random nonce, so the same data enveloped twice never
    reads the same, and a key over the raw text would never repeat (review 3). Only a
    nonce that opens an envelope in `text` is replaced, so the data inside, which the
    nonce exists to fence, still keys the answer."""
    for nonce in set(_OPENING_NONCE.findall(text)):
        text = text.replace(nonce, NONCE_PLACEHOLDER)
    return text


def request_key(request: LlmRequest, schema: type[BaseModel]) -> str:
    """The digest of everything that can change the answer to `request`: not the user
    it is for, and not an envelope's nonce."""
    material = {
        "format": ENTRY_FORMAT,
        "model": request.model,
        "instructions": request.instructions,
        "input": without_nonces(request.input),
        "max_output_tokens": request.max_output_tokens,
        "effort": request.effort,
        "schema": schema.model_json_schema(),
    }
    text = json.dumps(material, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()


class ReplayCache:
    """Answers a request seen before from disk; sends anything new to `inner`."""

    def __init__(
        self, inner: LlmClient | None, directory: Path, *, mode: CacheMode = "readwrite"
    ) -> None:
        self.inner = inner
        self.directory = directory
        self.mode = mode

    async def structured[T: BaseModel](self, request: LlmRequest, schema: type[T]) -> LlmResult[T]:
        key = request_key(request, schema)
        path = self.directory / key[:2] / f"{key}.json"
        if path.exists():
            entry = json.loads(path.read_text(encoding="utf-8"))
            return LlmResult(
                output=schema.model_validate(entry["output"]),
                model=str(entry["model"]),
                usage=Usage(**entry["usage"]),
                cost_usd=Decimal(0),
                latency_s=float(entry["latency_s"]),
                replayed=True,
            )
        if self.mode == "replay" or self.inner is None:
            raise CacheMissError(f"no recorded answer for this {request.purpose} call")
        result = await self.inner.structured(request, schema)
        self._store(path, request, result)
        return result

    def _store(self, path: Path, request: LlmRequest, result: LlmResult[BaseModel]) -> None:
        if not self.directory.exists():
            self.directory.mkdir(parents=True)
            restrict_to_owner(self.directory)  # entries made inside inherit it
        path.parent.mkdir(exist_ok=True)
        entry = {
            "format": ENTRY_FORMAT,
            "purpose": request.purpose,
            "model": result.model,
            "output": result.output.model_dump(mode="json"),
            "usage": asdict(result.usage),
            "cost_usd": str(result.cost_usd),
            "latency_s": result.latency_s,
        }
        handle, name = tempfile.mkstemp(dir=path.parent, prefix=".entry.", suffix=".tmp")
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as file:
            json.dump(entry, file, ensure_ascii=False, indent=1)
        Path(name).replace(path)
