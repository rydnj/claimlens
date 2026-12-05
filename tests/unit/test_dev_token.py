"""The development token issuer (scripts/dev_token.py). Its private key mints a token for
any role and subject, and its key set is what the server trusts, so other accounts on
the machine may neither read the one nor change the other (control 1, POLICY.md
section 10)."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import jwt
import pytest

from mcp_server.config import ServerSettings
from mcp_server.policy.auth import COGNITO_SCOPE, Jwks, JwtVerifier, principal_from, verifier_from
from mcp_server.policy.roles import Role
from scripts.dev_token import JWKS_FILE, KEY_FILE, MAX_MINUTES, init_issuer, mint
from tests.unit.owner_only import SYSTEM32, current_user, mode, principals

POSIX = pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
WINDOWS = pytest.mark.skipif(os.name != "nt", reason="Windows ACLs")

SETTINGS = ServerSettings(
    cl_mcp_resource_url="http://127.0.0.1:8000/mcp", cl_issuer_url="http://dev-issuer.localhost"
)


def test_init_writes_a_private_key_and_a_public_key_set(tmp_path: Path) -> None:
    key_path, jwks_path = init_issuer(tmp_path)
    assert key_path == tmp_path / KEY_FILE
    assert b"PRIVATE KEY" in key_path.read_bytes()
    (key,) = json.loads(jwks_path.read_text(encoding="utf-8"))["keys"]
    assert key["kty"] == "RSA"
    assert "d" not in key  # public only
    assert jwks_path == tmp_path / JWKS_FILE


def test_init_will_not_replace_a_key_unless_forced(tmp_path: Path) -> None:
    init_issuer(tmp_path)
    with pytest.raises(FileExistsError):
        init_issuer(tmp_path)
    init_issuer(tmp_path, force=True)


@pytest.mark.parametrize("role", list(Role))
def test_a_minted_token_passes_the_servers_verifier(tmp_path: Path, role: Role) -> None:
    _, jwks_path = init_issuer(tmp_path)
    verifier = JwtVerifier(
        issuer=SETTINGS.cl_issuer_url,
        audience=SETTINGS.cl_mcp_resource_url,
        jwks=Jwks.from_file(jwks_path),
        role_claim=SETTINGS.cl_role_claim,
    )
    principal = principal_from(verifier.verify(mint(role, directory=tmp_path, settings=SETTINGS)))
    assert principal is not None
    assert principal.role is role
    assert principal.subject == f"dev-{role.value}"


@pytest.mark.parametrize("minutes", [0, MAX_MINUTES + 1])
def test_tokens_are_short_lived(tmp_path: Path, minutes: int) -> None:
    init_issuer(tmp_path)
    with pytest.raises(ValueError, match="minutes"):
        mint(Role.SALES, directory=tmp_path, settings=SETTINGS, minutes=minutes)


@POSIX
def test_the_issuer_folder_and_key_are_the_owners_alone_on_posix(tmp_path: Path) -> None:
    directory = tmp_path / "dev"
    key_path, jwks_path = init_issuer(directory)
    assert mode(directory) == 0o700
    assert mode(key_path) == 0o600
    assert mode(jwks_path) & 0o022 == 0  # nobody else can change the trusted keys


@POSIX
def test_a_key_other_accounts_can_read_mints_nothing_on_posix(tmp_path: Path) -> None:
    key_path, _ = init_issuer(tmp_path)
    key_path.chmod(0o644)
    with pytest.raises(PermissionError, match="other accounts"):
        mint(Role.SALES, directory=tmp_path, settings=SETTINGS)


@WINDOWS
def test_the_issuer_folder_and_key_are_the_owners_alone_on_windows(tmp_path: Path) -> None:
    directory = tmp_path / "dev"
    key_path, jwks_path = init_issuer(directory)
    owner = {current_user()}
    assert principals(directory) == principals(key_path) == principals(jwks_path) == owner


@WINDOWS
def test_the_key_stays_private_if_its_folder_is_opened_up_later(tmp_path: Path) -> None:
    # The key and key set carry their own entry rather than inheriting the folder's.
    directory = tmp_path / "dev"
    key_path, jwks_path = init_issuer(directory)
    everyone_reads = [str(SYSTEM32 / "icacls.exe"), str(directory), "/grant", "*S-1-1-0:(OI)(CI)R"]
    subprocess.run(everyone_reads, capture_output=True, check=True)  # noqa: S603 - a system tool
    assert principals(key_path) == principals(jwks_path) == {current_user()}


def test_replacing_the_key_keeps_it_private(tmp_path: Path) -> None:
    key_path, _ = init_issuer(tmp_path)
    first = key_path.read_bytes()
    init_issuer(tmp_path, force=True)
    assert key_path.read_bytes() != first
    if os.name == "nt":
        assert principals(key_path) == {current_user()}
    else:
        assert mode(key_path) == 0o600


@pytest.mark.parametrize("role", list(Role))
def test_a_cognito_shaped_token_passes_the_hosted_verifier(tmp_path: Path, role: Role) -> None:
    # The hosted mode's tests and local rehearsals need tokens shaped as Cognito's.
    _, jwks_path = init_issuer(tmp_path)
    settings = ServerSettings(
        cl_auth_mode="cognito",
        cl_issuer_url="https://cognito-idp.us-east-1.amazonaws.com/us-east-1_Test",
        cl_mcp_resource_url="http://127.0.0.1:8000/mcp",
        cl_client_id="claimlens-web-client",
        cl_role_claim="cognito:groups",
        cl_jwks_json=jwks_path.read_text(encoding="utf-8"),
    )
    bearer = mint(role, directory=tmp_path, settings=settings, shape="cognito")
    claims = jwt.decode(bearer, options={"verify_signature": False})
    assert "aud" not in claims
    assert (claims["token_use"], claims["client_id"]) == ("access", "claimlens-web-client")
    assert claims["cognito:groups"] == [role.value]
    principal = principal_from(verifier_from(settings).verify(bearer))
    assert principal is not None
    assert principal.role is role
    assert COGNITO_SCOPE in principal.scopes
