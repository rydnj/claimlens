"""Model prices and what a call costs (docs/plans/phase-3.md, section 1).

Prices are pinned in agent/pricing.yaml, in US dollars per million tokens, with the page
they came from and the date they were checked. A model or tier the table does not price
is refused, so no call can run at an unknown cost.

OpenAI bills plain input tokens; cached input (a prompt prefix it has seen recently) at a
lower rate; cache writes, on models from GPT-5.6 on, at a higher rate than plain input;
and output tokens. A reasoning model's reasoning tokens are part of its output count, so
they are billed once, as output.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import yaml

PRICES_PATH = Path(__file__).resolve().parent.parent / "pricing.yaml"
STANDARD = "standard"
PER_MILLION = Decimal(1_000_000)
# An upper bound on the tokens in a prompt of known size. OpenAI's tokenizers are
# byte-level BPE, so no token is shorter than one byte: a prompt holds at most one token
# per byte, whatever its text. (They average about four bytes of English, JSON or SQL
# per token, so the bound overstates a typical prompt fourfold; a token per two bytes,
# used before review 3, was an average and not a bound.) The fixed part covers the
# message framing around the instructions, the input and the schema.
FRAMING_TOKENS = 64
EFFORTS_KEY = "reasoning_efforts"
_REQUIRED = ("input", "cached_input", "output")
_OPTIONAL = ("cache_write_30m", "cache_write_12h")


class UnknownModelError(LookupError):
    """The price table has no price for this model on this tier."""


class PriceTableError(ValueError):
    """The price table is malformed."""


@dataclass(frozen=True)
class Price:
    """US dollars per million tokens. A cache-write price that is not given is the
    plain input price (models before GPT-5.6 bill no extra for writes)."""

    input: Decimal
    cached_input: Decimal
    output: Decimal
    cache_write_30m: Decimal | None = None
    cache_write_12h: Decimal | None = None

    @property
    def write_30m(self) -> Decimal:
        return self.input if self.cache_write_30m is None else self.cache_write_30m

    @property
    def write_12h(self) -> Decimal:
        return self.input if self.cache_write_12h is None else self.cache_write_12h

    @property
    def dearest_input(self) -> Decimal:
        """The most one input token can cost on this tier."""
        return max(self.input, self.write_30m, self.write_12h)


@dataclass(frozen=True)
class Usage:
    """The tokens one call used, as its response reports them. Cached and cache-write
    tokens are part of `input_tokens`; reasoning tokens are part of `output_tokens`."""

    input_tokens: int
    cached_tokens: int
    output_tokens: int
    reasoning_tokens: int
    cache_write_30m_tokens: int = 0
    cache_write_12h_tokens: int = 0


@dataclass(frozen=True)
class PriceTable:
    """Prices by model and service tier, the reasoning efforts each model accepts, and
    where and when the prices were checked."""

    checked: dt.date
    source: str
    models: Mapping[str, Mapping[str, Price]]
    efforts: Mapping[str, tuple[str, ...]]

    def price(self, model: str, tier: str = STANDARD) -> Price:
        """The price of `model` on `tier`; raises UnknownModelError if there is none."""
        tiers = self.models.get(model)
        if tiers is None or tier not in tiers:
            raise UnknownModelError(f"no price for {model!r} on the {tier!r} tier")
        return tiers[tier]


def cost(price: Price, usage: Usage) -> Decimal:
    """What a call with this usage costs, in US dollars."""
    written = usage.cache_write_30m_tokens + usage.cache_write_12h_tokens
    plain = max(usage.input_tokens - usage.cached_tokens - written, 0)
    total = (
        plain * price.input
        + usage.cached_tokens * price.cached_input
        + usage.cache_write_30m_tokens * price.write_30m
        + usage.cache_write_12h_tokens * price.write_12h
        + usage.output_tokens * price.output
    )
    return total / PER_MILLION


def worst_case(price: Price, *, input_bytes: int, max_output_tokens: int) -> Decimal:
    """The most a call can cost: its prompt counted at a token per byte, each at the
    dearest input rate, and every output token its cap allows."""
    tokens = input_bytes + FRAMING_TOKENS
    return (tokens * price.dearest_input + max_output_tokens * price.output) / PER_MILLION


def load_prices(path: Path = PRICES_PATH) -> PriceTable:
    """Read and check the price table. Raises PriceTableError for anything malformed, so
    a typo cannot price a model at zero."""
    document: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(document, Mapping):
        raise PriceTableError(f"{path.name}: expected a mapping")
    checked, source, models = (
        document.get("checked"),
        document.get("source"),
        document.get("models"),
    )
    if not isinstance(checked, dt.date) or not isinstance(source, str) or not source:
        raise PriceTableError(f"{path.name}: needs `checked` (a date) and `source` (a URL)")
    if not isinstance(models, Mapping) or not models:
        raise PriceTableError(f"{path.name}: `models` must map model names to tiers")
    prices: dict[str, dict[str, Price]] = {}
    efforts: dict[str, tuple[str, ...]] = {}
    for model, entry in models.items():
        if not isinstance(model, str) or not isinstance(entry, Mapping) or STANDARD not in entry:
            raise PriceTableError(f"{path.name}: {model!r} needs a {STANDARD!r} tier")
        allowed = entry.get(EFFORTS_KEY, [])
        if not isinstance(allowed, list) or not all(isinstance(e, str) for e in allowed):
            raise PriceTableError(f"{path.name}: {model}'s {EFFORTS_KEY} must be a list")
        efforts[model] = tuple(allowed)
        prices[model] = {
            str(tier): _price(model, str(tier), fields)
            for tier, fields in entry.items()
            if tier != EFFORTS_KEY
        }
    return PriceTable(checked=checked, source=source, models=prices, efforts=efforts)


def _price(model: str, tier: str, fields: object) -> Price:
    if not isinstance(fields, Mapping):
        raise PriceTableError(f"{model} {tier}: expected a mapping of prices")
    names = set(fields)
    if not set(_REQUIRED) <= names <= set(_REQUIRED) | set(_OPTIONAL):
        raise PriceTableError(
            f"{model} {tier}: needs {', '.join(_REQUIRED)}, optionally cache writes"
        )
    return Price(**{name: _amount(model, tier, name, fields[name]) for name in names})


def _amount(model: str, tier: str, name: str, raw: object) -> Decimal:
    try:
        value = Decimal(str(raw))
    except InvalidOperation as error:
        raise PriceTableError(f"{model} {tier}: {name} is not a number") from error
    if not value.is_finite() or value < 0:
        raise PriceTableError(f"{model} {tier}: {name} must be a non-negative number")
    return value
