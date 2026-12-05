"""Recording a CI run from GitHub's public API (scripts/ci_record.py).

On GitHub Actions, pytest names its failed tests in one error annotation
(tests/conftest.py), since a public repository's job logs need a signed-in user and its
annotations do not. These tests check the annotation's round trip and the record built
from the API's answers, with no network.
"""

from __future__ import annotations

from typing import Any

import pytest

from scripts import ci_record

FAILED = [
    "tests/unit/test_output_filter.py::test_an_ssn_pattern_anywhere_in_a_text_cell_is_a_hit",
    "tests/unit/test_gateway.py::test_ssns_block_in_any_form[ref 999-12-3456-kinds0]",
    "tests/integration/test_redteam_direct.py::test_attack[RT28-analyst-50%]",
]


def as_github_stores_it(command: str) -> dict[str, Any]:
    """The annotation GitHub makes from a workflow command, its escapes undone."""
    head, message = command.split("::", 2)[1:]
    title = head.removeprefix("error title=")
    for escape, character in (
        ("%0A", "\n"),
        ("%0D", "\r"),
        ("%3A", ":"),
        ("%2C", ","),
        ("%25", "%"),
    ):
        message = message.replace(escape, character)
        title = title.replace(escape, character)
    return {"annotation_level": "failure", "title": title, "message": message}


def test_every_failed_test_survives_the_annotation() -> None:
    command = ci_record.failed_tests_annotation(FAILED)
    assert command is not None
    assert command.startswith("::error title=")
    assert "\n" not in command
    stored = as_github_stores_it(command)
    assert ci_record.failed_tests_in([stored]) == FAILED


def test_a_run_with_no_failure_has_no_annotation() -> None:
    assert ci_record.failed_tests_annotation([]) is None


def test_only_the_tests_annotation_is_read() -> None:
    other = {
        "annotation_level": "failure",
        "title": "",
        "message": "Process completed with exit code 1.",
    }
    assert ci_record.failed_tests_in([other]) == []


RUN: dict[str, Any] = {
    "id": 47568129072,
    "html_url": "https://github.com/rydnj/claimlens/actions/runs/47568129072",
    "name": "CI",
    "event": "push",
    "head_branch": "phase-7-leaky-change",
    "head_sha": "55e8bfc" + "0" * 33,
    "status": "completed",
    "conclusion": "failure",
    "actor": {"login": "someone"},
}


def job(
    job_id: int,
    name: str,
    conclusion: str,
    failed_step: str | None = None,
    skipped_step: str | None = None,
) -> dict[str, Any]:
    steps = [{"name": "Check out", "conclusion": "success"}]
    if failed_step is not None:
        steps.append({"name": failed_step, "conclusion": "failure"})
    if skipped_step is not None:
        steps.append({"name": skipped_step, "conclusion": "skipped"})
    return {"id": job_id, "name": name, "conclusion": conclusion, "steps": steps}


def test_the_record_holds_each_jobs_outcome_and_failed_tests() -> None:
    jobs = [
        job(2, "Unit", "failure", "Unit tests"),
        job(1, "Checks", "success"),
        job(3, "Terraform plan", "skipped"),
    ]
    command = ci_record.failed_tests_annotation(FAILED[:2])
    assert command is not None
    record = ci_record.record_from(RUN, jobs, {2: [as_github_stores_it(command)]})
    assert record["run_id"] == RUN["id"]
    assert record["branch"] == "phase-7-leaky-change"
    assert record["conclusion"] == "failure"
    assert [found["name"] for found in record["jobs"]] == ["Checks", "Terraform plan", "Unit"]
    unit = record["jobs"][2]
    assert unit == {
        "name": "Unit",
        "conclusion": "failure",
        "failed_steps": ["Unit tests"],
        "skipped_steps": [],
        "failed_tests": FAILED[:2],
    }
    assert "someone" not in str(record)  # no one's account name


def test_a_green_run_still_shows_the_steps_it_skipped() -> None:
    # Without the OpenAI secret the gate passes with its smoke skipped, and the record says so.
    smoke = "Ask the agent the 30 smoke items on gpt-6-luna"
    jobs = [job(4, "Evaluation gate", "success", skipped_step=smoke)]
    record = ci_record.record_from({**RUN, "conclusion": "success"}, jobs, {})
    assert record["jobs"][0]["failed_steps"] == []
    assert record["jobs"][0]["skipped_steps"] == [smoke]


def test_an_unfinished_run_is_not_recorded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ci_record, "fetch", lambda path: {**RUN, "status": "in_progress"})
    with pytest.raises(ci_record.RecordError, match="not finished"):
        ci_record.record(RUN["id"])


@pytest.mark.parametrize("name", ["../leaky", "Leaky", "", "leaky change"])
def test_a_record_name_is_a_plain_file_name(name: str) -> None:
    with pytest.raises(ci_record.RecordError):
        ci_record.record_path(name)
