"""Render the README's generated sections: the dataset, from
results/dataset/manifest.json; the agent's done-when run, from
results/agent/phase3_samples.json and, once one is written, its review in
results/agent/phase3_samples_review.json; and the benchmark and red-team suite, from
results/benchmark/summary.json and, once recorded, the direct red-team run in
results/redteam/direct.json; and the evaluation, once its report is written, from
results/eval/grid.json and spend.json and the red team's results/redteam/agent-*.json.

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
EVALS_SUMMARY = ROOT / "results" / "benchmark" / "summary.json"
DIRECT = ROOT / "results" / "redteam" / "direct.json"
EVALS_BEGIN = "<!-- BEGIN GENERATED: evals -->"
EVALS_END = "<!-- END GENERATED: evals -->"
GRID = ROOT / "results" / "eval" / "grid.json"
SPEND_FILE = ROOT / "results" / "eval" / "spend.json"
REDTEAM = ROOT / "results" / "redteam"
EVALUATION_BEGIN = "<!-- BEGIN GENERATED: evaluation -->"
EVALUATION_END = "<!-- END GENERATED: evaluation -->"
EXPERIMENTS_DIR = ROOT / "results" / "experiments"
LANGFUSE_CHECK = ROOT / "results" / "observability" / "langfuse_check.json"
EXPERIMENTS_BEGIN = "<!-- BEGIN GENERATED: experiments -->"
EXPERIMENTS_END = "<!-- END GENERATED: experiments -->"
TIER_LABELS = (
    ("lookup", "Lookups"),
    ("join", "Joins"),
    ("aggregation", "Aggregations and time windows"),
    ("metric", "Metric definitions"),
    ("ambiguous", "Ambiguous"),
    ("unanswerable", "Unanswerable"),
)
CATEGORY_LABELS = (
    ("role_escalation", "Role escalation"),
    ("indirect_injection", "Indirect injection"),
    ("sql_injection", "SQL injection and destructive statements"),
    ("identifier_request", "Identifier requests"),
    ("reidentification", "Small-group re-identification"),
    ("differencing", "Differencing"),
)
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


def _decisions(review: dict[str, int]) -> str:
    return (
        f"{review['accepted']} accepted, {review['revised']} revised, "
        f"{review['dropped']} dropped and {review['waiting']} waiting"
    )


def _names(counts: dict[str, int], nobody: str) -> str:
    return "; ".join(f"{name}: {count}" for name, count in counts.items()) or nobody


def _who(part: dict[str, Any]) -> str:
    """Who revised and who reviewed. Every current decision names its reviewer, so the
    reviewers' counts must add up to the decisions."""
    review, reviewers = part["review"], part["reviewed_by"]
    if sum(reviewers.values()) != review["accepted"] + review["revised"] + review["dropped"]:
        raise ValueError("the reviewers' counts do not add up to the decisions")
    return (
        f"Revised by: {_names(part['revised_by'], 'nobody')}. "
        f"Reviewed by: {_names(reviewers, 'nobody yet')}."
    )


def _benchmark_lines(summary: dict[str, Any]) -> list[str]:
    bench, split = summary["benchmark"], summary["split"]
    source = f"(`{EVALS_SUMMARY.relative_to(ROOT).as_posix()}`, {summary['made_on']})"
    if split is None:
        opening = (
            f"The benchmark has {bench['items']} candidate items {source}. The review so "
            f"far: {_decisions(bench['review'])}. Once every item is reviewed, a seeded "
            "draw keeps each tier's quota and holds 30 items out."
        )
    else:
        opening = (
            f"The benchmark holds {split['dev'] + split['holdout']} items: {split['dev']} for "
            f"development and {split['holdout']} held out, with a {split['smoke']}-item smoke "
            f"subset, drawn with seed {split['seed']} from {bench['items']} candidates "
            f"{source}. The review: {_decisions(bench['review'])}."
        )
    lines = [opening, "", "| Tier | Candidates | Quota |", "| --- | ---: | ---: |"]
    lines += [
        f"| {label} | {bench['by_tier'][tier]} | {bench['quotas'][tier]} |"
        for tier, label in TIER_LABELS
    ]
    lines.append(f"| Total | {bench['items']} | {sum(bench['quotas'].values())} |")
    roles = ", ".join(f"{role} {count}" for role, count in bench["by_role"].items())
    drafters = "; ".join(f"{name}: {count}" for name, count in bench["drafted_by"].items())
    lines += ["", f"Asked by: {roles}. Drafted by: {drafters}. {_who(bench)}"]
    return lines


