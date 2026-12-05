"""The owner's deploy scripts (scripts/aws/), with every command they run faked.

Each script must run the right commands, ask before it changes anything, and never put
a secret on a command line or on the terminal: a secret reaches the AWS CLI in a
temporary file (`--cli-input-json file://...`) that is gone afterwards, and docker on
stdin. The one exception is on purpose: the demo users' passwords are printed once.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.aws import common, demo_users, load_database, push_images, upload_secrets

COMMIT = "0123abcd" * 5
REGISTRY = "123456789012.dkr.ecr.us-east-1.amazonaws.com"
URLS = {name: f"{REGISTRY}/claimlens/{name}" for name in ("web", "agent", "mcp", "loader")}
ECR_TOKEN = "ecr-login-token-that-must-stay-hidden"
OPENAI_KEY = "sk-proj-test-key-that-must-stay-hidden-0000"
FINGERPRINT_KEY = "ab" * 32
POOL = "us-east-1_TESTPOOL"
TASK_ARN = "arn:aws:ecs:us-east-1:123456789012:task/claimlens/0f1e2d3c4b5a"
LOADER_TASK = {
    "cluster": "claimlens",
    "task_definition": "arn:aws:ecs:us-east-1:123456789012:task-definition/claimlens-loader:3",
    "launch_type": "FARGATE",
    "network_configuration": {
        "awsvpcConfiguration": {
            "subnets": ["subnet-a", "subnet-b"],
            "securityGroups": ["sg-loader"],
            "assignPublicIp": "ENABLED",
        }
    },
}
OUTPUTS: dict[str, Any] = {
    "app_url": "https://d111111abcdef8.cloudfront.net",
    "ecr_repository_urls": URLS,
    "ecs_cluster": "claimlens",
    "loader_run_task": LOADER_TASK,
    "log_groups": {"loader": "/claimlens/loader"},
    "cognito_user_pool_id": POOL,
    "dump_bucket": "claimlens-dump-test",
    "dump_key": "claimlens.dump",
}
NOT_FOUND = 254


@dataclass
class Call:
    args: list[str]
    stdin: str | None
    files: dict[str, str]
    captured: bool


@dataclass
class Reply:
    code: int = 0
    out: str = ""
    err: str = ""


@dataclass
class FakeShell:
    """Stands in for subprocess in scripts.aws.common: records each command, with the
    contents of any file:// argument as it was when the command ran, and answers it
    with the reply of the longest matching prefix (a list is answered in turn)."""

    replies: dict[tuple[str, ...], Reply | list[Reply]] = field(default_factory=dict)
    calls: list[Call] = field(default_factory=list)

    def reply(self, *prefix: str, code: int = 0, out: str = "", err: str = "") -> None:
        self.replies[prefix] = Reply(code, out, err)

    def replies_in_turn(self, *prefix: str, replies: list[Reply]) -> None:
        self.replies[prefix] = list(replies)

    def run(self, args: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        args = [str(arg) for arg in args]
        files = {
            arg: Path(arg.removeprefix("file://")).read_text(encoding="utf-8")
            for arg in args
            if arg.startswith("file://")
        }
        self.calls.append(
            Call(args, options.get("input"), files, bool(options.get("capture_output")))
        )
        for prefix in sorted(self.replies, key=len, reverse=True):
            if tuple(args[: len(prefix)]) == prefix:
                found = self.replies[prefix]
                if isinstance(found, list):
                    reply = found.pop(0) if len(found) > 1 else found[0]
                else:
                    reply = found
                return subprocess.CompletedProcess(args, reply.code, reply.out, reply.err)
        return subprocess.CompletedProcess(args, 0, "", "")

    def commands(self, *prefix: str) -> list[list[str]]:
        return [call.args for call in self.calls if tuple(call.args[: len(prefix)]) == prefix]

    def file_inputs(self) -> list[dict[str, Any]]:
        return [json.loads(text) for call in self.calls for text in call.files.values()]


@pytest.fixture
def shell(monkeypatch: pytest.MonkeyPatch) -> FakeShell:
    fake = FakeShell()
    monkeypatch.setattr(common, "subprocess", SimpleNamespace(run=fake.run))
    fake.reply(
        "terraform",
        "-chdir=infra",
        "output",
        out=json.dumps({name: {"value": value} for name, value in OUTPUTS.items()}),
    )
    return fake


def answer(monkeypatch: pytest.MonkeyPatch, text: str) -> list[str]:
    """Answer every question with `text`; returns the questions asked."""
    asked: list[str] = []

    def fake_input(prompt: str = "") -> str:
        asked.append(prompt)
        return text

    monkeypatch.setattr("builtins.input", fake_input)
    return asked


def assert_hidden(shell: FakeShell, captured: pytest.CaptureFixture[str], *secrets: str) -> None:
    """No secret on any command line or on the terminal."""
    printed = captured.readouterr()
    for secret in secrets:
        for call in shell.calls:
            assert not any(secret in arg for arg in call.args), call.args
        assert secret not in printed.out
        assert secret not in printed.err


def assert_files_removed(shell: FakeShell) -> None:
    for call in shell.calls:
        for argument in call.files:
            assert not Path(argument.removeprefix("file://")).exists(), argument


# push_images


@pytest.fixture
def clean_tree(shell: FakeShell) -> FakeShell:
    shell.reply("git", "status", out="")
    shell.reply("git", "rev-parse", out=COMMIT + "\n")
    shell.reply("aws", "ecr", "describe-images", code=NOT_FOUND, err="ImageNotFoundException")
    shell.reply("aws", "ecr", "get-login-password", out=ECR_TOKEN + "\n")
    return shell


def test_push_images_builds_and_pushes_each_image_tagged_with_the_commit(
    clean_tree: FakeShell, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    asked = answer(monkeypatch, "y")
    assert push_images.main([]) == 0
    assert len(asked) == 1
    platform = ["--platform", "linux/amd64", "--provenance=false"]
    assert clean_tree.commands("docker", "build") == [
        [
            "docker",
            "build",
            *platform,
            "-f",
            "web/Dockerfile",
            "-t",
            f"{URLS['web']}:{COMMIT}",
            "web",
        ],
        [
            "docker",
            "build",
            *platform,
            "-f",
            "docker/python.Dockerfile",
            "--target",
            "agent",
            "-t",
            f"{URLS['agent']}:{COMMIT}",
            ".",
        ],
        [
            "docker",
            "build",
            *platform,
            "-f",
            "docker/python.Dockerfile",
            "--target",
            "mcp",
            "-t",
            f"{URLS['mcp']}:{COMMIT}",
            ".",
        ],
        [
            "docker",
            "build",
            *platform,
            "-f",
            "db/rds/Dockerfile",
            "-t",
            f"{URLS['loader']}:{COMMIT}",
            "db/rds",
        ],
    ]
    assert clean_tree.commands("docker", "push") == [
        ["docker", "push", f"{URLS[name]}:{COMMIT}"] for name in ("web", "agent", "mcp", "loader")
    ]
    # ECR's token goes to docker on stdin, never on a command line or the terminal.
    (login,) = [call for call in clean_tree.calls if call.args[:2] == ["docker", "login"]]
    assert login.args == ["docker", "login", "--username", "AWS", "--password-stdin", REGISTRY]
    assert login.stdin is not None
    assert login.stdin.strip() == ECR_TOKEN
    assert_hidden(clean_tree, capsys, ECR_TOKEN)


def test_push_images_refuses_a_tree_with_uncommitted_changes(
    shell: FakeShell, monkeypatch: pytest.MonkeyPatch
) -> None:
    shell.reply("git", "status", out=" M infra/main.tf\n")
    shell.reply("git", "rev-parse", out=COMMIT + "\n")
    answer(monkeypatch, "y")
    assert push_images.main([]) != 0
    assert shell.commands("docker") == []
    assert shell.commands("aws") == []


def test_push_images_leaves_a_tag_that_is_already_pushed(
    clean_tree: FakeShell, monkeypatch: pytest.MonkeyPatch
) -> None:
    clean_tree.reply(
        "aws", "ecr", "describe-images", "--repository-name", "claimlens/web", out="{}"
    )
    answer(monkeypatch, "y")
    assert push_images.main([]) == 0
    built = [command[-2] for command in clean_tree.commands("docker", "build")]
    assert built == [f"{URLS[name]}:{COMMIT}" for name in ("agent", "mcp", "loader")]


def test_push_images_changes_nothing_without_a_yes(
    clean_tree: FakeShell, monkeypatch: pytest.MonkeyPatch
) -> None:
    answer(monkeypatch, "n")
    assert push_images.main([]) != 0
    assert clean_tree.commands("docker") == []
    assert clean_tree.commands("aws", "ecr", "get-login-password") == []


# upload_secrets


@pytest.fixture
def env_file(tmp_path: Path) -> Path:
    path = tmp_path / ".env"
    path.write_text(
        f"OPENAI_API_KEY={OPENAI_KEY}\nCL_FINGERPRINT_KEY={FINGERPRINT_KEY}\n"
        "CL_SALES_PASSWORD=not-for-the-cloud\n",
        encoding="utf-8",
    )
    return path


def test_upload_secrets_sends_each_value_in_a_file_never_on_a_command_line(
    shell: FakeShell,
    env_file: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    shell.reply("aws", "secretsmanager", "describe-secret", out='{"Name": "x"}')
    asked = answer(monkeypatch, "y")
    assert upload_secrets.main(["--env-file", str(env_file)]) == 0
    assert len(asked) == 1
    puts = shell.commands("aws", "secretsmanager", "put-secret-value")
    assert len(puts) == 3
    for command in puts:
        assert command[3] == "--cli-input-json"
        assert command[4].startswith("file://")
    sent = {payload["SecretId"]: payload["SecretString"] for payload in shell.file_inputs()}
    assert set(sent) == {"claimlens/openai", "claimlens/fingerprint", "claimlens/session"}
    assert sent["claimlens/openai"] == OPENAI_KEY
    assert sent["claimlens/fingerprint"] == FINGERPRINT_KEY
    assert re.fullmatch(r"[0-9a-f]{64}", sent["claimlens/session"])
    assert_hidden(shell, capsys, OPENAI_KEY, FINGERPRINT_KEY, sent["claimlens/session"])
    assert_files_removed(shell)
    assert "not-for-the-cloud" not in json.dumps(shell.file_inputs())


def test_upload_secrets_keeps_a_session_secret_that_exists(
    shell: FakeShell, env_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shell.reply("aws", "secretsmanager", "describe-secret", out='{"Name": "x"}')
    shell.reply(
        "aws",
        "secretsmanager",
        "describe-secret",
        "--secret-id",
        "claimlens/session",
        out='{"VersionIdsToStages": {"v1": ["AWSCURRENT"]}}',
    )
    answer(monkeypatch, "y")
    assert upload_secrets.main(["--env-file", str(env_file)]) == 0
    sent = {payload["SecretId"] for payload in shell.file_inputs()}
    assert sent == {"claimlens/openai", "claimlens/fingerprint"}
    shell.calls.clear()
    assert upload_secrets.main(["--env-file", str(env_file), "--rotate-session"]) == 0
    assert "claimlens/session" in {payload["SecretId"] for payload in shell.file_inputs()}


def test_upload_secrets_names_a_missing_or_malformed_key_but_never_a_value(
    shell: FakeShell,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    answer(monkeypatch, "y")
    missing = tmp_path / "missing.env"
    missing.write_text(f"CL_FINGERPRINT_KEY={FINGERPRINT_KEY}\n", encoding="utf-8")
    assert upload_secrets.main(["--env-file", str(missing)]) != 0
    first = capsys.readouterr()
    assert "OPENAI_API_KEY" in first.err
    malformed = tmp_path / "malformed.env"
    malformed.write_text(
        f"OPENAI_API_KEY={OPENAI_KEY}\nCL_FINGERPRINT_KEY=not-hex-{OPENAI_KEY}\n",
        encoding="utf-8",
    )
    assert upload_secrets.main(["--env-file", str(malformed)]) != 0
    second = capsys.readouterr()
    assert "CL_FINGERPRINT_KEY" in second.err
    for printed in (first, second):
        for value in (OPENAI_KEY, FINGERPRINT_KEY):
            assert value not in printed.out + printed.err
    assert shell.commands("aws", "secretsmanager", "put-secret-value") == []
    assert_hidden(shell, capsys, OPENAI_KEY, FINGERPRINT_KEY)


def test_upload_secrets_changes_nothing_without_a_yes(
    shell: FakeShell, env_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shell.reply("aws", "secretsmanager", "describe-secret", out='{"Name": "x"}')
    answer(monkeypatch, "n")
    assert upload_secrets.main(["--env-file", str(env_file)]) != 0
    assert shell.commands("aws", "secretsmanager", "put-secret-value") == []


# load_database


@pytest.fixture
def dump(tmp_path: Path) -> Path:
    path = tmp_path / "claimlens.dump"
    path.write_bytes(b"PGDMP fake dump")
    return path


@pytest.fixture
def loader(shell: FakeShell, monkeypatch: pytest.MonkeyPatch) -> FakeShell:
    # Poll at once, and give up after a second rather than an hour.
    monkeypatch.setattr(load_database, "POLL_S", 0)
    monkeypatch.setattr(load_database, "TIMEOUT_S", 1)
    shell.reply(
        "aws", "ecs", "run-task", out=json.dumps({"tasks": [{"taskArn": TASK_ARN}], "failures": []})
    )
    return shell


def stopped(exit_code: int) -> Reply:
    task = {"lastStatus": "STOPPED", "stoppedReason": "Essential container in task exited"}
    task["containers"] = [{"name": "loader", "exitCode": exit_code}]  # type: ignore[assignment]
    return Reply(out=json.dumps({"tasks": [task]}))


def test_load_database_uploads_the_dump_runs_the_loader_and_waits(
    loader: FakeShell, dump: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    running = Reply(out=json.dumps({"tasks": [{"lastStatus": "RUNNING"}]}))
    loader.replies_in_turn("aws", "ecs", "describe-tasks", replies=[running, stopped(0)])
    asked = answer(monkeypatch, "y")
    assert load_database.main(["--dump", str(dump)]) == 0
    assert len(asked) == 1
    assert loader.commands("aws", "s3") == [
        [
            "aws",
            "s3",
            "cp",
            str(dump),
            "s3://claimlens-dump-test/claimlens.dump",
            "--only-show-errors",
            "--region",
            "us-east-1",
        ]
    ]
    (run_task,) = loader.commands("aws", "ecs", "run-task")
    network = run_task[run_task.index("--network-configuration") + 1]
    assert json.loads(network) == LOADER_TASK["network_configuration"]
    assert run_task[:9] == [
        "aws",
        "ecs",
        "run-task",
        "--cluster",
        "claimlens",
        "--task-definition",
        LOADER_TASK["task_definition"],
        "--launch-type",
        "FARGATE",
    ]
    polls = loader.commands("aws", "ecs", "describe-tasks")
    assert len(polls) == 2
    assert polls[0][3:7] == ["--cluster", "claimlens", "--tasks", TASK_ARN]


def test_load_database_reports_a_loader_that_failed_and_where_its_log_is(
    loader: FakeShell,
    dump: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    loader.replies_in_turn("aws", "ecs", "describe-tasks", replies=[stopped(1)])
    answer(monkeypatch, "y")
    assert load_database.main(["--dump", str(dump)]) != 0
    printed = capsys.readouterr()
    assert "/claimlens/loader" in printed.out + printed.err
    assert "loader/loader/0f1e2d3c4b5a" in printed.out + printed.err


LOADER_REPORT = {"ok": True, "problems": [], "hardening_held": {"set_config": False}}


def loader_log(report: dict[str, Any]) -> Reply:
    lines = ["loader: 6/7 the superuser-only revokes were tried", json.dumps(report), "done"]
    return Reply(out=json.dumps({"events": [{"message": line} for line in lines]}))


@pytest.mark.parametrize("exit_code", [0, 1])
def test_load_database_keeps_the_loaders_report_whatever_it_found(
    loader: FakeShell, dump: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exit_code: int
) -> None:
    report = {**LOADER_REPORT, "ok": exit_code == 0}
    loader.replies_in_turn("aws", "ecs", "describe-tasks", replies=[stopped(exit_code)])
    loader.replies["aws", "logs", "get-log-events"] = loader_log(report)
    kept_at = tmp_path / "rds_load.json"
    monkeypatch.setattr(load_database, "REPORT", kept_at)
    answer(monkeypatch, "y")
    assert (load_database.main(["--dump", str(dump)]) == 0) is (exit_code == 0)
    (fetch,) = loader.commands("aws", "logs", "get-log-events")
    assert fetch[fetch.index("--log-group-name") + 1] == "/claimlens/loader"
    assert fetch[fetch.index("--log-stream-name") + 1] == "loader/loader/0f1e2d3c4b5a"
    kept = json.loads(kept_at.read_text(encoding="utf-8"))
    assert kept["report"] == report
    assert kept["loader_exit_code"] == exit_code
    # Neither the account nor the task is named in a file meant for the repository.
    assert "123456789012" not in kept_at.read_text(encoding="utf-8")
    assert "0f1e2d3c4b5a" not in kept_at.read_text(encoding="utf-8")


def test_load_database_without_a_report_in_the_log_writes_none(
    loader: FakeShell, dump: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loader.replies_in_turn("aws", "ecs", "describe-tasks", replies=[stopped(0)])
    monkeypatch.setattr(load_database, "REPORT", tmp_path / "rds_load.json")
    answer(monkeypatch, "y")
    assert load_database.main(["--dump", str(dump)]) == 0
    assert not (tmp_path / "rds_load.json").exists()


def test_load_database_needs_the_dump_and_a_yes(
    loader: FakeShell, dump: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    answer(monkeypatch, "y")
    assert load_database.main(["--dump", str(tmp_path / "absent.dump")]) != 0
    answer(monkeypatch, "n")
    assert load_database.main(["--dump", str(dump)]) != 0
    assert loader.commands("aws") == []


# demo_users


@pytest.fixture
def cognito(shell: FakeShell) -> FakeShell:
    shell.reply("aws", "cognito-idp", "admin-get-user", code=NOT_FOUND, err="UserNotFoundException")
    return shell


def printed_passwords(text: str) -> dict[str, str]:
    return dict(re.findall(r"^\s*(demo-\w+)\s+(\S+)\s*$", text, flags=re.MULTILINE))


def test_demo_users_get_random_passwords_printed_once_and_never_on_a_command_line(
    cognito: FakeShell, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    asked = answer(monkeypatch, "y")
    assert demo_users.main([]) == 0
    assert len(asked) == 1
    out = capsys.readouterr().out
    roles = ("sales", "supervisor", "analyst")
    assert cognito.commands("aws", "cognito-idp", "admin-create-user") == [
        [
            "aws",
            "cognito-idp",
            "admin-create-user",
            "--user-pool-id",
            POOL,
            "--username",
            f"demo-{role}",
            "--message-action",
            "SUPPRESS",
            "--region",
            "us-east-1",
            "--output",
            "json",
        ]
        for role in roles
    ]
    assert cognito.commands("aws", "cognito-idp", "admin-add-user-to-group") == [
        [
            "aws",
            "cognito-idp",
            "admin-add-user-to-group",
            "--user-pool-id",
            POOL,
            "--username",
            f"demo-{role}",
            "--group-name",
            role,
            "--region",
            "us-east-1",
            "--output",
            "json",
        ]
        for role in roles
    ]
    payloads = cognito.file_inputs()
    assert [payload["Username"] for payload in payloads] == [f"demo-{role}" for role in roles]
    passwords = [payload["Password"] for payload in payloads]
    assert len(set(passwords)) == len(roles)
    for payload, password in zip(payloads, passwords, strict=True):
        assert payload["UserPoolId"] == POOL
        assert payload["Permanent"] is True
        assert len(password) >= 16
        assert re.search(r"[a-z]", password)
        assert re.search(r"[A-Z]", password)
        assert re.search(r"\d", password)
        # Printed once, to this terminal, and nowhere else.
        assert out.count(password) == 1
        for call in cognito.calls:
            assert not any(password in arg for arg in call.args)
    assert printed_passwords(out) == {
        f"demo-{role}": password for role, password in zip(roles, passwords, strict=True)
    }
    assert_files_removed(cognito)


def test_demo_users_that_exist_get_new_passwords_and_stay_in_their_groups(
    shell: FakeShell, monkeypatch: pytest.MonkeyPatch
) -> None:
    shell.reply("aws", "cognito-idp", "admin-get-user", out='{"Username": "demo"}')
    answer(monkeypatch, "y")
    assert demo_users.main([]) == 0
    assert shell.commands("aws", "cognito-idp", "admin-create-user") == []
    assert len(shell.file_inputs()) == 3
    assert len(shell.commands("aws", "cognito-idp", "admin-add-user-to-group")) == 3


def test_demo_users_changes_nothing_without_a_yes(
    cognito: FakeShell, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    answer(monkeypatch, "n")
    assert demo_users.main([]) != 0
    for action in ("admin-create-user", "admin-set-user-password", "admin-add-user-to-group"):
        assert cognito.commands("aws", "cognito-idp", action) == []
    assert printed_passwords(capsys.readouterr().out) == {}


def test_demo_users_recreate_gives_one_role_a_new_subject(
    shell: FakeShell, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Everyone who signs in as demo-analyst is one subject, and a lockout lasts until an
    # administrator clears it, which nothing deployed can do (docs/reviews/phase-7-review.md,
    # M1). A user made again has a new `sub`: no lock and fresh limits, with the old
    # subject's events still in the audit log.
    shell.reply("aws", "cognito-idp", "admin-get-user", out='{"Username": "demo"}')
    answer(monkeypatch, "y")
    assert demo_users.main(["--recreate", "analyst"]) == 0
    out = capsys.readouterr().out
    assert "delete demo-analyst" in out  # the yes is asked for the deletion by name
    assert shell.commands("aws", "cognito-idp", "admin-delete-user") == [
        [
            "aws",
            "cognito-idp",
            "admin-delete-user",
            "--user-pool-id",
            POOL,
            "--username",
            "demo-analyst",
            "--region",
            "us-east-1",
            "--output",
            "json",
        ]
    ]
    changed = [call.args[2] for call in shell.calls if call.args[:2] == ["aws", "cognito-idp"]]
    assert changed.index("admin-delete-user") < changed.index("admin-create-user")
    # Only that role changes: the other demo users keep their passwords.
    assert [payload["Username"] for payload in shell.file_inputs()] == ["demo-analyst"]
    assert set(printed_passwords(out)) == {"demo-analyst"}


def test_demo_users_recreate_changes_nothing_without_a_yes(
    shell: FakeShell, monkeypatch: pytest.MonkeyPatch
) -> None:
    shell.reply("aws", "cognito-idp", "admin-get-user", out='{"Username": "demo"}')
    answer(monkeypatch, "n")
    assert demo_users.main(["--recreate", "sales"]) != 0
    for action in ("admin-delete-user", "admin-create-user", "admin-set-user-password"):
        assert shell.commands("aws", "cognito-idp", action) == []


def test_no_script_reads_the_real_env_file_in_these_tests() -> None:
    # The upload script's default is the repository's .env; every test above passes its own.
    assert upload_secrets.DEFAULT_ENV.name == ".env"
    assert upload_secrets.DEFAULT_ENV.parent == common.ROOT


def _iter_scripts() -> Iterator[Path]:
    yield from sorted((common.ROOT / "scripts" / "aws").glob("*.py"))


def test_the_scripts_use_the_standard_library_only() -> None:
    allowed = {"scripts"}
    for path in _iter_scripts():
        for line in path.read_text(encoding="utf-8").splitlines():
            match = re.match(r"^(?:from|import) (\w+)", line)
            if match and match.group(1) not in allowed:
                module = match.group(1)
                assert module == "__future__" or module in __import__("sys").stdlib_module_names, (
                    path.name,
                    module,
                )
