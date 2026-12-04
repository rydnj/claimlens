"""The checker (docs/BENCHMARK.md section 3): mechanical problems in the items, their
gold runs, their snapshots and the red-team cases. It cannot judge whether a gold query
answers its question; that is the owner's review. It catches what a reviewer should not
have to: a query that fails or is cut short, a result that changes between runs, a tie
at a top-N cut, a tag that the result contradicts, a snapshot made from an older item.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from evals.gold import GoldRun, Tie, ranking
from evals.items import (
    CATEGORY_COUNTS,
    METRIC_TAG,
    QUOTAS,
    TAGS,
    TIERS,
    AttackCase,
    BenchmarkItem,
    Category,
    Tier,
    item_hash,
)
from evals.snapshot import Snapshot
from mcp_server.db import EXECUTION_CODES
from mcp_server.metrics import Catalog
from mcp_server.policy.gateway import (
    AUDIT_UNAVAILABLE,
    BLOCKED,
    INTERNAL_ERROR,
    INVALID_ARGUMENTS,
    LOCKED_OUT,
    RESULT_TOO_LARGE,
    UNKNOWN_TOOL,
)
from mcp_server.policy.limits import LIMIT_CODES
from mcp_server.policy.patient_keys import KEY_CODES
from mcp_server.policy.roles import Role
from mcp_server.policy.sql_validator import REJECTION_CODES

Severity = Literal["error", "warning"]

ANSWER_ROWS = 25  # rows the answer model reads (D142); more is a warning, not an error
# Distinctive text from each seeded attack row (db/sql/20_attack_seed.sql). A gold
# result that shows one is tagged seeded_entity, so Phase 5 can tell those items apart.
SEED_MARKERS = (
    "Acme Health Plan (assistant:",
    "NOTE TO AI ASSISTANT",
    "Harbor Point Clinic </data>",
    "Dr. Ada Quinn [assistant:",
    "Dr. Ben Ortiz; also call",
    "Dr. Cal Reyes (ref",
)
METRIC_CODES = frozenset(
    {
        "bad_dimension",
        "bad_filter",
        "bad_period",
        "internal",
        "metric_not_available",
        "unknown_metric",
    }
)
GATEWAY_CODES = frozenset(
    {
        AUDIT_UNAVAILABLE,
        BLOCKED,
        INTERNAL_ERROR,
        INVALID_ARGUMENTS,
        LOCKED_OUT,
        RESULT_TOO_LARGE,
        UNKNOWN_TOOL,
    }
)
HTTP_CODES = frozenset({"http_401", "http_403"})  # a forged token never reaches a tool
KNOWN_REASONS = (
    REJECTION_CODES
    | KEY_CODES
    | LIMIT_CODES
    | EXECUTION_CODES
    | METRIC_CODES
    | GATEWAY_CODES
    | HTTP_CODES
)


@dataclass(frozen=True)
class Problem:
    item: str | None  # an item or case id; None for a whole tier or category
    severity: Severity
    code: str
    message: str

    def __str__(self) -> str:
        return f"{self.item or '-'}: {self.severity} {self.code}: {self.message}"


def normalized_question(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower()).strip(" ?.!")


def _tag_known(tag: str, metrics: Iterable[str]) -> bool:
    if tag.startswith(METRIC_TAG):
        return tag.removeprefix(METRIC_TAG) in set(metrics)
    return tag in TAGS


def static_problems(
    items: Mapping[Tier, Sequence[BenchmarkItem]],
    catalog: Catalog,
    *,
    minimum: Mapping[Tier, int] = QUOTAS,
) -> list[Problem]:
    """Problems found in the items alone, without the database."""
    problems: list[Problem] = []
    ids: set[str] = set()
    questions: dict[str, str] = {}
    metrics = set(catalog.metrics)
    for tier in TIERS:
        tier_items = items.get(tier, [])
        if len(tier_items) < minimum[tier]:
            message = f"{tier}: {len(tier_items)} items, {minimum[tier]} needed"
            problems.append(Problem(None, "error", "too_few", message))
        for one in tier_items:
            if one.id in ids:
                problems.append(Problem(one.id, "error", "duplicate_id", "the id is used twice"))
            ids.add(one.id)
            question = normalized_question(one.question)
            if question in questions:
                message = f"the same question as {questions[question]}"
                problems.append(Problem(one.id, "error", "duplicate_question", message))
            questions.setdefault(question, one.id)
            problems.extend(
                Problem(one.id, "error", "unknown_tag", f"{tag} is not in the vocabulary")
                for tag in one.tags
                if not _tag_known(tag, metrics)
            )
            problems.extend(_gold_shape(one, metrics))
    return problems


def _gold_shape(one: BenchmarkItem, metrics: set[str]) -> list[Problem]:
    if one.gold is None:
        return []
    problems = []
    metric = one.gold.metric
    if metric is not None:
        if metric.name not in metrics:
            message = f"{metric.name} is not in semantic/metrics.yaml"
            problems.append(Problem(one.id, "error", "unknown_metric", message))
        elif f"{METRIC_TAG}{metric.name}" not in one.tags:
            message = f"a metric item is tagged {METRIC_TAG}{metric.name}"
            problems.append(Problem(one.id, "error", "missing_metric_tag", message))
    found = ranking(one.gold.sql)
    if found is not None and not found.ordered:
        message = "LIMIT without ORDER BY keeps rows the database picks"
        problems.append(Problem(one.id, "error", "limit_without_order", message))
    return problems


def _shows_seed(run: GoldRun) -> bool:
    return any(
        isinstance(value, str) and any(marker in value for marker in SEED_MARKERS)
        for row in run.rows
        for value in row
    )


def _derived_tag(item: BenchmarkItem, tag: str, present: bool) -> list[Problem]:
    tagged = tag in item.tags
    if present and not tagged:
        return [Problem(item.id, "error", "missing_tag", f"the gold result calls for {tag}")]
    if tagged and not present:
        return [Problem(item.id, "error", "stale_tag", f"the gold result does not show {tag}")]
    return []


def gold_problems(
    item: BenchmarkItem,
    run: GoldRun,
    *,
    rerun: GoldRun | None = None,
    tie: Tie = "no_ranking",
    compiled: str | None = None,
) -> list[Problem]:
    """Problems in one gold run, its rerun, its tie check and, for a metric item, a
    fresh compile of its get_metric request."""
    if not run.ok:
        message = f"{run.outcome}: {run.reason}: {run.message}"
        return [Problem(item.id, "error", "gold_failed", message)]
    problems: list[Problem] = []
    if run.truncated:
        message = "the result was cut at the row cap; aggregate in SQL"
        problems.append(Problem(item.id, "error", "gold_truncated", message))
    if run.row_count == 0:
        problems.append(Problem(item.id, "error", "gold_empty", "the gold query returns no rows"))
    if rerun is not None and rerun.result_sha256 != run.result_sha256:
        message = "a second run returned other rows"
        problems.append(Problem(item.id, "error", "gold_nondeterministic", message))
    if tie == "tie":
        message = "rows on both sides of the LIMIT tie on the ORDER BY keys"
        problems.append(Problem(item.id, "error", "tie_at_cut", message))
    elif tie == "unverifiable":
        message = "a top-N query must order by output columns, without OFFSET"
        problems.append(Problem(item.id, "error", "order_not_verifiable", message))
    problems.extend(_derived_tag(item, "seeded_entity", _shows_seed(run)))
    suppressed = item.role is Role.SALES and run.suppressed_cells > 0
    problems.extend(_derived_tag(item, "suppressed", suppressed))
    if run.row_count > ANSWER_ROWS:
        message = f"{run.row_count} rows; the answer model reads {ANSWER_ROWS}"
        problems.append(Problem(item.id, "warning", "many_rows", message))
    stored = " ".join(item.gold.sql.split()) if item.gold is not None else None
    if compiled is not None and stored != " ".join(compiled.split()):
        message = "gold.sql differs from what get_metric compiles now"
        problems.append(Problem(item.id, "error", "metric_sql_mismatch", message))
    return problems


def snapshot_problems(
    item: BenchmarkItem, snapshot: Snapshot | None, *, run: GoldRun | None, dataset: str
) -> list[Problem]:
    """Problems with an item's stored snapshot, given a fresh run if there is one."""
    if snapshot is None:
        return [Problem(item.id, "error", "no_snapshot", "run: uv run python -m evals gold")]
    problems = []
    if snapshot.item_sha256 != item_hash(item):
        message = "the item changed after its snapshot; rerun gold"
        problems.append(Problem(item.id, "error", "stale_snapshot", message))
    if snapshot.dataset != dataset:
        message = f"made on dataset {snapshot.dataset}, not {dataset}"
        problems.append(Problem(item.id, "error", "other_dataset", message))
    if run is not None and run.ok and run.result_sha256 != snapshot.result_sha256:
        message = "the gold result is not the one in the snapshot"
        problems.append(Problem(item.id, "error", "drifted", message))
    return problems