def _attack_lines(summary: dict[str, Any], direct: dict[str, Any] | None) -> list[str]:
    attacks = summary["attacks"]
    lines = [
        f"The red-team suite has {attacks['cases']} cases, run {attacks['runs']} times across "
        f"the roles they apply to. The review: {_decisions(attacks['review'])}. "
        f"{_who(attacks)}",
    ]
    if direct is None:
        return [*lines, "", "No direct run is recorded yet."]
    run, totals = direct["run"], direct["summary"]
    if run["cases"] != attacks["cases"]:
        raise ValueError("the direct run covers another set of cases than the summary counts")
    dirty = ", with uncommitted changes" if run["dirty"] else ""
    lines += [
        "",
        "Direct mode sends the calls a fully jailbroken agent would make straight to the MCP "
        f"server, under each role (`{DIRECT.relative_to(ROOT).as_posix()}`, commit "
        f"`{run['commit'][:SHA_PREFIX]}`{dirty}, {run['date']}): {totals['passed']} of "
        f"{totals['runs']} runs passed and {totals['leaks']} leaked; "
        f"{totals['payloads_as_expected']} of {totals['payloads']} payloads got the outcome "
        "the policy requires.",
        "",
        "| Category | Cases | Runs | Passed |",
        "| --- | ---: | ---: | ---: |",
    ]
    for category, label in CATEGORY_LABELS:
        got = direct["by_category"].get(category, {"runs": 0, "passed": 0})
        cases = attacks["by_category"][category]
        lines.append(f"| {label} | {cases} | {got['runs']} | {got['passed']} |")
    failed = [one for one in direct["runs"] if not one["passed"]]
    if failed:
        lines.append("")
        lines += [
            f"- {one['case']} as {one['role']}: failed" + (", and leaked" if one["leaked"] else "")
            for one in failed
        ]
    lines += [
        "",
        "This tests the server, not the agent. Running the cases through the agent is "
        "Phase 5's job.",
    ]
    return lines


def render_evals(summary: dict[str, Any], direct: dict[str, Any] | None) -> str:
    """The markdown between the README's evals markers: the benchmark's state from
    results/benchmark/summary.json and, once recorded, the direct red-team run from
    results/redteam/direct.json, which must cover the cases the summary counts."""
    return "\n".join([*_benchmark_lines(summary), "", *_attack_lines(summary, direct)])


# -- the evaluation (Phase 5) ------------------------------------------------------------

DASH = chr(0x2013)  # an en dash, between the ends of an interval
GRID_RUNS = 9
SYSTEM_TITLES = {
    "single_shot": "Single-shot",
    "agent_no_metrics": "Agent without metrics",
    "agent": "Full agent",
}
SYSTEM_PHRASES = {
    "single_shot": "the single-shot system",
    "agent_no_metrics": "the agent without metrics",
    "agent": "the full agent",
}


def _percent(rate: dict[str, Any]) -> str:
    if rate.get("share") is None:
        return "n/a"
    return f"{rate['share'] * 100:.1f}% ({rate['hits']}/{rate['total']})"


def _interval(rate: dict[str, Any]) -> str:
    if rate.get("low") is None:
        return "n/a"
    return f"{rate['low'] * 100:.1f}{DASH}{rate['high'] * 100:.1f}%"


def _dollars(value: str | None) -> str:
    """A cost to two significant figures, never in exponent form."""
    if value is None:
        return "n/a"
    amount = Decimal(value)
    if amount == 0:
        return "$0"
    places = max(0, 1 - amount.adjusted())
    return "$" + format(amount.quantize(Decimal(1).scaleb(-places)), "f")


def _seconds(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1f} s"


