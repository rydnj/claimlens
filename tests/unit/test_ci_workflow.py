"""The CI workflow (.github/workflows/ci.yml; docs/plans/phase-7.md section 6).

Every action is pinned to a full commit, with its release in a comment. The token is
read-only, and only the Terraform plan's job may ask GitHub for an OIDC token. The smoke,
which calls OpenAI, runs only when the key is there and never for a fork's pull request.
Secrets reach a step through its own env only, no script prints one, and no script
splices in text that a pull request's author controls.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

import hcl2
import pytest
import yaml

from evals.items import ROOT

WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"
BOOTSTRAP = ROOT / "infra" / "bootstrap" / "main.tf"
VARIABLES = ROOT / "infra" / "variables.tf"
PINNED = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+@[0-9a-f]{40}$")
USES_LINE = re.compile(r"^\s*(?:-\s+)?uses:\s*(\S+)(.*)$")
RELEASE_COMMENT = re.compile(r"^\s+#\s+v\d+(?:\.\d+){0,2}\s*$")
SECRET = re.compile(r"\$\{\{[^}]*(?:secrets\.|github\.token)")
BOUND = re.compile(r"^\$\{\{\s*(?:secrets\.[A-Za-z0-9_]+|github\.token)\s*\}\}$")
UNTRUSTED = re.compile(r"\$\{\{[^}]*github\.(?:event\.|head_ref)")
TRACING = re.compile(r"\bset\s+-[a-z]*x")
PLAN_JOB = "terraform-plan"
SAME_REPOSITORY = "github.event.pull_request.head.repo.full_name == github.repository"
SMOKE_RUN = "results/eval/runs/ci_smoke_agent_gpt-6-luna.json"


@pytest.fixture(scope="module")
def text() -> str:
    return WORKFLOW.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def workflow(text: str) -> dict[str, Any]:
    loaded = yaml.safe_load(text)
    assert isinstance(loaded, dict)
    # YAML 1.1 reads a bare `on` as true; GitHub reads it as the triggers.
    return {"on" if key is True else str(key): value for key, value in loaded.items()}


def jobs(workflow: dict[str, Any]) -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = workflow["jobs"]
    return found


def steps(workflow: dict[str, Any]) -> Iterator[dict[str, Any]]:
    for job in jobs(workflow).values():
        yield from job.get("steps", [])


def scripts(job: dict[str, Any]) -> str:
    return "\n".join(step.get("run", "") for step in job.get("steps", []))


def step_with(job: dict[str, Any], text: str) -> dict[str, Any]:
    """The job's one step whose script, action or name holds `text`."""
    found: list[dict[str, Any]] = [
        step
        for step in job["steps"]
        if text in step.get("run", "") or text in step.get("uses", "") or text in step["name"]
    ]
    assert len(found) == 1, text
    return found[0]


# -- what runs, and when --------------------------------------------------------------------


def test_the_workflow_runs_on_every_push_and_pull_request(workflow: dict[str, Any]) -> None:
    triggers = workflow["on"]
    # Never pull_request_target, which would run a fork's code with this repository's secrets.
    assert set(triggers) == {"push", "pull_request"}
    assert not (triggers["push"] or {}).get("branches")


def test_each_job_runs_what_the_plan_names(workflow: dict[str, Any]) -> None:
    found = jobs(workflow)
    names = {job["name"] for job in found.values()}
    assert {"Checks", "Unit", "Evaluation gate", "Images", "Terraform"} <= names
    checks = scripts(found["checks"])
    for command in (
        "ruff check",
        "ruff format --check",
        "mypy",
        "scripts.render_readme --check",
        "evals check --static",
        "npm ci",
        "npm run lint",
        "npm run typecheck",
        "npm run test",
        "npm run build",
    ):
        assert command in checks
    assert "pytest -m unit" in scripts(found["unit"])
    images = scripts(found["images"])
    for target in ("mcp", "agent", "dev-issuer"):
        assert f"--file docker/python.Dockerfile --target {target} " in images
    assert "--file web/Dockerfile " in images
    assert "--file db/rds/Dockerfile " in images
    terraform = found["terraform"]
    assert "terraform fmt -check -recursive infra" in scripts(terraform)
    validated = [
        step.get("working-directory")
        for step in terraform["steps"]
        if "terraform init -backend=false" in step.get("run", "")
        and "terraform validate" in step.get("run", "")
    ]
    assert validated == ["infra", "infra/bootstrap"]


