"""The benchmark summary written to results/benchmark/summary.json (docs/BENCHMARK.md).

Counts only, never an item's text: how many items and red-team cases there are, by tier,
role and category, where the review stands, and who drafted them. The README's benchmark
section is rendered from this file (scripts/render_readme.py).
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
) -> dict[str, int]:
    decided = current_decisions(entries, {one.id: item_hash(one) for one in items})
    counts = Counter(decided[one.id].decision if one.id in decided else "waiting" for one in items)
    return {key: counts[key] for key in ("accepted", "revised", "dropped", "waiting")}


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
            "review": _review(items, benchmark_entries),
            "drafted_by": dict(sorted(Counter(one.authorship.drafted_by for one in items).items())),
            "revised_before_review": sum(bool(one.authorship.revised_by) for one in items),
        },
        "attacks": {
            "cases": len(cases),
            "by_category": {category: categories[category] for category in CATEGORY_COUNTS},
            "runs": sum(len(case.roles) for case in cases),
            "review": _review(cases, attack_entries),
            "drafted_by": dict(
                sorted(Counter(case.authorship.drafted_by for case in cases).items())
            ),
        },
        "split": split_counts,
    }


def write_summary(path: Path, summary: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(summary, indent=2, ensure_ascii=False) + "\n"
    path.write_text(text, encoding="utf-8", newline="\n")
