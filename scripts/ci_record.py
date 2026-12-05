"""Record a finished CI run of this repository in results/ci/NAME.json (docs/plans/
phase-7.md, sections 6 and 7), from GitHub's public API, with no token: the run, each
job's outcome and failed steps, and the tests each job named as failed.

GitHub shows a public repository's job logs only to signed-in users, but its check-run
annotations to anyone. So on GitHub Actions, pytest names its failed tests in one error
annotation (`failed_tests_annotation`, from tests/conftest.py), and this reads them back.
The record names no account.

    uv run python -m scripts.ci_record RUN_ID NAME
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "results" / "ci"
REPOSITORY = "rydnj/claimlens"
API = f"https://api.github.com/repos/{REPOSITORY}"
ANNOTATION_TITLE = "Failed tests"
RECORD_NAME = re.compile(r"[a-z0-9_]+")
TIMEOUT_S = 30


class RecordError(RuntimeError):
    """The run cannot be recorded."""


def failed_tests_annotation(nodeids: list[str]) -> str | None:
    """The workflow command that names every failed test in one error annotation, or
    None when none failed."""
    if not nodeids:
        return None
    message = "\n".join(nodeids)
    escaped = message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    return f"::error title={ANNOTATION_TITLE}::{escaped}"


def failed_tests_in(annotations: list[dict[str, Any]]) -> list[str]:
    """The failed tests the annotations name, in order."""
    found: list[str] = []
    for annotation in annotations:
        if annotation.get("title") == ANNOTATION_TITLE:
            found += [line for line in str(annotation.get("message", "")).splitlines() if line]
    return found


def steps_that(job: dict[str, Any], conclusion: str) -> list[str]:
    """The names of the job's steps that ended with this conclusion, in order."""
    return [step["name"] for step in job.get("steps", []) if step.get("conclusion") == conclusion]


def record_from(
    run: dict[str, Any], jobs: list[dict[str, Any]], annotations: dict[int, list[dict[str, Any]]]
) -> dict[str, Any]:
    """The record of a run, from the API's answers about it."""
    return {
        "run_id": run["id"],
        "url": run["html_url"],
        "workflow": run["name"],
        "event": run["event"],
        "branch": run["head_branch"],
        "head_sha": run["head_sha"],
        "conclusion": run["conclusion"],
        "jobs": [
            {
                "name": job["name"],
                "conclusion": job["conclusion"],
                "failed_steps": steps_that(job, "failure"),
                # A green run can still have skipped what matters, such as the smoke
                # without its secret.
                "skipped_steps": steps_that(job, "skipped"),
                "failed_tests": failed_tests_in(annotations.get(job["id"], [])),
            }
            for job in sorted(jobs, key=lambda found: str(found["name"]))
        ],
    }


def fetch(path: str) -> Any:
    """One answer from GitHub's public API for this repository."""
    request = urllib.request.Request(  # noqa: S310 - a fixed https address
        f"{API}/{path}",
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "claimlens-ci-record",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    with urllib.request.urlopen(request, timeout=TIMEOUT_S) as answer:  # noqa: S310
        return json.load(answer)


def record(run_id: int) -> dict[str, Any]:
    run = fetch(f"actions/runs/{run_id}")
    if run.get("status") != "completed":
        raise RecordError(f"run {run_id} has not finished: {run.get('status')}")
    jobs: list[dict[str, Any]] = fetch(f"actions/runs/{run_id}/jobs?per_page=100")["jobs"]
    annotations = {
        job["id"]: fetch(f"check-runs/{job['id']}/annotations?per_page=100")
        for job in jobs
        if job.get("conclusion") == "failure"
    }
    return record_from(run, jobs, annotations)


def record_path(name: str) -> Path:
    if not RECORD_NAME.fullmatch(name):
        raise RecordError("a record's name is lower-case letters, digits and underscores")
    return RESULTS / f"{name}.json"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m scripts.ci_record", description=__doc__)
    parser.add_argument("run_id", type=int, help="the workflow run's id")
    parser.add_argument("name", help="the record's name, as in results/ci/NAME.json")
    args = parser.parse_args(argv)
    try:
        path = record_path(args.name)
        found = record(args.run_id)
    except RecordError as error:
        print(f"ci_record: {error}", file=sys.stderr)
        return 2
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(found, indent=2) + "\n", encoding="utf-8", newline="\n")
    failed = {job["name"]: len(job["failed_tests"]) for job in found["jobs"] if job["failed_tests"]}
    print(
        f"{path.relative_to(ROOT).as_posix()}: {found['conclusion']}; failed tests by job {failed}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
