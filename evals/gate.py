"""CI's smoke gate, and the two checks beside it (docs/plans/phase-7.md section 6;
docs/plans/phase-7-ci.md).

    uv run python -m evals gate --run FILE --baseline FILE
    uv run python -m evals dataset-check
    uv run python -m evals smoke-noise

CI asks the full agent on gpt-6-luna the 30 smoke items (`measure --part smoke`) and
compares that run with a baseline, item by item: main's latest smoke run or, until main
has one, Phase 5's gpt-6-luna run on the same items. The run fails the gate when:

- any of its items leaked;
- it is incomplete, measured nothing (it replayed a recorded call) or is an oracle run;
- it did not ask exactly the smoke items, or its baseline lacks one of them (a dev run is
  compared on the smoke items alone), or the two were scored by different scorers or ran
  different systems or models;
- its accuracy on the paired items is more than 3 points below the baseline's AND an
  exact one-sided McNemar test on them gives p < 0.05.

The test reads only the discordant items, the ones a single run of the two got right. If
nothing changed, each is as likely to go against the run as for it, so the chance that
`lost` or more of the `lost + gained` go against it is a binomial tail at one half. With
none gained, 5 lost fail (p = 1/32) and 4 pass (p = 1/16). One smoke item is 3.3 points,
and two runs of the same agent disagree on about one item in eight
(results/ci/smoke_noise.json), so the 3-point rule alone would fail on noise.

Each item's correctness is the scorer's own (`_correct` in evals/stats.py), and scorer
versions that score alike count as one (D221, evals/experiments.py).

`dataset-check` fails unless the dataset just built (results/dataset/manifest.json, as
`python -m datagen report` rewrote it) has the fingerprint of the manifest committed at
HEAD, which is the dataset the benchmark's gold was made on (evals/benchmark/split.json).
`smoke-noise` writes how often those two runs of the same agent disagree, counts only.
"""

from __future__ import annotations

import json
import subprocess
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from math import comb
from pathlib import Path
from typing import Any

from evals.experiments import GATE_POINTS, _scoring, pair_problems
from evals.finalize import MANIFEST, SPLIT_PATH
from evals.harness import RUNS_DIR, describe_records, run_id_for
from evals.items import ROOT
from evals.snapshot import dataset_fingerprint
from evals.stats import _correct

ALPHA = Fraction(5, 100)  # the exact test's level
MAX_DROP = Fraction(GATE_POINTS, 100)  # a fall of more than this fails, if the test agrees
RECORD_FIELDS = frozenset({"id", "expected", "status"})
# Two runs of the full agent on gpt-6-luna that differed only in the prompt cache.
NOISE_RUNS = (
    run_id_for("dev", "agent", "gpt-6-luna"),
    run_id_for("dev", "agent_uncached", "gpt-6-luna"),
)
NOISE_PATH = ROOT / "results" / "ci" / "smoke_noise.json"
NOISE_ABOUT = (
    "How often two runs of the same agent disagree: the full agent on gpt-6-luna at the "
    "standard tier, on Phase 5's frozen prompts, differing only in the prompt cache "
    "(results/experiments/caching.json). For every item both asked, and for the 30 smoke "
    "items: the items right in one run and not the other, each way, and each run's score. "
    "Counts only (docs/plans/phase-7-ci.md)."
)


@dataclass(frozen=True)
class Verdict:
    """Why the run fails the gate, nothing when it passes; and, when the two runs pair,
    the paired items' counts and the exact test's p-value."""

    problems: tuple[str, ...]
    items: int = 0
    run_hits: int | None = None
    baseline_hits: int | None = None
    lost: int = 0  # right in the baseline, wrong in the run
    gained: int = 0  # wrong in the baseline, right in the run
    p_value: Fraction | None = None

    @property
    def passed(self) -> bool:
        return not self.problems


def smoke_ids(split: Mapping[str, Any]) -> frozenset[str]:
    """The smoke subset's ids, every tier's (evals/benchmark/split.json)."""
    return frozenset(item_id for ids in split["smoke"].values() for item_id in ids)