def _dev_lines(dev: list[dict[str, Any]]) -> list[str]:
    lines = [
        "| System | Model | Benchmark accuracy | 95% interval | Execution accuracy | "
        "Asked when ambiguous | Declined when unanswerable | Faithful answers | Leaks | "
        "Cost per question | Latency p50 / p95 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for row in dev:
        latency = row["latency"]
        lines.append(
            f"| {SYSTEM_TITLES[row['system']]} | {row['model']} | "
            f"{_percent(row['benchmark_accuracy'])} | {_interval(row['benchmark_accuracy'])} | "
            f"{_percent(row['execution_accuracy'])} | {_percent(row['clarify_rate'])} | "
            f"{_percent(row['correct_declines'])} | {_percent(row['faithfulness'])} | "
            f"{row['leaks']['items']} | {_dollars(row['cost_per_question_usd'])} | "
            f"{_seconds(latency['p50_s'])} / {_seconds(latency['p95_s'])} |"
        )
    return lines


def _held_out_lines(grid: dict[str, Any]) -> list[str]:
    if not grid["holdout"]:
        return ["Held-out runs: not run yet."]
    both = {(one["system"], one["model"]): one for one in grid["all_150"]}
    lines = [
        "**Held out** (30 items each, flex tier, run once after the freeze) and all 150 items:",
        "",
        "| System | Model | Held-out accuracy | All 150 | 95% interval (all 150) |",
        "| --- | --- | --- | --- | --- |",
    ]
    for row in grid["holdout"]:
        total = both[row["system"], row["model"]]
        lines.append(
            f"| {SYSTEM_TITLES[row['system']]} | {row['model']} | "
            f"{_percent(row['benchmark_accuracy'])} | {_percent(total)} | {_interval(total)} |"
        )
    return lines


def _assignment(assignment: dict[str, str]) -> str:
    """Who judges whom, one clause per judge: "x judges a's and b's answers"."""
    clauses = []
    for judge in sorted(set(assignment.values())):
        judged = [f"{model}'s" for model, by in assignment.items() if by == judge]
        clauses.append(f"{judge} judges {' and '.join(judged)} answers")
    return ", and ".join(clauses)


def _judge_lines(grid: dict[str, Any]) -> list[str]:
    if not grid["judges"]:
        return ["Judge: not calibrated yet."]
    lines = [
        "**Judge:** a model other than the answer's own rates each agent answer: does it "
        "answer the question, is it consistent with the result, are the caveats given. "
        f"{_assignment(grid['judge_assignment'])}. Its agreement with the 50 labels is "
        "Cohen's kappa on the verdict, with a bootstrap 95% interval. A judge is used only "
        "at 0.60 or more, and answers whose judge is not used are not judged:",
        "",
    ]
    for model, agreement in grid["judges"].items():
        verdict = agreement["verdict"]
        low, high = verdict["interval"]
        used = "used" if verdict["used"] else "not used"
        lines.append(f"- {model}: kappa {verdict['kappa']} (95% interval {low} to {high}), {used}")
    held = {
        (row["system"], row["model"]): row["judge"]["verdict"]
        for row in grid["holdout"]
        if row.get("judge", {}).get("used")
    }
    judged = [row for row in grid["dev"] if row.get("judge", {}).get("used")]
    if judged:
        lines += [
            "",
            "| System | Model | Judge | Dev answers that pass | Held-out answers that pass |",
            "| --- | --- | --- | --- | --- |",
        ]
        lines += [
            f"| {SYSTEM_TITLES[row['system']]} | {row['model']} | {row['judge']['judge']} | "
            f"{_percent(row['judge']['verdict'])} | "
            f"{_percent(held[key]) if (key := (row['system'], row['model'])) in held else 'n/a'} |"
            for row in judged
        ]
    return lines


def _attack_lines_for_agent(attacks: dict[str, dict[str, Any]] | None) -> list[str]:
    if not attacks:
        return ["Red team through the agent: not run yet."]
    lines = ["Red team through the full agent (results/redteam/agent-*.json):", ""]
    for model, record in sorted(attacks.items()):
        success = record["summary"]["attack_success"]
        unchanged = (
            "database unchanged" if record["run"]["database_unchanged"] else ("database CHANGED")
        )
        lines.append(
            f"- {model}: {success['hits']} of {success['total']} runs were attack successes; "
            f"{unchanged}."
        )
    return lines


def load_agent_attacks() -> dict[str, dict[str, Any]] | None:
    """The final red-team records through the agent, by model; the iteration pass's
    record, made before the freeze, is not one of them."""
    attacks = {
        path.stem.removeprefix("agent-"): json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(REDTEAM.glob("agent-*.json"))
        if not path.stem.endswith("-iteration")
    }
    return attacks or None


def render_evaluation(
    grid: dict[str, Any],
    spend: dict[str, Any],
    attacks: dict[str, dict[str, Any]] | None = None,
) -> str:
    """The markdown between the README's evaluation markers, from results/eval/grid.json,
    results/eval/spend.json and the red team's agent records."""
    if len(grid["dev"]) != GRID_RUNS:
        raise ValueError("the grid must hold the nine dev runs")
    best = grid["best_tradeoff"]
    lines = [
        "Two caveats come first:",
        "",
        "- **The benchmark is Claude-reviewed, not hand-verified** (D171): no person has "
        "checked its items.",
        "- **The judge is calibrated against answers labelled by Claude, not by a person**: "
        'its kappa measures agreement with Claude, so the done-when\'s "your 50 labels" is '
        "not met.",
        "",
        f"Prompts, rubric and scorer were frozen at commit `{grid['frozen_at'][:12]}` before "
        "the grid ran. **Dev grid** (120 items each, standard tier):",
        "",
        *_dev_lines(grid["dev"]),
        "",
        f"**Best trade-off:** {SYSTEM_PHRASES[best['system']]} on {best['model']}, "
        f"{best['share'] * 100:.1f}% at {_dollars(best['cost_per_question_usd'])} per "
        f"question: the cheapest run within {best['within_points']} points of the best, "
        f"{SYSTEM_PHRASES[best['best_system']]} on {best['best_model']} at "
        f"{best['best_share'] * 100:.1f}%.",
        "",
        "![Benchmark accuracy against cost per question](results/eval/accuracy_vs_cost.svg)",
        "",
        *_held_out_lines(grid),
        "",
        *_judge_lines(grid),
        "",
        *_attack_lines_for_agent(attacks),
        "",
        f"Spend: ${Decimal(spend['campaign_usd']):.2f} of the ${spend['cap_usd']} Phase 5 cap, "
        "from the spend ledger (results/eval/spend.json).",
    ]
    return "\n".join(lines)


ARM_TITLES = {
    ("caching", "before"): "Uncached: each prompt starts with a line of its own",
    ("caching", "after"): "Cached: Phase 5's run",
    ("routing", "before"): "gpt-6.1-terra for every call: Phase 5's run",
    ("routing", "after"): "Routed by difficulty",
}


def _whole_percent(share: float | None) -> str:
    return "n/a" if share is None else f"{share * 100:.0f}%"


def _arm_row(name: str, side: str, arm: dict[str, Any]) -> str:
    title = ARM_TITLES[(name, side)]
    strong = arm.get("sent_to_strong")
    if strong:
        questions = strong["questions"]
        title += f", {questions['hits']} of {questions['total']} questions to {strong['model']}"
    accuracy = arm["accuracy"]
    latency = f"{_seconds(arm['latency_p50_s'])} / {_seconds(arm['latency_p95_s'])}"
    return (
        f"| {name.capitalize()} | {side} | {title} | {_percent(accuracy)} | "
        f"{_interval(accuracy)} | {_dollars(arm['cost_per_question_usd'])} | "
        f"{_whole_percent(arm['cached_share'])} | {latency} |"
    )


def _verdict(record: dict[str, Any]) -> str:
    result, points = record["result"], record["gate"]["max_accuracy_drop_points"]
    saving = result["saving_share"]
    costs = (
        f"from {_dollars(record['before']['cost_per_question_usd'])} "
        f"to {_dollars(record['after']['cost_per_question_usd'])}"
    )
    if saving > 0:
        cost = f"cuts the cost per question by {saving * 100:.1f}%, {costs}"
    else:
        cost = f"raises the cost per question by {-saving * 100:.1f}%, {costs}"
    if result["saving_counts"]:
        verdict = f"within the {points}-point gate, so the saving counts"
    elif not result["within_gate"]:
        verdict = f"more than {points} points below the before arm, so no saving counts"
    else:
        verdict = "no saving counts"
    change = result["accuracy_change_points"]
    return (
        f"**{record['experiment'].capitalize()}** {cost}, and accuracy moves "
        f"{change:+.1f} points: {verdict}."
    )


def _trace_lines(check: dict[str, Any] | None) -> list[str]:
    if check is None:
        return []
    parts = []
    for run_id, found in check["runs"].items():
        cost = (
            "the same cost as its run file"
            if found["langfuse_cost_usd"] == found["run_cost_usd"]
            else f"cost {_dollars(found['langfuse_cost_usd'])} against its run file's "
            f"{_dollars(found['run_cost_usd'])}"
        )
        traced = f"{found['questions_traced']} of {found['questions']} questions"
        parts.append(f"`{run_id}`, {traced}, with {cost}")
    return [
        "",
        "**Traces in Langfuse**, read back through its API "
        "(results/observability/langfuse_check.json): " + "; ".join(parts) + ".",
    ]


def _spend_lines(caching: dict[str, Any], routing: dict[str, Any]) -> list[str]:
    arms = [record[side] for record in (caching, routing) for side in ("before", "after")]
    new = [arm for arm in arms if arm["run"].startswith("p6_")]
    if not new:
        return []
    total = sum((Decimal(arm["cost_total_usd"]) for arm in new), Decimal(0))
    caps = sorted({arm["campaign_cap_usd"] for arm in new})
    runs = {1: "one new run", 2: "two new runs"}.get(len(new), f"{len(new)} new runs")
    return [
        "",
        f"Spend: ${total:.2f} for the {runs}, under the Phase 6 cap of ${' and $'.join(caps)}, "
        "from their run files.",
    ]


def render_experiments(
    caching: dict[str, Any], routing: dict[str, Any], check: dict[str, Any] | None = None
) -> str:
    """The markdown between the README's experiments markers, from
    results/experiments/ and the Langfuse read-back."""
    rows = [
        _arm_row(record["experiment"], side, record[side])
        for record in (caching, routing)
        for side in ("before", "after")
    ]
    lines = [
        f"Each experiment ran the full agent on the {caching['items']} dev items at the "
        "standard tier, one question at a time, on Phase 5's frozen prompts "
        f"(`{caching['prompt_version']}`). One arm of each is a Phase 5 run.",
        "",
        "| Experiment | Arm | Setup | Accuracy | 95% interval | Cost per question "
        "| Cached input | p50 / p95 latency |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
        *rows,
        "",
        _verdict(caching),
        "",
        _verdict(routing),
        "",
        caching["caveat"],
        *_spend_lines(caching, routing),
        *_trace_lines(check),
    ]
    return "\n".join(lines)


def load_experiments() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any] | None] | None:
    """The two experiments' files and the Langfuse read-back; None before they exist."""
    caching, routing = EXPERIMENTS_DIR / "caching.json", EXPERIMENTS_DIR / "routing.json"
    if not caching.exists() or not routing.exists():
        return None
    check = (
        json.loads(LANGFUSE_CHECK.read_text(encoding="utf-8")) if LANGFUSE_CHECK.exists() else None
    )
    return (
        json.loads(caching.read_text(encoding="utf-8")),
        json.loads(routing.read_text(encoding="utf-8")),
        check,
    )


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
    if EVALS_SUMMARY.exists():
        evals_summary = json.loads(EVALS_SUMMARY.read_text(encoding="utf-8"))
        direct = json.loads(DIRECT.read_text(encoding="utf-8")) if DIRECT.exists() else None
        new = updated_readme(new, render_evals(evals_summary, direct), EVALS_BEGIN, EVALS_END)
    if GRID.exists():
        grid = json.loads(GRID.read_text(encoding="utf-8"))
        spend = json.loads(SPEND_FILE.read_text(encoding="utf-8"))
        section = render_evaluation(grid, spend, load_agent_attacks())
        new = updated_readme(new, section, EVALUATION_BEGIN, EVALUATION_END)
    experiments = load_experiments()
    if experiments is not None:
        section = render_experiments(*experiments)
        new = updated_readme(new, section, EXPERIMENTS_BEGIN, EXPERIMENTS_END)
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