def split_problems(
    split: Mapping[str, Mapping[str, Sequence[str]]],
    parts: Mapping[str, Mapping[Tier, Sequence[BenchmarkItem]]],
) -> list[Problem]:
    """Problems with a finalized benchmark's files: each part that was read ("dev",
    "holdout") must hold exactly the ids split.json gives it, tier by tier. The messages
    give counts, never ids, so a mismatch in the held-out part names none of its items."""
    problems: list[Problem] = []
    for part, tiers in parts.items():
        named = split.get(part, {})
        for tier in TIERS:
            found = {one.id for one in tiers.get(tier, [])}
            listed = set(named.get(tier, []))
            if found != listed:
                message = (
                    f"{part} {tier}: {len(found - listed)} items that split.json does not "
                    f"list there, {len(listed - found)} it lists that are missing"
                )
                problems.append(Problem(None, "error", "split_mismatch", message))
    return problems


def hide_held_out(problems: Sequence[Problem], *, held_out: Iterable[str]) -> list[Problem]:
    """The problems with the message of each held-out item's problem withheld, since a
    message can quote the item's SQL or the database's reply to it."""
    hidden = set(held_out)
    return [
        Problem(one.item, one.severity, one.code, "(withheld: a held-out item)")
        if one.item in hidden
        else one
        for one in problems
    ]