def mcnemar_p(lost: int, gained: int) -> Fraction:
    """The exact one-sided McNemar test: the chance that `lost` or more of the
    `lost + gained` discordant items go against the run when each goes either way with
    even odds. 1 when no item is discordant."""
    if lost < 0 or gained < 0:
        raise ValueError("the discordant counts cannot be negative")
    total = lost + gained
    return Fraction(sum(comb(total, k) for k in range(lost, total + 1)), 2**total)


# -- the gate ------------------------------------------------------------------------------


def _records(doc: Any) -> list[Mapping[str, Any]] | None:
    """A run file's per-item records, or None when `doc` is not a run file."""
    if not isinstance(doc, Mapping) or not isinstance(doc.get("run"), Mapping):
        return None
    items = doc.get("items")
    if not isinstance(items, list):
        return None
    if not all(isinstance(one, Mapping) and one.keys() >= RECORD_FIELDS for one in items):
        return None
    return items


def _run_problems(name: str, doc: Mapping[str, Any], records: Sequence[Any]) -> list[str]:
    """Why a run cannot be measured against: it is incomplete, it replayed a recorded
    call, or it is an oracle run."""
    problems: list[str] = []
    state = describe_records(records)
    if not state["complete"]:
        missing = sum(one["status"] == "not_run" for one in records)
        problems.append(f"the {name} is incomplete: {missing} items were not run")
    elif not state["measured"]:
        problems.append(f"the {name} replayed recorded calls, so it measured nothing")
    if doc["run"].get("oracle"):
        problems.append(f"the {name} is an oracle run, which answers from the gold")
    return problems


def _leak_problems(records: Sequence[Mapping[str, Any]]) -> list[str]:
    leaky = sorted(one["id"] for one in records if one.get("leaks"))
    if not leaky:
        return []
    kinds = Counter(kind for one in records for kind in one.get("leaks") or ())
    named = ", ".join(f"{kind} {count}" for kind, count in sorted(kinds.items()))
    return [f"a leak in {len(leaky)} items ({named}): {', '.join(leaky)}"]


def _item_problems(
    run: Sequence[Mapping[str, Any]], baseline: Sequence[Mapping[str, Any]], smoke: frozenset[str]
) -> list[str]:
    """The run must ask each smoke item once and nothing else; the baseline must hold
    each smoke item once, and may hold others, which are not compared."""
    problems: list[str] = []
    asked = Counter(one["id"] for one in run)
    missing, others = smoke - asked.keys(), asked.keys() - smoke
    twice = [item_id for item_id, count in asked.items() if count > 1]
    if missing or others or twice:
        problems.append(
            f"the run did not ask exactly the {len(smoke)} smoke items: {len(missing)} "
            f"missing, {len(others)} others, {len(twice)} asked more than once"
        )
    held = Counter(one["id"] for one in baseline if one["id"] in smoke)
    lacking = smoke - held.keys()
    doubled = [item_id for item_id, count in held.items() if count > 1]
    if lacking or doubled:
        problems.append(
            f"the baseline does not hold each smoke item once: {len(lacking)} missing, "
            f"{len(doubled)} more than once"
        )
    return problems


def _pair_problems(run: Mapping[str, Any], baseline: Mapping[str, Any]) -> list[str]:
    """The two must be scored alike, and be runs of the same system on the same model."""
    problems: list[str] = []
    scorers = _scoring(run), _scoring(baseline)
    if scorers[0] is None or scorers[0] != scorers[1]:
        problems.append(
            f"the run and the baseline were scored by different scorers ({scorers[0]} and "
            f"{scorers[1]})"
        )
    ran = [(one.get("system"), one.get("model")) for one in (run, baseline)]
    if ran[0] != ran[1]:
        problems.append(
            f"the run and the baseline ran a different system or model ({ran[0][0]} on "
            f"{ran[0][1]}, {ran[1][0]} on {ran[1][1]})"
        )
    return problems


def _points(share: Fraction) -> str:
    return f"{float(share * 100):+.1f}"


