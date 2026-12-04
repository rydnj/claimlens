"""Finalize (docs/BENCHMARK.md section 5): from the reviewed candidates to the benchmark.

Once every candidate and red-team case has a current decision, each tier's quota is
drawn from its kept items (accepted or revised). The draw is seeded and keeps each
role's share of the kept items, by largest remainder. Then 30 of the 150 are held out,
stratified by tier, and a 30-item smoke subset for continuous integration is named from
the other 120. Nothing reviewed is deleted: kept items not drawn are written as spares,
and dropped items apart, so the record of who wrote what stays whole.

Once final, `final_part` loads the dev or held-out items with their snapshots, and
`loaded_dataset` fingerprints the dataset loaded now, which every snapshot names.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import random
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from evals.items import (
    BENCHMARK,
    CATEGORY_COUNTS,
    QUOTAS,
    ROOT,
    TIERS,
    AttackCase,
    BenchmarkItem,
    Category,
    Tier,
    dump_items,
    item_hash,
    load_tier_files,
)
from evals.review import KEEPS, Entry, current_decisions
from evals.snapshot import Snapshot, dataset_fingerprint, load_snapshots, save_snapshots
from mcp_server.policy.roles import Role

HOLDOUT: dict[Tier, int] = {
    "lookup": 5,
    "join": 6,
    "aggregation": 6,
    "metric": 5,
    "ambiguous": 4,
    "unanswerable": 4,
}
SMOKE: dict[Tier, int] = dict(HOLDOUT)
SHOWN_IDS = 10  # ids listed in a readiness problem
MANIFEST = ROOT / "results" / "dataset" / "manifest.json"
SPLIT_PATH = BENCHMARK / "split.json"
PART_DIRS = {"dev": BENCHMARK / "items", "holdout": BENCHMARK / "holdout"}


@dataclass(frozen=True)
class Split:
    seed: int
    dev: dict[Tier, list[str]]
    holdout: dict[Tier, list[str]]
    smoke: dict[Tier, list[str]]
    spares: dict[Tier, list[str]]


def allocate(counts: Mapping[Role, int], total: int) -> dict[Role, int]:
    """Split `total` across roles in proportion to `counts`, by largest remainder,
    never giving a role more than it has."""
    available = sum(counts.values())
    if total > available:
        raise ValueError(f"{total} wanted, only {available} there")
    if total == 0 or available == 0:
        return dict.fromkeys(counts, 0)
    exact = {role: total * count / available for role, count in counts.items()}
    shares = {role: min(counts[role], math.floor(exact[role])) for role in counts}
    order = sorted(counts, key=lambda role: (-(exact[role] - math.floor(exact[role])), role.value))
    left = total - sum(shares.values())
    while left:
        for role in order:
            if left and shares[role] < counts[role]:
                shares[role] += 1
                left -= 1
    return shares


def _rng(seed: int, tier: Tier, stage: str) -> random.Random:
    """A generator for one draw. Seeded on purpose: the split must be reproducible,
    and it guards nothing secret."""
    return random.Random(f"{seed}:{tier}:{stage}")  # noqa: S311 - reproducible, not secret


def _draw(items: Sequence[BenchmarkItem], count: int, rng: random.Random) -> list[BenchmarkItem]:
    by_role: dict[Role, list[BenchmarkItem]] = defaultdict(list)
    for one in sorted(items, key=lambda one: one.id):
        by_role[one.role].append(one)
    shares = allocate({role: len(group) for role, group in by_role.items()}, count)
    drawn: list[BenchmarkItem] = []
    for role in sorted(by_role, key=lambda role: role.value):
        drawn.extend(rng.sample(by_role[role], shares[role]))
    return sorted(drawn, key=lambda one: one.id)


def make_split(
    kept: Mapping[Tier, Sequence[BenchmarkItem]],
    *,
    seed: int,
    quotas: Mapping[Tier, int] = QUOTAS,
    holdout: Mapping[Tier, int] = HOLDOUT,
    smoke: Mapping[Tier, int] = SMOKE,
) -> Split:
    """Draw each tier's quota, then the held-out and smoke sets, all seeded."""
    dev: dict[Tier, list[str]] = {}
    held: dict[Tier, list[str]] = {}
    smoked: dict[Tier, list[str]] = {}
    spares: dict[Tier, list[str]] = {}
    for tier in TIERS:
        pool = list(kept.get(tier, []))
        chosen = _draw(pool, quotas[tier], _rng(seed, tier, "quota"))
        out = _draw(chosen, holdout[tier], _rng(seed, tier, "holdout"))
        out_ids = {one.id for one in out}
        rest = [one for one in chosen if one.id not in out_ids]
        chosen_ids = {one.id for one in chosen}
        dev[tier] = [one.id for one in rest]
        held[tier] = sorted(out_ids)
        smoked[tier] = [one.id for one in _draw(rest, smoke[tier], _rng(seed, tier, "smoke"))]
        spares[tier] = sorted(one.id for one in pool if one.id not in chosen_ids)
    return Split(seed=seed, dev=dev, holdout=held, smoke=smoked, spares=spares)


