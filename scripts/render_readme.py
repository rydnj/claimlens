"""Render the README's generated sections: the dataset, from
results/dataset/manifest.json, and the agent's done-when run, from
results/agent/phase3_samples.json and, once one is written, its review in
results/agent/phase3_samples_review.json.

Every number in them comes from those files, which `python -m datagen report` and
`python -m scripts.agent_samples` write, so no figure in the README is typed by hand
(CLAUDE.md). The samples script checks statuses only; the review records, per sample,
whether the answer was right, and is refused unless it covers exactly the run shown
(review 3). `--check` exits with status 1 when the README is out of date.
"""

from __future__ import annotations

import argparse
import json
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
README = ROOT / "README.md"
MANIFEST = ROOT / "results" / "dataset" / "manifest.json"
BEGIN = "<!-- BEGIN GENERATED: dataset -->"
END = "<!-- END GENERATED: dataset -->"
SAMPLES = ROOT / "results" / "agent" / "phase3_samples.json"
REVIEW = ROOT / "results" / "agent" / "phase3_samples_review.json"
# The fields of a run that its review must name, so a review cannot outlive its run.
REVIEW_RUN_FIELDS = ("date", "model", "prompt_version", "samples_asked", "spent_usd_this_run")
AGENT_BEGIN = "<!-- BEGIN GENERATED: agent -->"
AGENT_END = "<!-- END GENERATED: agent -->"
# The done-when's outcomes: the status, its label and the summary's count of it.
OUTCOMES = (
    ("answered", "Answered with SQL and a trace", "answered_with_sql_and_trace"),
    ("clarify", "Asked one clarifying question", "clarified"),
    ("declined", "Declined", "declined"),
)
SHA_PREFIX = 12
VIEW_ORDER = (
    "patients",
    "encounters",
    "claims",
    "claim_lines",
    "conditions",
    "procedures",
    "medications",
    "member_months",
    "payers",
    "organizations",
    "providers",
    "codes",
)
SALES_ORDER = ("claims_summary", "membership_summary", "payers", "regions")
# Reference tables the attack seed adds rows to (D10), by the word for one row.
SEEDED = (("payers", "payer"), ("organizations", "organization"), ("providers", "provider"))


def _seeded_rows(raw: dict[str, int], views: dict[str, int]) -> str:
    """How many rows each seeded table's views hold beyond raw, as words."""
    counts = [
        f"{views[table] - raw[table]:,} {one if views[table] - raw[table] == 1 else table}"
        for table, one in SEEDED
    ]
    return f"{', '.join(counts[:-1])} and {counts[-1]}"


def render(manifest: dict[str, Any]) -> str:
    """The markdown between the README markers."""
    synthea, generation, run = manifest["synthea"], manifest["generation"], manifest["run"]
    window = manifest["window"]
    supervisor = manifest["view_rows"]["v_supervisor"]
    if manifest["view_rows"]["v_analyst"] != supervisor:
        raise ValueError(
            "the supervisor and analyst views have different row counts, so one table "
            "cannot stand for both; show the analyst counts too"
        )
    sales = manifest["view_rows"].get("v_sales") or {}
    if set(sales) != set(SALES_ORDER):
        raise ValueError(
            "the manifest does not count every sales table; run python -m datagen report"
        )
    lines = [
        f"Generated with Synthea {synthea['version']} "
        f"(jar SHA-256 `{synthea['jar_sha256'][:SHA_PREFIX]}…`), "
        f"run `{run['name']}`.",
        "",
        "| Setting | Value |",
        "| --- | --- |",
        f"| State | {generation['state']} |",
        f"| Population (`-p`) | {run['population']:,} |",
        f"| Seeds (`-s`, `-cs`) | {generation['seed']}, {generation['clinician_seed']} |",
        f"| Reference date (today in every query) | {generation['reference_date']} |",
        f"| Role views cover | {window['start']} up to {window['end']} |",
        "",
        "Raw tables, exactly as exported (row counts match the CSVs):",
        "",
        "| Table | Rows | CSV SHA-256 |",
        "| --- | ---: | --- |",
    ]
    for table, rows in manifest["raw_rows"].items():
        digest = run["files"][table]["sha256"][:SHA_PREFIX]
        lines.append(f"| `{table}` | {rows:,} | `{digest}…` |")
    patients = manifest["patients"]
    lines += [
        "",
        f"Synthea's population counts the living: the {patients['alive']:,} patients alive on "
        f"the reference date and the {patients['deceased']:,} who died during the simulation "
        f"make up the {manifest['raw_rows']['patients']:,} patient rows.",
        "",
        "Role views (supervisors and analysts see the same rows, masked differently):",
        "",
        "| View | Rows |",
        "| --- | ---: |",
    ]
    for view in VIEW_ORDER:
        if view in supervisor:
            lines.append(f"| `{view}` | {supervisor[view]:,} |")
    lines += [
        "",
        f"Beyond the raw tables, these views hold the attack rows seeded for the injection "
        f"tests (D10): {_seeded_rows(manifest['raw_rows'], supervisor)}, whose names carry "
        "prompt-injection text or a synthetic patient's SSN.",
        "",
        "Sales tables (summary cells only, suppressed when the database is built):",
        "",
        "| Table | Rows |",
        "| --- | ---: |",
    ]
    lines += [f"| `{table}` | {sales[table]:,} |" for table in SALES_ORDER]
    return "\n".join(lines)


def _usd(value: str, places: int) -> str:
    return f"${Decimal(value):.{places}f}"