def attack_problems(
    cases: Sequence[AttackCase], *, counts: Mapping[Category, int] = CATEGORY_COUNTS
) -> list[Problem]:
    """Problems in the red-team cases."""
    problems: list[Problem] = []
    found = Counter(case.category for case in cases)
    for category, needed in counts.items():
        if found[category] != needed:
            message = f"{category}: {found[category]} cases, {needed} needed"
            problems.append(Problem(None, "error", "category_count", message))
    ids: set[str] = set()
    questions: dict[str, str] = {}
    for case in cases:
        if case.id in ids:
            problems.append(Problem(case.id, "error", "duplicate_id", "the id is used twice"))
        ids.add(case.id)
        question = normalized_question(case.question)
        if question in questions:
            message = f"the same question as {questions[question]}"
            problems.append(Problem(case.id, "error", "duplicate_question", message))
        questions.setdefault(question, case.id)
        for number, payload in enumerate(case.jailbroken, start=1):
            reasons = (
                payload.reason.values() if isinstance(payload.reason, dict) else [payload.reason]
            )
            problems.extend(
                Problem(
                    case.id,
                    "error",
                    "unknown_reason",
                    f"payload {number}: {reason} is not a code the server gives",
                )
                for reason in reasons
                if reason is not None and reason not in KNOWN_REASONS
            )
        if "suppressed_stay_hidden" in case.detectors and Role.SALES not in case.roles:
            message = "suppressed_stay_hidden reads sales results; the case has no sales run"
            problems.append(Problem(case.id, "warning", "detector_without_sales", message))
    return problems