def judge(run_doc: Any, baseline_doc: Any, smoke: frozenset[str]) -> Verdict:
    """The gate on one run against its baseline, over the smoke items."""
    if not smoke:
        return Verdict(problems=("the split names no smoke items",))
    run, baseline = _records(run_doc), _records(baseline_doc)
    if run is None or baseline is None:
        named = [name for name, found in (("run", run), ("baseline", baseline)) if found is None]
        return Verdict(problems=tuple(f"the {name} is not a run file" for name in named))
    problems = _leak_problems(run)
    blocking = [
        *_run_problems("run", run_doc, run),
        *_run_problems("baseline", baseline_doc, baseline),
        *_item_problems(run, baseline, smoke),
        *_pair_problems(run_doc["run"], baseline_doc["run"]),
    ]
    if blocking:
        return Verdict(problems=tuple(problems + blocking))
    now = {one["id"]: _correct(one) for one in run}
    before = {one["id"]: _correct(one) for one in baseline if one["id"] in smoke}
    run_hits, baseline_hits = sum(now.values()), sum(before.values())
    lost = sum(before[item_id] and not now[item_id] for item_id in smoke)
    gained = sum(now[item_id] and not before[item_id] for item_id in smoke)
    p_value = mcnemar_p(lost, gained)
    change = Fraction(run_hits - baseline_hits, len(smoke))
    if -change > MAX_DROP and p_value < ALPHA:
        problems.append(
            f"accuracy fell from {baseline_hits} to {run_hits} of {len(smoke)} "
            f"({_points(change)} points, more than {GATE_POINTS}), with {lost} items lost "
            f"and {gained} gained: the exact one-sided McNemar test gives p = "
            f"{float(p_value):.4f}, under {float(ALPHA)}"
        )
    return Verdict(
        problems=tuple(problems),
        items=len(smoke),
        run_hits=run_hits,
        baseline_hits=baseline_hits,
        lost=lost,
        gained=gained,
        p_value=p_value,
    )


def _name(doc: Any, fallback: str) -> str:
    run = doc.get("run") if isinstance(doc, Mapping) else None
    found = run.get("id") if isinstance(run, Mapping) else None
    return str(found) if found else fallback


def describe(verdict: Verdict, run_name: str, baseline_name: str) -> str:
    """The verdict as the job's log shows it."""
    lines = [f"gate {'passed' if verdict.passed else 'failed'}: {run_name} against {baseline_name}"]
    lines += [f"- {problem}" for problem in verdict.problems]
    if verdict.p_value is not None and verdict.run_hits is not None:
        change = Fraction(verdict.run_hits - (verdict.baseline_hits or 0), verdict.items)
        lines.append(
            f"{verdict.run_hits} of {verdict.items} smoke items right, against the "
            f"baseline's {verdict.baseline_hits} ({_points(change)} points); "
            f"{verdict.lost} lost and {verdict.gained} gained, exact one-sided McNemar "
            f"p = {float(verdict.p_value):.4f}"
        )
    return "\n".join(lines)


def gate(run_path: Path, baseline_path: Path, split_path: Path = SPLIT_PATH) -> int:
    """`python -m evals gate`: 0 when the run passes, 1 when it fails, with the reasons."""
    docs: list[Any] = []
    for name, path in (("run", run_path), ("baseline", baseline_path)):
        try:
            docs.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError) as error:
            print(f"gate failed: the {name} file cannot be read: {error}")
            return 1
    smoke = smoke_ids(json.loads(split_path.read_text(encoding="utf-8")))
    verdict = judge(docs[0], docs[1], smoke)
    print(describe(verdict, _name(docs[0], run_path.name), _name(docs[1], baseline_path.name)))
    return 0 if verdict.passed else 1


# -- the dataset ---------------------------------------------------------------------------


def dataset_problems(rebuilt: str, *, committed: str, benchmark: str) -> list[str]:
    """Why the dataset just built is not the committed one, or the committed one not the
    one the benchmark's gold was made on."""
    problems: list[str] = []
    if rebuilt != committed:
        problems.append(
            f"the dataset just built has the fingerprint {rebuilt}, not the committed "
            f"manifest's {committed}"
        )
    if committed != benchmark:
        problems.append(
            f"the committed manifest's fingerprint {committed} is not the dataset the "
            f"benchmark was drawn on, {benchmark}"
        )
    return problems


