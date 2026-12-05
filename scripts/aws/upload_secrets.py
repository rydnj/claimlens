"""Put the app's three secrets into Secrets Manager (docs/DEPLOY.md, step 5).

    uv run python -m scripts.aws.upload_secrets [--rotate-session]

- claimlens/openai: OPENAI_API_KEY from .env.
- claimlens/fingerprint: CL_FINGERPRINT_KEY from .env: the key the dump's identifier
  fingerprints were made with (POLICY.md section 8), so the server's checks match them.
- claimlens/session: SESSION_SECRET, which encrypts the web's session cookie: 32 random
  bytes in hex, made here. One that already has a value is kept, so that running this
  again logs no one out, unless --rotate-session.

No value is ever printed: each reaches the AWS CLI in a temporary file only its owner can
open. The database roles' passwords (claimlens/db/*) are the loader's to make, and the
local database passwords in .env never leave this machine.
"""

from __future__ import annotations

import argparse
import secrets
from pathlib import Path

from scripts.aws import common
from scripts.init_env import read_env

DEFAULT_ENV = common.ROOT / ".env"
FROM_ENV = {"claimlens/openai": "OPENAI_API_KEY", "claimlens/fingerprint": "CL_FINGERPRINT_KEY"}
SESSION = "claimlens/session"
SESSION_BYTES = 32
# The server refuses a shorter fingerprint key (mcp_server/config.py, MIN_KEY_BYTES).
MIN_FINGERPRINT_BYTES = 16


def values_from(env: dict[str, str]) -> dict[str, str]:
    """Each secret's value from .env. A missing or malformed one is named, its value
    never shown."""
    found: dict[str, str] = {}
    for secret, key in FROM_ENV.items():
        if not env.get(key):
            raise ValueError(f"{key} is missing from .env")
        found[secret] = env[key]
    try:
        key_bytes = bytes.fromhex(found["claimlens/fingerprint"])
    except ValueError:
        raise ValueError("CL_FINGERPRINT_KEY in .env is not hexadecimal") from None
    if len(key_bytes) < MIN_FINGERPRINT_BYTES:
        raise ValueError(f"CL_FINGERPRINT_KEY in .env is under {MIN_FINGERPRINT_BYTES} bytes")
    return found


def has_value(secret: str) -> bool:
    """Whether the secret holds a value. Fails if the stack has not made it."""
    described = common.aws_json("secretsmanager", "describe-secret", "--secret-id", secret)
    return bool((described or {}).get("VersionIdsToStages"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.aws.upload_secrets",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--env-file", type=Path, default=DEFAULT_ENV, help=argparse.SUPPRESS)
    parser.add_argument(
        "--rotate-session",
        action="store_true",
        help="make a new session secret even if one exists (everyone is logged out)",
    )
    args = parser.parse_args(argv)
    if not args.env_file.is_file():
        return common.fail(f"no .env at {args.env_file}: run this from the repository's root")
    try:
        values = values_from(read_env(args.env_file))
    except ValueError as error:
        return common.fail(str(error))
    try:
        for secret in FROM_ENV:
            has_value(secret)
        keep_session = has_value(SESSION) and not args.rotate_session
    except common.CommandError as error:
        return common.fail(f"{error}\nApply the stack first (docs/DEPLOY.md, step 4).")
    changes = [
        f"set {secret} to {key} from .env, replacing any value it holds"
        for secret, key in FROM_ENV.items()
    ]
    if keep_session:
        changes.append(f"keep {SESSION}, which has a value (--rotate-session replaces it)")
    else:
        values[SESSION] = secrets.token_hex(SESSION_BYTES)
        changes.append(f"set {SESSION} to a new random value")
    if not common.confirm(changes):
        return 1
    try:
        for secret, value in values.items():
            with common.secret_input({"SecretId": secret, "SecretString": value}) as source:
                common.aws("secretsmanager", "put-secret-value", "--cli-input-json", source)
            print(f"{secret}: set")
    except common.CommandError as error:
        return common.fail(str(error))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