def render_agent(summary: dict[str, Any], review: dict[str, Any] | None = None) -> str:
    """The markdown between the README's agent markers: the run, and its review if one is
    given, which must be of exactly this run (ValueError otherwise)."""
    run, done, samples = summary["run"], summary["done_when"], summary["samples"]
    lines = [
        f"The done-when run asked {run['samples_asked']} questions through the agent API on "
        f"`{run['model']}`, prompt version `{run['prompt_version']}`, on {run['date']} "
        "(`results/agent/phase3_samples.json`).",
        "",
    ]
    right: dict[str, bool] | None = None
    if review is None:
        lines += ["| Outcome | Needed | Got |", "| --- | ---: | ---: |"]
        lines += [
            f"| {label} | {done['needed'][status]} | {done[count]} |"
            for status, label, count in OUTCOMES
        ]
        lines += [
            "",
            "These counts check each status, not whether the answer is right. No review of "
            "this run is recorded yet.",
        ]
    else:
        verdicts = right = _verdicts(summary, review)
        lines += ["| Outcome | Needed | Got | Reviewed right |", "| --- | ---: | ---: | ---: |"]
        for status, label, count in OUTCOMES:
            reviewed = sum(
                1
                for sample in samples
                if sample.get("status") == status
                and sample["expected"] == status
                and verdicts[sample["id"]]
            )
            lines.append(f"| {label} | {done['needed'][status]} | {done[count]} | {reviewed} |")
        notes = {item["id"]: item["note"] for item in review["samples"]}
        wrong = [sample["id"] for sample in samples if not verdicts[sample["id"]]]
        lines += [
            "",
            f"{review['reviewer']} reviewed each sample against its question "
            f"(`{REVIEW.relative_to(ROOT).as_posix()}`): "
            f"{len(samples) - len(wrong)} of {len(samples)} right.",
        ]
        if wrong:
            lines += ["", *(f"- {sample_id}: {notes[sample_id]}" for sample_id in wrong)]
    lines += [
        "",
        "| Sample | Role | Status | Rows | Model calls | Cost | Seconds |"
        if right is None
        else "| Sample | Role | Status | Right | Rows | Model calls | Cost | Seconds |",
        "| --- | --- | --- | ---: | ---: | ---: | ---: |"
        if right is None
        else "| --- | --- | --- | --- | ---: | ---: | ---: | ---: |",
    ]
    for sample in samples:
        rows = "" if sample["rows"] is None else f"{sample['rows']:,}"
        verdict = "" if right is None else f"{'yes' if right[sample['id']] else 'no'} | "
        lines.append(
            f"| {sample['id']} | {sample['role']} | {sample['status']} | {verdict}{rows} | "
            f"{sample['model_calls']} | {_usd(sample['cost_usd'], 6)} | {sample['latency_s']} |"
        )
    unsupported = sum(sample["unsupported_numbers"] for sample in samples)
    filtered = sum(1 for sample in samples if sample["filtered"])
    lines += [
        "",
        f"Numbers in the answers that their results do not hold: {unsupported}. Answers the "
        f"filters changed: {filtered}. This run cost {_usd(run['spent_usd_this_run'], 4)}, "
        f"and all runs of the script so far {_usd(run['spent_usd_all_runs'], 4)}, against a "
        f"cap of {_usd(run['max_usd_for_all_runs_of_this_script'], 2)}.",
    ]
    return "\n".join(lines)


def load_review(path: Path = REVIEW) -> dict[str, Any] | None:
    """The samples run's review, or None while there is none."""
    if not path.exists():
        return None
    review: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return review


def _verdicts(summary: dict[str, Any], review: dict[str, Any]) -> dict[str, bool]:
    """Each sample's reviewed verdict, by id. The review must name the run shown and
    give one true-or-false verdict, with a note, for each of its samples and no other."""
    run = summary["run"]
    named = review.get("run", {})
    if any(named.get(field) != run.get(field) for field in REVIEW_RUN_FIELDS):
        raise ValueError("the review is of another run than results/agent/phase3_samples.json")
    items = review.get("samples", [])
    ids = [item.get("id") for item in items]
    if sorted(ids) != sorted(sample["id"] for sample in summary["samples"]):
        raise ValueError("the review must cover each sample of the run once, and no other")
    if not all(isinstance(item.get("right"), bool) for item in items):
        raise ValueError("each verdict in the review must be true or false")
    if not all(isinstance(item.get("note"), str) and item["note"] for item in items):
        raise ValueError("each verdict in the review needs a note saying why")
    return {item["id"]: item["right"] for item in items}


def updated_readme(readme: str, section: str, begin: str = BEGIN, end: str = END) -> str:
    start, stop = readme.index(begin) + len(begin), readme.index(end)
    return f"{readme[:start]}\n{section}\n{readme[stop:]}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail if the README is stale")
    args = parser.parse_args(argv)
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    samples = json.loads(SAMPLES.read_text(encoding="utf-8"))
    readme = README.read_text(encoding="utf-8")
    new = updated_readme(readme, render(manifest))
    new = updated_readme(new, render_agent(samples, load_review()), AGENT_BEGIN, AGENT_END)
    if args.check:
        if new != readme:
            print("README.md's generated sections are stale; run scripts/render_readme.py")
            return 1
        return 0
    README.write_text(new, encoding="utf-8", newline="\n")
    print("README.md generated sections updated")
    return 0


if __name__ == "__main__":
    sys.exit(main())