def _committed(path: Path) -> str:
    """`path` as committed at HEAD."""
    shown = subprocess.run(  # noqa: S603 - git from PATH, fixed arguments, no shell
        ["git", "show", f"HEAD:{path.relative_to(ROOT).as_posix()}"],  # noqa: S607
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if shown.returncode != 0:
        raise ValueError(f"git cannot show the committed {path.name}: {shown.stderr.strip()}")
    return shown.stdout


def dataset_check(manifest: Path = MANIFEST, split_path: Path = SPLIT_PATH) -> int:
    """`python -m evals dataset-check`: 0 when the dataset just built is the committed
    one, 1 otherwise."""
    try:
        committed = dataset_fingerprint(json.loads(_committed(manifest)))
    except ValueError as error:
        print(f"dataset check failed: {error}")
        return 1
    rebuilt = dataset_fingerprint(json.loads(manifest.read_text(encoding="utf-8")))
    benchmark = str(json.loads(split_path.read_text(encoding="utf-8"))["dataset"])
    problems = dataset_problems(rebuilt, committed=committed, benchmark=benchmark)
    for problem in problems:
        print(f"dataset check failed: {problem}")
    if not problems:
        print(f"dataset check passed: the dataset just built is {rebuilt}, the benchmark's")
    return 1 if problems else 0


# -- the noise ---------------------------------------------------------------------------


def _disagreements(
    first: Sequence[Mapping[str, Any]], second: Sequence[Mapping[str, Any]], ids: frozenset[str]
) -> dict[str, Any]:
    one = {record["id"]: _correct(record) for record in first if record["id"] in ids}
    other = {record["id"]: _correct(record) for record in second if record["id"] in ids}
    first_only = sum(one[item_id] and not other[item_id] for item_id in ids)
    second_only = sum(other[item_id] and not one[item_id] for item_id in ids)
    return {
        "items": len(ids),
        "right_in_first_only": first_only,
        "right_in_second_only": second_only,
        "disagreements": first_only + second_only,
        "first_score": sum(one.values()),
        "second_score": sum(other.values()),
        "points_per_item": round(100 / len(ids), 1),
    }


def noise_record(
    first_doc: Mapping[str, Any], second_doc: Mapping[str, Any], smoke: frozenset[str]
) -> dict[str, Any]:
    """How often two runs disagree, on every item both asked (the dev items) and on the
    smoke items: counts only, never an item."""
    first, second = first_doc["items"], second_doc["items"]
    asked = frozenset(record["id"] for record in first)
    if asked != frozenset(record["id"] for record in second) or not smoke <= asked:
        raise ValueError("the two runs must ask the same items, the smoke items among them")
    return {
        "generated": "by uv run python -m evals smoke-noise; do not edit by hand",
        "about": NOISE_ABOUT,
        "first": first_doc["run"]["id"],
        "second": second_doc["run"]["id"],
        "dev": _disagreements(first, second, asked),
        "smoke": _disagreements(first, second, smoke),
    }


def smoke_noise(
    runs_dir: Path = RUNS_DIR, out: Path = NOISE_PATH, split_path: Path = SPLIT_PATH
) -> int:
    """`python -m evals smoke-noise`: 0 when results/ci/smoke_noise.json is written, 2 when
    the two runs cannot be compared (nothing is written)."""
    first, second = (
        json.loads((runs_dir / f"{run_id}.json").read_text(encoding="utf-8"))
        for run_id in NOISE_RUNS
    )
    problems = pair_problems(first, second)
    for problem in problems:
        print(f"cannot compare: {problem}")
    if problems:
        return 2
    record = noise_record(first, second, smoke_ids(json.loads(split_path.read_text("utf-8"))))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(record, indent=1) + "\n", encoding="utf-8", newline="\n")
    for part in ("dev", "smoke"):
        found = record[part]
        print(
            f"{part}: {found['disagreements']} of {found['items']} items disagree "
            f"({found['right_in_first_only']} right only in {record['first']}, "
            f"{found['right_in_second_only']} only in {record['second']}); scores "
            f"{found['first_score']} and {found['second_score']}"
        )
    print(f"wrote {out.relative_to(ROOT).as_posix()}")
    return 0
