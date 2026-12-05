"""Build the four images and push them to ECR, each tagged with the git commit.

    uv run python -m scripts.aws.push_images

The repositories are the stack's (infra/ecr.tf, output `ecr_repository_urls`), so they
must exist first (docs/DEPLOY.md, step 3). The working tree must be clean: the tag says
which commit an image was built from. Tags are immutable, so an image whose tag is
already in its repository is left alone. Images are built for linux/amd64, as the task
definitions ask. ECR's login token goes to docker on stdin, never on a command line.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass

from scripts.aws import common


@dataclass(frozen=True)
class Image:
    dockerfile: str
    context: str
    target: str | None = None


# The contract's images (docs/plans/phase-7.md), in the order they are built.
IMAGES = {
    "web": Image("web/Dockerfile", "web"),
    "agent": Image("docker/python.Dockerfile", ".", "agent"),
    "mcp": Image("docker/python.Dockerfile", ".", "mcp"),
    "loader": Image("db/rds/Dockerfile", "db/rds"),
}
PLATFORM = "linux/amd64"
MISSING_IMAGE = "ImageNotFoundException"


def current_commit() -> str:
    """The checked-out commit. Refuses a tree with uncommitted changes, whose images
    would not match the commit their tag names."""
    if common.run(["git", "status", "--porcelain"]).stdout.strip():
        raise common.CommandError(
            "the working tree has uncommitted changes: commit them first, so that the "
            "images' tag names the code they hold"
        )
    return common.run(["git", "rev-parse", "HEAD"]).stdout.strip()


def already_pushed(url: str, tag: str) -> bool:
    repository = url.split("/", 1)[1]
    done = common.aws(
        "ecr",
        "describe-images",
        "--repository-name",
        repository,
        "--image-ids",
        f"imageTag={tag}",
        check=False,
    )
    if done.returncode == 0:
        return True
    if MISSING_IMAGE in done.stderr:
        return False
    raise common.CommandError(f"aws ecr describe-images failed: {done.stderr.strip()}")


def build_command(image: Image, reference: str) -> list[str]:
    command = ["docker", "build", "--platform", PLATFORM, "--provenance=false"]
    command += ["-f", image.dockerfile]
    if image.target:
        command += ["--target", image.target]
    return [*command, "-t", reference, image.context]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.aws.push_images",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.parse_args(argv)
    try:
        tag = current_commit()
        urls: dict[str, str] = common.terraform_outputs()["ecr_repository_urls"]
        todo = {
            name: f"{urls[name]}:{tag}" for name in IMAGES if not already_pushed(urls[name], tag)
        }
    except common.CommandError as error:
        return common.fail(str(error))
    if not todo:
        print(f"Every image is already pushed with tag {tag}.")
        return 0
    changes = [
        f"build {name} from {IMAGES[name].dockerfile} and push it as {reference}"
        for name, reference in todo.items()
    ]
    if not common.confirm(changes):
        return 1
    registry = next(iter(todo.values())).split("/", 1)[0]
    try:
        token = common.run(["aws", "ecr", "get-login-password", "--region", common.REGION])
        common.run(
            ["docker", "login", "--username", "AWS", "--password-stdin", registry],
            stdin=token.stdout,
        )
        for name, reference in todo.items():
            common.run(build_command(IMAGES[name], reference), stream=True)
            common.run(["docker", "push", reference], stream=True)
    except common.CommandError as error:
        return common.fail(str(error))
    print(f"Pushed with tag {tag}. Terraform takes it as -var image_tag={tag} (docs/DEPLOY.md).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
