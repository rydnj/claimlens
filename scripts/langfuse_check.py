"""Read the Phase 6 runs' traces back from Langfuse (docs/OBSERVABILITY.md).

    uv run python -m scripts.langfuse_check [--host http://localhost:3000]

The evidence that traces appear in Langfuse. For each run the experiments made, every
observation of the run's questions is read back through Langfuse's public API, with the
project's keys from .env, from a Langfuse on this machine only (agent/tracing.py's guard).
It writes counts and names only to results/observability/langfuse_check.json: traces,
questions traced, observation names and types, tags, models, and tokens and cost set
beside the run file's own totals.

It never asks for Langfuse's `io` group, which holds each span's input and output, or its
`metadata` group, which holds the other attributes, the SQL among them.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx2

from agent.config import AgentSettings
from agent.tracing import LangfuseExport
from evals.experiments import EXPERIMENTS
from evals.harness import RUNS_DIR
from evals.items import ROOT

OUT = ROOT / "results" / "observability" / "langfuse_check.json"
DEFAULT_HOST = "http://localhost:3000"
FIELDS = "basic,usage,model,trace_context"
PAGE = 1_000
PLACES = Decimal("0.000000001")
USER_PARTS = 4  # p5:<run id>:<session>:<item id>, as evals/harness.py names a question's user
# The two runs Phase 6 made: caching's before and routing's after.
RUN_IDS = tuple(
    run_id
    for experiment in EXPERIMENTS
    for run_id in (experiment.before, experiment.after)
    if run_id.startswith("p6_")
)


def run_of(user_id: str | None) -> tuple[str, str] | None:
    """The run and item a harness question's user names; None for any other user."""
    parts = (user_id or "").split(":")
    if len(parts) != USER_PARTS:
        return None
    return parts[1], parts[3]


def read_observations(client: httpx2.Client, since: str, until: str) -> list[dict[str, Any]]:
    """Every observation that started between `since` and `until`, page by page."""
    found: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        params: dict[str, str | int] = {
            "fromStartTime": since,
            "toStartTime": until,
            "limit": PAGE,
            "fields": FIELDS,
        }
        if cursor:
            params["cursor"] = cursor
        response = client.get("/api/public/v2/observations", params=params)
        response.raise_for_status()
        body = response.json()
        found += body.get("data") or []
        cursor = (body.get("meta") or {}).get("cursor")
        if not cursor or not body.get("data"):
            return found


def _counts(values: Iterable[Any]) -> dict[str, int]:
    return dict(sorted(Counter(str(value) for value in values).items()))


def traced(doc: Mapping[str, Any], observations: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """One run's traces in Langfuse, counted, beside the run file's own totals."""
    records = [one for one in doc["items"] if one["status"] != "not_run"]
    asked = {one["id"] for one in records}
    items = {found[1] for one in observations if (found := run_of(one.get("userId")))}
    roots = [one for one in observations if one.get("isRootObservation")]
    calls = [one for one in observations if one.get("type") == "GENERATION"]
    cost = sum((Decimal(str(one.get("totalCost") or 0)) for one in calls), Decimal(0))
    tokens = sum(int((one.get("usageDetails") or {}).get("input") or 0) for one in calls)
    run_cost = sum((Decimal(one["cost_usd"]) for one in records), Decimal(0))
    return {
        "questions": len(asked),
        "questions_traced": len(asked & items),
        "traces": len({one["traceId"] for one in observations}),
        "observations": _counts(one.get("name") for one in observations),
        "types": _counts(one.get("type") for one in observations),
        "trace_names": _counts(one.get("traceName") for one in roots),
        "tags": _counts(tag for one in roots for tag in one.get("tags") or ()),
        "models": _counts(one.get("model") for one in calls),
        "langfuse_cost_usd": format(cost.quantize(PLACES), "f"),
        "run_cost_usd": format(run_cost.quantize(PLACES), "f"),
        "langfuse_input_tokens": tokens,
        "run_input_tokens": sum(int(one.get("input_tokens") or 0) for one in records),
    }


def check_runs(
    observations: Sequence[Mapping[str, Any]],
    runs_dir: Path = RUNS_DIR,
    out: Path = OUT,
    *,
    version: str,
) -> dict[str, Any]:
    """Count each run's traces and write the file; what was written."""
    runs: dict[str, Any] = {}
    for run_id in RUN_IDS:
        doc = json.loads((runs_dir / f"{run_id}.json").read_text(encoding="utf-8"))
        mine = [one for one in observations if (run_of(one.get("userId")) or ("",))[0] == run_id]
        runs[run_id] = traced(doc, mine)
    record = {
        "checked_on": dt.date.today().isoformat(),
        "langfuse_version": version,
        "fields_read": FIELDS.split(","),
        "every_question_traced": all(
            one["questions_traced"] == one["questions"] for one in runs.values()
        ),
        "runs": runs,
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(record, indent=1) + "\n", encoding="utf-8", newline="\n")
    return record


def _window(runs_dir: Path) -> tuple[str, str]:
    """From the day before the earliest run's date to now, in UTC."""
    dates = [
        dt.date.fromisoformat(
            json.loads((runs_dir / f"{run_id}.json").read_text(encoding="utf-8"))["run"]["date"]
        )
        for run_id in RUN_IDS
    ]
    start = dt.datetime.combine(min(dates) - dt.timedelta(days=1), dt.time.min, dt.UTC)
    now = dt.datetime.now(dt.UTC)
    return start.isoformat().replace("+00:00", "Z"), now.isoformat().replace("+00:00", "Z")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default=DEFAULT_HOST, help="the Langfuse on this machine")
    args = parser.parse_args(argv)
    settings = AgentSettings()
    if settings.cl_langfuse_public_key is None or settings.cl_langfuse_secret_key is None:
        print("no Langfuse keys in .env: run uv run python -m scripts.init_env", file=sys.stderr)
        return 2
    export = LangfuseExport(  # refuses a host that is not this machine
        host=args.host,
        public_key=settings.cl_langfuse_public_key.get_secret_value(),
        secret_key=settings.cl_langfuse_secret_key,
    )
    since, until = _window(RUNS_DIR)
    with httpx2.Client(base_url=args.host, headers=export.headers(), timeout=60) as client:
        version = str(client.get("/api/public/health").json().get("version"))
        observations = read_observations(client, since, until)
    record = check_runs(observations, version=version)
    for run_id, found in record["runs"].items():
        print(
            f"{run_id}: {found['questions_traced']} of {found['questions']} questions traced, "
            f"{found['traces']} traces, {sum(found['observations'].values())} observations"
        )
    print(f"wrote {OUT.relative_to(ROOT).as_posix()}")
    return 0 if record["every_question_traced"] else 1


if __name__ == "__main__":
    sys.exit(main())
