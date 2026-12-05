"""What the deploy scripts share: running a command, asking before a change, reading
Terraform's outputs, and handing a secret to the AWS CLI in a file.

Commands run from the repository's root with the caller's environment, so the AWS CLI
uses the owner's SSO profile (AWS_PROFILE, docs/DEPLOY.md step 1). Every AWS call names
the region, us-east-1, as the stack does.
"""

from __future__ import annotations

import contextlib
import json
import subprocess
import sys
import tempfile
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

from scripts.private_files import restrict_to_owner, write_private

ROOT = Path(__file__).resolve().parents[2]
REGION = "us-east-1"
ERROR_TAIL = 800  # characters of a failed command's error output to show


class CommandError(RuntimeError):
    """A command failed. The message names the command and quotes its error output, which
    holds no secret: none is ever passed on a command line."""


def run(
    args: Sequence[str], *, stdin: str | None = None, stream: bool = False, check: bool = True
) -> subprocess.CompletedProcess[str]:
    """Run `args` (no shell). With `stream`, its output goes straight to the terminal, as
    for a docker build; otherwise it is captured and returned."""
    done = subprocess.run(  # noqa: S603 - fixed programs; the arguments are built here
        list(args),
        input=stdin,
        capture_output=not stream,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        cwd=ROOT,
    )
    if check and done.returncode != 0:
        detail = (done.stderr or "").strip()[-ERROR_TAIL:]
        raise CommandError(f"{' '.join(args[:3])} ... failed ({done.returncode}): {detail}")
    return done


def aws(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    """An AWS CLI call in the stack's region, with JSON output."""
    return run(["aws", *args, "--region", REGION, "--output", "json"], check=check)


def aws_json(*args: str) -> Any:
    """An AWS CLI call's JSON answer (None when it prints nothing)."""
    out = aws(*args).stdout.strip()
    return json.loads(out) if out else None


def terraform_outputs() -> dict[str, Any]:
    """The stack's outputs (infra/outputs.tf), by name."""
    found = json.loads(run(["terraform", "-chdir=infra", "output", "-json"]).stdout or "{}")
    if not found:
        raise CommandError("terraform has no outputs: apply the stack first (docs/DEPLOY.md)")
    return {name: entry["value"] for name, entry in found.items()}


def confirm(changes: Sequence[str]) -> bool:
    """Print what will change, then ask; only y or yes goes ahead."""
    print("This will:")
    for change in changes:
        print(f"  - {change}")
    try:
        reply = input("Go ahead? [y/N] ")
    except EOFError:
        reply = ""
    if reply.strip().lower() in {"y", "yes"}:
        return True
    print("Nothing changed.")
    return False


@contextlib.contextmanager
def secret_input(payload: dict[str, Any]) -> Iterator[str]:
    """`payload` as JSON in a temporary file only its owner can open, as the AWS CLI's
    `--cli-input-json file://...` argument; the file is gone when the block ends."""
    with tempfile.TemporaryDirectory(prefix="claimlens-") as folder:
        directory = Path(folder)
        restrict_to_owner(directory)
        path = directory / "input.json"
        write_private(path, json.dumps(payload).encode("utf-8"))
        try:
            # The AWS CLI strips file:// and opens the rest as a path, so no file URI.
            yield f"file://{path}"
        finally:
            path.unlink(missing_ok=True)


def fail(message: str) -> int:
    """Report `message` on stderr; the exit status for a refusal."""
    print(message, file=sys.stderr)
    return 2