def _listed(ids: Sequence[str]) -> str:
    shown = ", ".join(ids[:SHOWN_IDS])
    return shown + (", ..." if len(ids) > SHOWN_IDS else "")


def readiness_problems(
    candidates: Mapping[Tier, Sequence[BenchmarkItem]],
    cases: Sequence[AttackCase],
    benchmark_entries: Sequence[Entry],
    attack_entries: Sequence[Entry],
    *,
    quotas: Mapping[Tier, int] = QUOTAS,
    counts: Mapping[Category, int] = CATEGORY_COUNTS,
) -> list[str]:
    """Why finalize cannot run yet; empty when it can."""
    problems: list[str] = []
    items = [one for tier in TIERS for one in candidates.get(tier, [])]
    decided = current_decisions(benchmark_entries, {one.id: item_hash(one) for one in items})
    missing = [one.id for one in items if one.id not in decided]
    if missing:
        noun = "item" if len(missing) == 1 else "items"
        problems.append(
            f"{len(missing)} benchmark {noun} without a current decision: {_listed(missing)}"
        )
    case_decided = current_decisions(attack_entries, {case.id: item_hash(case) for case in cases})
    missing_cases = [case.id for case in cases if case.id not in case_decided]
    if missing_cases:
        noun = "case" if len(missing_cases) == 1 else "cases"
        waiting = _listed(missing_cases)
        problems.append(
            f"{len(missing_cases)} red-team {noun} without a current decision: {waiting}"
        )
    if not missing:
        for tier in TIERS:
            kept = sum(decided[one.id].decision in KEEPS for one in candidates.get(tier, []))
            if kept < quotas[tier]:
                problems.append(f"{tier}: {kept} kept, {quotas[tier]} needed")
    if not missing_cases:
        kept_cases = Counter(
            case.category for case in cases if case_decided[case.id].decision in KEEPS
        )
        for category, needed in counts.items():
            if kept_cases[category] != needed:
                problems.append(
                    f"red-team {category}: {kept_cases[category]} kept, {needed} needed"
                )
    return problems


def write_split(
    split: Split,
    kept: Mapping[Tier, Sequence[BenchmarkItem]],
    snapshots: Mapping[str, Snapshot],
    out_dir: Path,
    *,
    dropped: Sequence[BenchmarkItem],
    dataset: str,
    made_on: dt.date | None = None,
) -> None:
    """Write the dev and held-out items with their snapshots, the spares, the dropped
    items and split.json under `out_dir`."""
    by_id = {one.id: one for tier in TIERS for one in kept.get(tier, [])}
    for part, ids in (("items", split.dev), ("holdout", split.holdout)):
        for tier in TIERS:
            dump_items(out_dir / part / f"{tier}.yaml", [by_id[i] for i in ids[tier]])
            tier_snapshots = {i: snapshots[i] for i in ids[tier] if i in snapshots}
            save_snapshots(out_dir / part / f"{tier}.gold.json", tier, tier_snapshots)
    spare_items = [by_id[i] for tier in TIERS for i in split.spares[tier]]
    dump_items(
        out_dir / "spares.yaml", spare_items, ["Kept in review, not drawn into the benchmark."]
    )
    dump_items(out_dir / "dropped.yaml", dropped, ["Dropped in review; reasons in review.jsonl."])
    record = {
        "seed": split.seed,
        "dataset": dataset,
        "made_on": (made_on or dt.date.today()).isoformat(),
        "dev": split.dev,
        "holdout": split.holdout,
        "smoke": split.smoke,
        "spares": split.spares,
        "dropped": [one.id for one in dropped],
    }
    text = json.dumps(record, indent=2, ensure_ascii=False) + "\n"
    (out_dir / "split.json").write_text(text, encoding="utf-8", newline="\n")


def loaded_dataset() -> str:
    """The fingerprint of the dataset loaded now, from its manifest."""
    return dataset_fingerprint(json.loads(MANIFEST.read_text(encoding="utf-8")))


def final_part(part: str) -> tuple[dict[Tier, list[BenchmarkItem]], dict[str, Snapshot]]:
    """One part of the finalized benchmark ("dev" or "holdout"): its items and snapshots."""
    folder = PART_DIRS[part]
    snapshots = {
        key: value
        for tier in TIERS
        for key, value in load_snapshots(folder / f"{tier}.gold.json").items()
    }
    return load_tier_files(folder), snapshots