def test_the_gate_builds_checks_and_tests_the_data_before_it_spends(
    workflow: dict[str, Any],
) -> None:
    job = jobs(workflow)["evaluation"]
    # A leaky change must fail its unit test and the red team both: the gate never
    # waits for the unit tests, which would skip it.
    assert "needs" not in job
    order = [str(step.get("run", "")) + str(step.get("uses", "")) for step in job["steps"]]

    def at(text: str) -> int:
        return next(index for index, step in enumerate(order) if text in step)

    assert "Free the runner's disk" in job["steps"][0]["name"]
    sequence = [
        "scripts.init_env",
        "actions/cache/restore@",
        "datagen generate --run full --full",
        "datagen load --run full",
        "datagen report",
        "evals dataset-check",
        "pytest -m db",
        'pytest -m "integration and not redteam"',
        "pytest -m redteam",
        "llm_spend --init",
        "--part smoke",
        "evals gate",
    ]
    positions = [at(text) for text in sequence]
    assert positions == sorted(positions)
    smoke = step_with(job, "--part smoke")["run"]
    for flag in ("--system agent", "--model gpt-6-luna", "--max-usd 0.05"):
        assert flag in smoke


def test_every_suite_runs_once_the_data_loaded_and_the_smoke_only_if_all_passed(
    workflow: dict[str, Any],
) -> None:
    # By default a failed step skips the rest, so a leak the database suite catches would
    # hide what the red team finds. Each suite runs once the database has loaded, whatever
    # an earlier suite did. The smoke spends, so it still waits for every step before it.
    job = jobs(workflow)["evaluation"]
    assert step_with(job, "datagen load --run full").get("id") == "load"
    for suite in ("pytest -m db", 'pytest -m "integration and not redteam"', "pytest -m redteam"):
        condition = str(step_with(job, suite).get("if", ""))
        assert "!cancelled()" in condition, suite
        assert "steps.load.outcome == 'success'" in condition, suite
    for spends in ("llm_spend --init", "--part smoke"):
        condition = str(step_with(job, spends).get("if", ""))
        # With no status function in its `if`, GitHub adds success(): any failure skips it.
        assert not re.search(r"\b(?:always|cancelled|failure|success)\(\)", condition), spends


def test_the_generated_data_is_cached_by_the_generators_inputs(workflow: dict[str, Any]) -> None:
    job = jobs(workflow)["evaluation"]
    restore = step_with(job, "actions/cache/restore@")
    for name in ("datagen/synthea.lock.json", "datagen/synthea.properties", "datagen/synthea.py"):
        assert name in restore["with"]["key"]
    assert "data/synthea/runs/full" in restore["with"]["path"]
    # Saved as soon as it is made, so a later failure in the job does not lose it.
    save = step_with(job, "actions/cache/save@")
    assert save["with"]["key"] == "${{ steps.synthea.outputs.cache-primary-key }}"
    assert save["if"] == step_with(job, "datagen generate")["if"]


def test_main_keeps_its_passing_smoke_run_as_the_baseline(workflow: dict[str, Any]) -> None:
    job = jobs(workflow)["evaluation"]
    lookup = step_with(job, "smoke-baseline")["run"]
    assert "results/eval/runs/p5_dev_agent_gpt-6-luna.json" in lookup  # until main has one
    kept = [step for step in job["steps"] if step.get("with", {}).get("name") == "smoke-baseline"]
    assert len(kept) == 1
    condition = kept[0]["if"]
    assert "github.ref == 'refs/heads/main'" in condition
    assert "github.event_name == 'push'" in condition
    assert "always()" not in condition  # only a run that passed the gate
    gate = step_with(job, "evals gate")["run"]
    assert SMOKE_RUN in gate
    assert '--baseline "$BASELINE"' in gate


# -- the token and the secrets ----------------------------------------------------------------


def test_every_action_is_pinned_to_a_full_commit_with_its_release(
    workflow: dict[str, Any], text: str
) -> None:
    used = [step["uses"] for step in steps(workflow) if "uses" in step]
    used += [job["uses"] for job in jobs(workflow).values() if "uses" in job]
    assert used
    for action in used:
        assert PINNED.match(action), action
    lines = [found for line in text.splitlines() if (found := USES_LINE.match(line))]
    assert len(lines) == len(used)
    for line in lines:
        assert RELEASE_COMMENT.match(line.group(2)), line.group(0)


def test_the_token_is_read_only_but_for_the_plans_oidc_token(workflow: dict[str, Any]) -> None:
    assert workflow["permissions"] == {"contents": "read"}
    for name, job in jobs(workflow).items():
        granted = job.get("permissions", {})
        assert isinstance(granted, dict), name  # never read-all or write-all
        if name == PLAN_JOB:
            assert granted == {"contents": "read", "id-token": "write"}
        else:
            assert set(granted.values()) <= {"read", "none"}, name
            assert "id-token" not in granted, name


def test_the_plan_runs_only_with_the_role_and_never_for_a_fork(workflow: dict[str, Any]) -> None:
    plan = jobs(workflow)[PLAN_JOB]
    assert "vars.AWS_ROLE_ARN != ''" in plan["if"]
    assert SAME_REPOSITORY in plan["if"]
    login = step_with(plan, "aws-actions/configure-aws-credentials@")["with"]
    assert login["role-to-assume"] == "${{ vars.AWS_ROLE_ARN }}"
    assert not {"aws-access-key-id", "aws-secret-access-key"} & set(login)  # OIDC, no stored key
    planned = step_with(plan, "terraform plan")
    assert planned["working-directory"] == "infra"
    assert "-lock=false" in planned["run"]


