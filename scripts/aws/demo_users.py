"""Create the demo users, one per role, with new random passwords printed once
(docs/DEPLOY.md, step 7).

    uv run python -m scripts.aws.demo_users

The users are demo-sales, demo-supervisor and demo-analyst, each in its role's group
(infra/cognito.tf). Each gets a new random password, set as permanent, so the first
login asks for no change. The passwords are printed once, at the end, to this terminal,
and kept nowhere else: not in Terraform, not on disk. Running it again gives every demo
user a new password. Cognito sends no invitation: the users have no email address.
"""

from __future__ import annotations

import argparse
import secrets
import string

from scripts.aws import common

ROLES = ("sales", "supervisor", "analyst")
# Cognito's policy (cognito.tf): at least 16 characters, with a lower-case letter, an
# upper-case letter and a digit.
PASSWORD_LENGTH = 20
ALPHABET = string.ascii_letters + string.digits
MISSING_USER = "UserNotFoundException"


def new_password() -> str:
    while True:
        password = "".join(secrets.choice(ALPHABET) for _ in range(PASSWORD_LENGTH))
        kinds = (str.islower, str.isupper, str.isdigit)
        if all(any(kind(character) for character in password) for kind in kinds):
            return password


def exists(pool: str, username: str) -> bool:
    done = common.aws(
        "cognito-idp", "admin-get-user", "--user-pool-id", pool, "--username", username, check=False
    )
    if done.returncode == 0:
        return True
    if MISSING_USER in done.stderr:
        return False
    raise common.CommandError(f"aws cognito-idp admin-get-user failed: {done.stderr.strip()}")


def set_up(pool: str, role: str, *, create: bool) -> str:
    """Create the role's demo user if need be, give it a new password and put it in its
    group; returns the password."""
    username = f"demo-{role}"
    if create:
        common.aws(
            "cognito-idp",
            "admin-create-user",
            "--user-pool-id",
            pool,
            "--username",
            username,
            "--message-action",
            "SUPPRESS",
        )
    password = new_password()
    payload = {"UserPoolId": pool, "Username": username, "Password": password, "Permanent": True}
    with common.secret_input(payload) as source:
        common.aws("cognito-idp", "admin-set-user-password", "--cli-input-json", source)
    common.aws(
        "cognito-idp",
        "admin-add-user-to-group",
        "--user-pool-id",
        pool,
        "--username",
        username,
        "--group-name",
        role,
    )
    return password


def show(passwords: dict[str, str]) -> None:
    if passwords:
        print("\nThe demo logins, shown this once:")
        for username, password in passwords.items():
            print(f"  {username:<16} {password}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.aws.demo_users",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.parse_args(argv)
    try:
        outputs = common.terraform_outputs()
        pool: str = outputs["cognito_user_pool_id"]
        found = {role: exists(pool, f"demo-{role}") for role in ROLES}
    except common.CommandError as error:
        return common.fail(str(error))
    changes = [
        f"give demo-{role} a new password; the old one stops working"
        if found[role]
        else f"create demo-{role} in the {role} group, with a new password"
        for role in ROLES
    ]
    if not common.confirm(changes):
        return 1
    passwords: dict[str, str] = {}
    try:
        for role in ROLES:
            passwords[f"demo-{role}"] = set_up(pool, role, create=not found[role])
    except common.CommandError as error:
        show(passwords)
        return common.fail(str(error))
    show(passwords)
    print(f"\nLog in at {outputs['app_url']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
