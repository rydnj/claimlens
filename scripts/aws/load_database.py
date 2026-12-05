"""Upload the database dump, run the loader once, and wait for it (docs/DEPLOY.md, step 5).

    uv run python -m scripts.aws.load_database [--dump PATH]

The dump is the locally built database without its raw schema, made by db/rds/
(docs/plans/phase-7.md, section 5) at data/rds/claimlens.dump. It goes to the stack's
private bucket, and the loader task then creates the login roles, with passwords it
generates straight into Secrets Manager, restores the dump and sets the roles up. This
script waits until the task stops, then reports its exit code and where its log is.
Run it with the services off (step 4): the loader resets the roles they log in as.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import time
from pathlib import Path
from typing import Any

from scripts.aws import common

DEFAULT_DUMP = common.ROOT / "data" / "rds" / "claimlens.dump"
STARTED_BY = "claimlens-loader"
CONTAINER = "loader"
POLL_S = 10
TIMEOUT_S = 60 * 60
MIB = 1024 * 1024


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(MIB), b""):
            digest.update(block)
    return digest.hexdigest()


def start_loader(task: dict[str, Any]) -> str:
    """Run the loader's task definition once; returns the task's ARN."""
    answer = common.aws_json(
        "ecs",
        "run-task",
        "--cluster",
        task["cluster"],
        "--task-definition",
        task["task_definition"],
        "--launch-type",
        task["launch_type"],
        "--count",
        "1",
        "--started-by",
        STARTED_BY,
        "--network-configuration",
        json.dumps(task["network_configuration"]),
    )
    tasks = (answer or {}).get("tasks") or []
    failures = (answer or {}).get("failures") or []
    if failures or not tasks:
        raise common.CommandError(f"the loader did not start: {json.dumps(failures)}")
    arn: str = tasks[0]["taskArn"]
    return arn


def wait_until_stopped(cluster: str, task_arn: str) -> dict[str, Any]:
    """Poll the task until it stops, printing each change of status."""
    deadline = time.monotonic() + TIMEOUT_S
    status = ""
    while True:
        answer = common.aws_json("ecs", "describe-tasks", "--cluster", cluster, "--tasks", task_arn)
        task: dict[str, Any] = ((answer or {}).get("tasks") or [{}])[0]
        if task.get("lastStatus", "") != status:
            status = task.get("lastStatus", "")
            print(f"  loader: {status}")
        if status == "STOPPED":
            return task
        if time.monotonic() > deadline:
            raise common.CommandError("the loader is still running after an hour: see its log")
        time.sleep(POLL_S)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.aws.load_database",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--dump", type=Path, default=DEFAULT_DUMP, help="the dump to load")
    args = parser.parse_args(argv)
    dump: Path = args.dump
    if not dump.is_file():
        return common.fail(f"no dump at {dump}: make it with db/rds first")
    try:
        outputs = common.terraform_outputs()
    except common.CommandError as error:
        return common.fail(str(error))
    task = outputs["loader_run_task"]
    target = f"s3://{outputs['dump_bucket']}/{outputs['dump_key']}"
    log_group = outputs["log_groups"][CONTAINER]
    size = dump.stat().st_size
    changes = [
        f"upload {dump.name} ({size:,} bytes, sha256 {sha256(dump)}) to {target}, "
        "replacing any dump there",
        f"run the loader once on cluster {task['cluster']}: it sets new passwords for the "
        "database's login roles in Secrets Manager and restores the dump",
    ]
    if not common.confirm(changes):
        return 1
    try:
        print(f"Uploading {dump.name} ...")
        common.run(
            ["aws", "s3", "cp", str(dump), target, "--only-show-errors", "--region", common.REGION],
            stream=True,
        )
        task_arn = start_loader(task)
        print(f"Started {task_arn}; waiting for it to finish.")
        stopped = wait_until_stopped(task["cluster"], task_arn)
    except common.CommandError as error:
        return common.fail(str(error))
    task_id = task_arn.rsplit("/", 1)[-1]
    where = f"log group {log_group}, stream {CONTAINER}/{CONTAINER}/{task_id}"
    containers = stopped.get("containers") or []
    code = next((c.get("exitCode") for c in containers if c.get("name") == CONTAINER), None)
    if code != 0:
        reason = stopped.get("stoppedReason", "no reason given")
        return common.fail(f"The loader failed (exit code {code}: {reason}). Its log: {where}")
    print(f"The loader finished. Its log: {where}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
