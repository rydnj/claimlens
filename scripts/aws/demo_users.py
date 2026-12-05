"""Create the demo users, one per role, with new random passwords printed once
(docs/DEPLOY.md, step 7).

    uv run python -m scripts.aws.demo_users
    uv run python -m scripts.aws.demo_users --recreate analyst

The users are demo-sales, demo-supervisor and demo-analyst, each in its role's group
(infra/cognito.tf). Each gets a new random password, set as permanent, so the first
login asks for no change. The passwords are printed once, at the end, to this terminal,
and kept nowhere else: not in Terraform, not on disk. Running it again gives every demo
user a new password. Cognito sends no invitation: the users have no email address.

Everyone who signs in as one demo user is one subject to the policy, so a lockout or a
used-up limit stops that role for all of them, and nothing deployed can clear a lock.
`--recreate ROLE` deletes that role's user and makes it again: a new subject, with no
lock and fresh limits, while the old subject's events stay in the audit log.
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


def delete(pool: str, role: str) -> None:
    common.aws(
        "cognito-idp", "admin-delete-user", "--user-pool-id", pool, "--username", f"demo-{role}"
    )


def change_for(role: str, *, found: bool, recreate: bool) -> str:
    if recreate and found:
        return (
            f"delete demo-{role} and create it again, with a new password: a new subject, "
            "with no lock and fresh limits; the old subject's events stay in the audit log"
        )
    if found:
        return f"give demo-{role} a new password; the old one stops working"
    return f"create demo-{role} in the {role} group, with a new password"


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
    parser.add_argument(
        "--recreate",
        action="append",
        choices=ROLES,
        metavar="ROLE",
        help="delete this role's demo user and make it again: a new subject, with no lock "
        "and fresh limits (docs/DEPLOY.md, step 7); the other users are left alone",
    )
    args = parser.parse_args(argv)
    recreate = bool(args.recreate)
    roles = tuple(role for role in ROLES if role in args.recreate) if recreate else ROLES
    try:
        outputs = common.terraform_outputs()
        pool: str = outputs["cognito_user_pool_id"]
        found = {role: exists(pool, f"demo-{role}") for role in roles}
    except common.CommandError as error:
        return common.fail(str(error))
    changes = [change_for(role, found=found[role], recreate=recreate) for role in roles]
    if not common.confirm(changes):
        return 1
    passwords: dict[str, str] = {}
    try:
        for role in roles:
            if recreate and found[role]:
                delete(pool, role)
            passwords[f"demo-{role}"] = set_up(pool, role, create=recreate or not found[role])
    except common.CommandError as error:
        show(passwords)
        return common.fail(str(error))
    show(passwords)
    print(f"\nLog in at {outputs['app_url']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