def test_the_plan_job_can_succeed_wherever_it_runs(workflow: dict[str, Any]) -> None:
    # A check that is red by design teaches everyone to ignore red. The job runs only where
    # the bootstrap's role trusts the token, inits the backend as the runbook does, and
    # gives every variable that has no default a value (docs/reviews/phase-7-review.md, H1).
    plan = jobs(workflow)[PLAN_JOB]
    trusted = re.findall(r'"repo:rydnj/claimlens:([^"]+)"', BOOTSTRAP.read_text(encoding="utf-8"))
    assert sorted(trusted) == ["pull_request", "ref:refs/heads/main"]
    condition = plan["if"]
    assert "(github.event_name == 'push' && github.ref == 'refs/heads/main')" in condition
    assert f"(github.event_name == 'pull_request' && {SAME_REPOSITORY})" in condition
    assert condition.count("github.event_name") == 2  # no other event
    login = step_with(plan, "aws-actions/configure-aws-credentials@")["with"]
    assert login["mask-aws-account-id"] is True  # the plan prints ARNs, and the log is public
    script = step_with(plan, "terraform plan")["run"]
    assert "-backend-config=backend.hcl" in script
    assert '"-backend-config=bucket=claimlens-tfstate-${account}"' in script
    with VARIABLES.open(encoding="utf-8") as variables:
        declared = hcl2.load(variables)["variable"]
    required = [
        name.strip('"')
        for block in declared
        for name, body in block.items()
        if "default" not in body
    ]
    assert sorted(required) == ["image_tag", "llm_spent_before"]
    for name in required:
        assert f'-var "{name}=' in script, name


def test_the_smoke_runs_only_with_the_key_and_never_for_a_fork(workflow: dict[str, Any]) -> None:
    job = jobs(workflow)["evaluation"]
    guard = job["env"]["SMOKE"]
    assert "secrets.OPENAI_API_KEY != ''" in guard
    assert SAME_REPOSITORY in guard
    guarded = [
        step
        for step in job["steps"]
        if any(
            text in step.get("run", "") + str(step.get("with", {}))
            for text in (
                "smoke-baseline",
                "llm_spend --init",
                "--part smoke",
                "evals gate",
                "smoke-run",
            )
        )
    ]
    assert len(guarded) == 6  # baseline, ledger, smoke, gate and the two uploads
    for step in guarded:
        assert "env.SMOKE == 'true'" in step["if"], step["name"]
    keyed = [step for step in steps(workflow) if "OPENAI_API_KEY" in step.get("env", {})]
    assert keyed == [step_with(job, "--part smoke")]


def test_no_secret_is_spliced_into_a_script_or_printed(workflow: dict[str, Any]) -> None:
    bound: set[str] = set()
    for step in steps(workflow):
        assert not SECRET.search(step.get("run", "")), step["name"]
        for name, value in (step.get("env") or {}).items():
            if SECRET.search(str(value)):
                assert BOUND.match(str(value)), name  # the secret alone, nothing built on it
                bound.add(name)
    # The workflow's and the jobs' env may ask whether a secret is there, never hold one.
    shared = [workflow.get("env") or {}] + [job.get("env") or {} for job in jobs(workflow).values()]
    for env in shared:
        for name, value in env.items():
            assert not BOUND.match(str(value)), name
    assert {"OPENAI_API_KEY", "GH_TOKEN"} <= bound
    printed = re.compile(r"\b(?:echo|printf|cat)\b[^\n]*\$\{?(?:" + "|".join(bound) + r")\b")
    for step in steps(workflow):
        script = step.get("run", "")
        assert not printed.search(script), step["name"]
        assert not TRACING.search(script), step["name"]


def test_no_script_splices_in_text_a_pull_request_controls(workflow: dict[str, Any]) -> None:
    for step in steps(workflow):
        assert not UNTRUSTED.search(step.get("run", "")), step["name"]


def test_checkouts_leave_no_token_behind(workflow: dict[str, Any]) -> None:
    checkouts = [
        step for step in steps(workflow) if step.get("uses", "").startswith("actions/checkout@")
    ]
    assert len(checkouts) == len(jobs(workflow))
    for step in checkouts:
        assert step["with"]["persist-credentials"] is False


def test_a_newer_push_cancels_the_run_it_supersedes(workflow: dict[str, Any]) -> None:
    assert workflow["concurrency"]["cancel-in-progress"] is True
    assert "github.ref" in workflow["concurrency"]["group"]


def test_every_step_is_named(workflow: dict[str, Any]) -> None:
    for job in jobs(workflow).values():
        assert job.get("timeout-minutes"), job["name"]
        for step in job["steps"]:
            assert step.get("name"), step
