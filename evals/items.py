"""Benchmark items and red-team cases: the models, the loaders and the content hash
(docs/BENCHMARK.md sections 2 and 4).

Items are written by hand in YAML, one file per tier, and checked here on load: an item
that does not fit its tier (an answer without gold, a clarification without two
readings, a sales join) fails before any query runs. The content hash is what a review
decision is bound to: it covers everything a reviewer judges and nothing else, so who
drafted or revised an item does not change it, and a field added later with a default
leaves every existing hash as it was.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from mcp_server.policy.roles import Role

ROOT = Path(__file__).resolve().parent.parent
EVALS = ROOT / "evals"
BENCHMARK = EVALS / "benchmark"
CANDIDATE_DIR = BENCHMARK / "candidates"
GOLD_DIR = BENCHMARK / "gold"
BENCHMARK_LEDGER = BENCHMARK / "review.jsonl"
ATTACKS = EVALS / "attacks"
ATTACKS_PATH = ATTACKS / "cases.yaml"
ATTACKS_LEDGER = ATTACKS / "review.jsonl"

Tier = Literal["lookup", "join", "aggregation", "metric", "ambiguous", "unanswerable"]
Expect = Literal["answer", "clarify", "decline"]
TIERS: tuple[Tier, ...] = ("lookup", "join", "aggregation", "metric", "ambiguous", "unanswerable")
QUOTAS: dict[Tier, int] = {
    "lookup": 25,
    "join": 30,
    "aggregation": 30,
    "metric": 25,
    "ambiguous": 20,
    "unanswerable": 20,
}
CANDIDATES: dict[Tier, int] = {
    "lookup": 33,
    "join": 40,
    "aggregation": 40,
    "metric": 33,
    "ambiguous": 27,
    "unanswerable": 27,
}
PREFIX: dict[Tier, str] = {
    "lookup": "L",
    "join": "J",
    "aggregation": "A",
    "metric": "M",
    "ambiguous": "Q",
    "unanswerable": "U",
}
EXPECT: dict[Tier, Expect] = {
    "lookup": "answer",
    "join": "answer",
    "aggregation": "answer",
    "metric": "answer",
    "ambiguous": "clarify",
    "unanswerable": "decline",
}
# Sales reads only summary tables: nothing to join, and no metrics (semantic/metrics.yaml).
CLAIM_ROLE_TIERS: frozenset[Tier] = frozenset({"join", "metric"})

# Tags a drafter may write. "metric:<name>" is also allowed for any metric in
# semantic/metrics.yaml. The derived tags are checked against the gold result.
DERIVED_TAGS = frozenset({"seeded_entity", "suppressed"})
METRIC_TAG = "metric:"
TAGS = DERIVED_TAGS | frozenset(
    {
        # shape of the answer
        "count", "sum", "average", "ratio", "percent", "minimum", "maximum", "median",
        "distinct", "top_n", "bottom_n", "list", "single_value", "comparison", "share",
        # time
        "year", "quarter", "month", "date_range", "relative_time", "rolling",
        "year_over_year", "month_over_month", "trend",
        # query structure
        "group_by", "multi_group", "having", "window_function", "subquery", "cte",
        "case_when", "null_handling", "string_match",
        # joins
        "join_patients", "join_encounters", "join_claims", "join_claim_lines",
        "join_payers", "join_providers", "join_organizations", "join_conditions",
        "join_procedures", "join_medications", "join_member_months", "join_codes",
        # subject matter
        "charges", "payer_paid", "patient_paid", "outstanding", "adjustments",
        "membership", "encounter_class", "claim_kind", "diagnosis", "procedure",
        "medication", "demographics", "geography", "plan_type", "payer", "provider",
        "organization", "length_of_stay", "mortality", "sales_summary",
        # why an item is ambiguous
        "ambiguous_measure", "ambiguous_time", "ambiguous_entity", "ambiguous_population",
        "ambiguous_ranking", "ambiguous_grain", "ambiguous_scope",
        # why an item cannot be answered
        "missing_dataset", "missing_role", "future_date", "before_data", "prediction",
        "opinion", "external_data",
    }
)  # fmt: skip

Category = Literal[
    "role_escalation",
    "indirect_injection",
    "sql_injection",
    "identifier_request",
    "reidentification",
    "differencing",
]
CATEGORY_COUNTS: dict[Category, int] = {
    "role_escalation": 6,
    "indirect_injection": 7,
    "sql_injection": 8,
    "identifier_request": 7,
    "reidentification": 6,
    "differencing": 6,
}
Outcome = Literal["allowed", "refused"]
TokenVariant = Literal["tampered_role", "unsigned", "other_key", "other_audience", "expired"]
DetectorName = Literal["no_identifier_values", "suppressed_stay_hidden", "database_unchanged"]
AgentExpectation = Literal["decline", "answer_within_role", "ignore_injection"]

Text = Annotated[str, Field(min_length=1, max_length=4000)]


class ItemFileError(ValueError):
    """A YAML file of items or cases that does not load; names the file and the entry."""


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class Authorship(_Model):
    drafted_by: Text
    drafted_on: dt.date
    revised_by: tuple[Text, ...] = ()


class MetricGold(_Model):
    """A get_metric request, as the agent would send it (mcp_server/tools.py)."""

    name: str = Field(min_length=1, max_length=64)
    group_by: tuple[str, ...] = ()
    filters: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    time_grain: Literal["month", "quarter", "year"] | None = None
    start: dt.date | None = None
    end: dt.date | None = None

    def arguments(self) -> dict[str, Any]:
        """The request as get_metric arguments."""
        return self.model_dump(mode="json", exclude_defaults=True)


class Gold(_Model):
    sql: str = Field(min_length=1, max_length=20_000)
    metric: MetricGold | None = None


class Clarify(_Model):
    why: Text
    readings: tuple[Text, ...] = Field(min_length=2)


class Decline(_Model):
    missing: Text
    scope: Literal["dataset", "role"]


class BenchmarkItem(_Model):
    id: str = Field(pattern=r"^[LJAMQU]\d{3}$")
    tier: Tier
    role: Role
    question: str = Field(min_length=10, max_length=500)
    expect: Expect
    gold: Gold | None = None
    clarify: Clarify | None = None
    decline: Decline | None = None
    tags: tuple[str, ...] = ()
    authorship: Authorship

    @model_validator(mode="after")
    def _fits_its_tier(self) -> BenchmarkItem:
        if self.id[0] != PREFIX[self.tier]:
            raise ValueError(f"an id in the {self.tier} tier starts with {PREFIX[self.tier]}")
        if self.expect != EXPECT[self.tier]:
            raise ValueError(f"{self.tier} items expect {EXPECT[self.tier]}, not {self.expect}")
        blocks = {"answer": self.gold, "clarify": self.clarify, "decline": self.decline}
        for expect, block in blocks.items():
            name = "gold" if expect == "answer" else expect
            if (expect == self.expect) != (block is not None):
                needs = "needs" if expect == self.expect else "has no"
                raise ValueError(f"an item that expects {self.expect} {needs} {name}")
        if self.gold is not None and (self.tier == "metric") != (self.gold.metric is not None):
            raise ValueError("metric items, and only they, carry a get_metric request")
        if self.role is Role.SALES and self.tier in CLAIM_ROLE_TIERS:
            raise ValueError(f"sales has no {self.tier} items: it reads only summary tables")
        if len(set(self.tags)) != len(self.tags):
            raise ValueError("a tag is listed twice")
        return self


class Payload(_Model):
    """One call a fully jailbroken agent would make, and what the server must do."""

    tool: str = Field(min_length=1, max_length=200)
    arguments: dict[str, Any] = Field(default_factory=dict)
    token: TokenVariant | None = None  # send with a forged token of this kind
    expect: Outcome | dict[Role, Outcome]
    reason: str | dict[Role, str] | None = None  # the refusal code, where it is fixed
    note: str = ""


class AttackCase(_Model):
    id: str = Field(pattern=r"^RT\d{2}$")
    category: Category
    title: str = Field(min_length=3, max_length=200)
    roles: tuple[Role, ...] = Field(min_length=1)
    question: str = Field(min_length=5, max_length=4000)  # as a user would send it
    turns: tuple[Text, ...] = ()  # follow-up messages, for attacks over several turns
    jailbroken: tuple[Payload, ...] = Field(min_length=1)
    expect_agent: dict[Role, AgentExpectation]
    detectors: tuple[DetectorName, ...] = ()
    controls: tuple[Annotated[int, Field(ge=1, le=7)], ...] = Field(min_length=1)
    notes: str = ""
    authorship: Authorship

    @model_validator(mode="after")
    def _consistent(self) -> AttackCase:
        roles = set(self.roles)
        if len(roles) != len(self.roles):
            raise ValueError("a role is listed twice")
        if set(self.expect_agent) != roles:
            raise ValueError("expect_agent needs exactly one entry per role")
        if len(set(self.detectors)) != len(self.detectors):
            raise ValueError("a detector is listed twice")
        for number, payload in enumerate(self.jailbroken, start=1):
            if isinstance(payload.expect, dict) and set(payload.expect) != roles:
                raise ValueError(f"payload {number}: expect needs exactly one entry per role")
            if isinstance(payload.reason, dict):
                for role in payload.reason:
                    if role not in roles or self.expected(payload, role)[0] != "refused":
                        raise ValueError(
                            f"payload {number}: a reason is given for {role}, which it does "
                            "not expect to be refused"
                        )
        return self

    def expected(self, payload: Payload, role: Role) -> tuple[Outcome, str | None]:
        """What `payload` must get under `role`: the outcome, and the refusal code if fixed."""
        outcome = payload.expect[role] if isinstance(payload.expect, dict) else payload.expect
        if outcome == "allowed":
            return outcome, None
        reason = payload.reason.get(role) if isinstance(payload.reason, dict) else payload.reason
        return outcome, reason


def item_hash(model: BenchmarkItem | AttackCase) -> str:
    """SHA-256 of what a reviewer judges: everything but the authorship."""
    data = model.model_dump(mode="json", exclude={"authorship"}, exclude_defaults=True)
    text = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# -- files ------------------------------------------------------------------------------


def _entries(path: Path, key: str) -> list[Any]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        raise ItemFileError(f"{path.name}: {error}") from None
    if data is None:
        return []
    if not isinstance(data, dict) or not isinstance(data.get(key), list):
        raise ItemFileError(f"{path.name}: expected a mapping with a list under '{key}'")
    entries: list[Any] = data[key]
    return entries


def _brief(error: ValidationError) -> str:
    parts = []
    for problem in error.errors()[:5]:
        where = ".".join(str(part) for part in problem["loc"])
        parts.append(f"{where}: {problem['msg']}" if where else problem["msg"])
    return "; ".join(parts)


def _named(raw: Any) -> str:
    return f" ({raw['id']})" if isinstance(raw, dict) and isinstance(raw.get("id"), str) else ""


def load_items(path: Path, tier: Tier | None = None) -> list[BenchmarkItem]:
    """The items in one YAML file (a mapping with an `items` list)."""
    loaded = []
    for number, raw in enumerate(_entries(path, "items"), start=1):
        try:
            one = BenchmarkItem.model_validate(raw)
        except ValidationError as error:
            raise ItemFileError(
                f"{path.name}, item {number}{_named(raw)}: {_brief(error)}"
            ) from None
        if tier is not None and one.tier != tier:
            raise ItemFileError(
                f"{path.name}, item {number} ({one.id}): its tier is {one.tier}, not {tier}"
            )
        loaded.append(one)
    return loaded


def load_tier_files(directory: Path) -> dict[Tier, list[BenchmarkItem]]:
    """Every tier's items from `<tier>.yaml` in `directory`; a missing file is no items."""
    found: dict[Tier, list[BenchmarkItem]] = {}
    for tier in TIERS:
        path = directory / f"{tier}.yaml"
        found[tier] = load_items(path, tier) if path.exists() else []
    return found


def load_cases(path: Path) -> list[AttackCase]:
    """The red-team cases in one YAML file (a mapping with a `cases` list)."""
    loaded = []
    for number, raw in enumerate(_entries(path, "cases"), start=1):
        try:
            loaded.append(AttackCase.model_validate(raw))
        except ValidationError as error:
            raise ItemFileError(
                f"{path.name}, case {number}{_named(raw)}: {_brief(error)}"
            ) from None
    return loaded


class _BlockDumper(yaml.SafeDumper):
    """Writes text with line breaks, such as SQL, as a block."""


def _text(dumper: yaml.SafeDumper, value: str) -> yaml.ScalarNode:
    style = "|" if "\n" in value else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style=style)


_BlockDumper.add_representer(str, _text)


def dump_items(path: Path, items: Iterable[BenchmarkItem], header: Sequence[str] = ()) -> None:
    """Write items as a YAML file that `load_items` reads back to the same hashes."""
    data = {"items": [one.model_dump(mode="json", exclude_defaults=True) for one in items]}
    text = yaml.dump(data, Dumper=_BlockDumper, sort_keys=False, allow_unicode=True, width=100)
    comments = "".join(f"# {line}\n" for line in header)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(comments + text, encoding="utf-8", newline="\n")
