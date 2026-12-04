"""The benchmark summary written to results/benchmark/summary.json (docs/BENCHMARK.md).

Counts only, never an item's text: how many items and red-team cases there are, by tier,
role and category, where the review stands, and who drafted, revised and reviewed them.
A reviewer is counted for each item whose current decision they made, so a decision a
later one replaced counts for nobody. The README's benchmark section is rendered from
this file (scripts/render_readme.py).
"""

from __future__ import annotations

import datetime as dt
import json
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from evals.items import (
    CANDIDATES,
    CATEGORY_COUNTS,
    QUOTAS,
    ROOT,
    TIERS,
    AttackCase,
    BenchmarkItem,
    item_hash,
)
from evals.review import Entry, current_decisions
from mcp_server.policy.roles import Role

SUMMARY_PATH = ROOT / "results" / "benchmark" / "summary.json"


def _review(
    items: Sequence[BenchmarkItem | AttackCase], entries: Sequence[Entry]
) -> tuple[dict[str, int], dict[str, int]]:
    """The count of each current decision, and of each reviewer's current decisions."""
    decided = current_decisions(entries, {one.id: item_hash(one) for one in items})
    counts = Counter(decided[one.id].decision if one.id in decided else "waiting" for one in items)
    reviewers = Counter(decided[one.id].reviewer for one in items if one.id in decided)
    review = {key: counts[key] for key in ("accepted", "revised", "dropped", "waiting")}
    return review, dict(sorted(reviewers.items()))


def _revised_by(items: Sequence[BenchmarkItem | AttackCase]) -> dict[str, int]:
    """How many items each reviser revised, once per item however often they appear."""
    revisers = Counter(name for one in items for name in set(one.authorship.revised_by))
    return dict(sorted(revisers.items()))


def build_summary(
    items: Sequence[BenchmarkItem],
    cases: Sequence[AttackCase],
    benchmark_entries: Sequence[Entry],
    attack_entries: Sequence[Entry],
    *,
    dataset: str,
    split: Mapping[str, Any] | None,
    today: dt.date,
) -> dict[str, Any]:
    tiers = Counter(one.tier for one in items)
    roles = Counter(one.role.value for one in items)
    categories = Counter(case.category for case in cases)
    split_counts = None
    if split is not None:
        split_counts = {
            "seed": split["seed"],
            "dev": sum(len(ids) for ids in split["dev"].values()),
            "holdout": sum(len(ids) for ids in split["holdout"].values()),
            "smoke": sum(len(ids) for ids in split["smoke"].values()),
        }
    review, reviewed_by = _review(items, benchmark_entries)
    attack_review, attack_reviewed_by = _review(cases, attack_entries)
    return {
        "made_on": today.isoformat(),
        "stage": "final" if split is not None else "candidates",
        "dataset": dataset,
        "benchmark": {
            "items": len(items),
            "by_tier": {tier: tiers[tier] for tier in TIERS},
            "by_role": {role.value: roles[role.value] for role in Role},
            "quotas": dict(QUOTAS),
            "candidate_targets": dict(CANDIDATES),
            "review": review,
            "drafted_by": dict(sorted(Counter(one.authorship.drafted_by for one in items).items())),
            "revised_by": _revised_by(items),
            "reviewed_by": reviewed_by,
        },
        "attacks": {
            "cases": len(cases),
            "by_category": {category: categories[category] for category in CATEGORY_COUNTS},
            "runs": sum(len(case.roles) for case in cases),
            "review": attack_review,
            "drafted_by": dict(
                sorted(Counter(case.authorship.drafted_by for case in cases).items())
            ),
            "revised_by": _revised_by(cases),
            "reviewed_by": attack_reviewed_by,
        },
        "split": split_counts,
    }


def write_summary(path: Path, summary: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(summary, indent=2, ensure_ascii=False) + "\n"
    path.write_text(text, encoding="utf-8", newline="\n")
