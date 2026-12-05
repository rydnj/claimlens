"""Development token issuer (POLICY.md section 10).

A local RSA key and its JWKS, and short-lived access tokens per role, for tests and MCP
Inspector. The MCP server verifies these tokens exactly as it will verify the hosted
identity provider's (Phase 7): same checks, different issuer and key set.

    python -m scripts.dev_token init                 # once: .dev/issuer_key.pem, .dev/jwks.json
    python -m scripts.dev_token mint --role sales    # prints a token valid for 30 minutes

The private key stays in .dev/, which git ignores. The folder and both files are the
owner's alone (scripts/private_files.py): the key mints a token for any role, and the
key set is what the server trusts. Tokens are printed for pasting into a client; never
commit or log one.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import sys
import time
import uuid
from pathlib import Path
from typing import Literal

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

from mcp_server.config import ROOT, ServerSettings
from mcp_server.policy.auth import COGNITO_SCOPE, SCOPE
from mcp_server.policy.roles import Role
from scripts.private_files import OWNER_DIR_MODE, restrict_to_owner, write_private

DEV_DIR = ROOT / ".dev"
KEY_FILE = "issuer_key.pem"
JWKS_FILE = "jwks.json"
CLIENT_ID = "claimlens-dev"
DEFAULT_MINUTES = 30
MAX_MINUTES = 120


def init_issuer(directory: Path = DEV_DIR, *, force: bool = False) -> tuple[Path, Path]:
    """Create the issuer's key and public key set, for the owner alone; refuse to replace
    them unless forced."""
    key_path, jwks_path = directory / KEY_FILE, directory / JWKS_FILE
    if key_path.exists() and not force:
        raise FileExistsError(f"{key_path} exists; pass --force to replace the dev issuer key")
    directory.mkdir(mode=OWNER_DIR_MODE, parents=True, exist_ok=True)
    restrict_to_owner(directory)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    write_private(
        key_path,
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
    )
    public: dict[str, str] = json.loads(RSAAlgorithm.to_jwk(key.public_key()))
    kid = hashlib.sha256(json.dumps(public, sort_keys=True).encode()).hexdigest()[:16]
    jwks = {"keys": [public | {"kid": kid, "use": "sig", "alg": "RS256"}]}
    write_private(jwks_path, (json.dumps(jwks, indent=2) + "\n").encode("utf-8"))
    return key_path, jwks_path


def _load_key(key_path: Path) -> rsa.RSAPrivateKey:
    """The issuer key, refused if other accounts can open it (checked on POSIX; on
    Windows init_issuer wrote it for the owner alone)."""
    if os.name != "nt" and key_path.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise PermissionError(
            f"{key_path} can be opened by other accounts; run chmod 600 on it, or replace "
            "the key with `init --force` if someone else may have read it"
        )
    key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
    if not isinstance(key, rsa.RSAPrivateKey):
        raise TypeError("the dev issuer key is not an RSA key")
    return key


def mint(
    role: Role,
    *,
    directory: Path = DEV_DIR,
    settings: ServerSettings | None = None,
    minutes: int = DEFAULT_MINUTES,
    subject: str | None = None,
    scope: str | None = None,
    shape: Literal["local", "cognito"] = "local",
) -> str:
    """A signed access token for `role`, valid for `minutes`, with the mode's scope
    unless `scope` is given. `shape="cognito"` gives Amazon Cognito's claims: no
    audience, the app client's id, `token_use`, and the role in a list, for the hosted
    mode's tests (Phase 7)."""
    if not 1 <= minutes <= MAX_MINUTES:
        raise ValueError(f"tokens last 1 to {MAX_MINUTES} minutes")
    settings = settings or ServerSettings()
    key = _load_key(directory / KEY_FILE)
    kid = json.loads((directory / JWKS_FILE).read_text(encoding="utf-8"))["keys"][0]["kid"]
    now = int(time.time())
    if shape == "cognito":
        hosted: dict[str, object] = {
            "iss": settings.cl_issuer_url,
            "sub": subject or f"dev-{role.value}",
            "client_id": settings.cl_client_id or CLIENT_ID,
            "token_use": "access",
            "scope": f"openid {COGNITO_SCOPE}" if scope is None else scope,
            settings.cl_role_claim: [role.value],
            "auth_time": now,
            "iat": now,
            "exp": now + 60 * minutes,
            "jti": uuid.uuid4().hex,
            "username": f"demo-{role.value}",
        }
        return jwt.encode(hosted, key, algorithm="RS256", headers={"kid": kid})
    claims = {
        "iss": settings.cl_issuer_url,
        "aud": settings.cl_mcp_resource_url,
        "sub": subject or f"dev-{role.value}",
        "client_id": CLIENT_ID,
        "iat": now,
        "nbf": now,
        "exp": now + 60 * minutes,
        "jti": uuid.uuid4().hex,
        "scope": SCOPE if scope is None else scope,
        settings.cl_role_claim: role.value,
    }
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": kid, "typ": "at+jwt"})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m scripts.dev_token", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init", help="create the dev issuer key and JWKS in .dev/")
    init.add_argument("--force", action="store_true", help="replace an existing key")
    minted = commands.add_parser("mint", help="print an access token for one role")
    minted.add_argument("--role", required=True, choices=[role.value for role in Role])
    minted.add_argument("--minutes", type=int, default=DEFAULT_MINUTES)
    minted.add_argument("--subject", default=None)
    args = parser.parse_args(argv)
    if args.command == "init":
        key_path, jwks_path = init_issuer(force=args.force)
        print(f"wrote {key_path.relative_to(ROOT)} and {jwks_path.relative_to(ROOT)}")
    else:
        print(mint(Role(args.role), minutes=args.minutes, subject=args.subject))
    return 0


if __name__ == "__main__":
    sys.exit(main())
