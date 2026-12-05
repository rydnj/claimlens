"""The development issuer as a service (Phase 7): Compose's web app logs in through it.

POST /token with a known role gives an access token for that role, which the MCP server
and the agent accept exactly as they accept the command line's (scripts/dev_token.py).
Anything else is refused, a token is never cached, and the issuer will not start in the
hosted token mode. It runs in Compose only, unpublished, and is never deployed: it gives
any role to anyone who can reach it.
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx2
import pytest
from starlette.types import ASGIApp

from mcp_server.config import ServerSettings
from mcp_server.policy.auth import Jwks, JwtVerifier, principal_from
from mcp_server.policy.roles import Role
from scripts import dev_issuer
from scripts.dev_token import JWKS_FILE, KEY_FILE

RESOURCE = "http://mcp:8000/mcp"
ISSUER = "http://dev-issuer.localhost"


def settings() -> ServerSettings:
    return ServerSettings(cl_mcp_resource_url=RESOURCE, cl_issuer_url=ISSUER, cl_auth_mode="local")


@pytest.fixture
def keys(tmp_path: Path) -> Path:
    directory = tmp_path / "keys"
    dev_issuer.prepare(directory, tmp_path / "public" / "jwks.json")
    return directory


async def call(keys: Path, method: str, body: bytes = b"") -> httpx2.Response:
    transport = httpx2.ASGITransport(app=dev_issuer.create_app(keys, settings()))
    async with httpx2.AsyncClient(transport=transport, base_url="http://dev-issuer.test") as http:
        return await http.request(
            method, "/token", content=body, headers={"Content-Type": "application/json"}
        )


@pytest.mark.anyio
@pytest.mark.parametrize("role", list(Role))
async def test_a_known_role_gets_a_token_the_services_accept(keys: Path, role: Role) -> None:
    response = await call(keys, "POST", json.dumps({"role": role.value}).encode())
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"  # RFC 6749 section 5.1
    body = response.json()
    assert body["token_type"] == "Bearer"
    assert body["expires_in"] == 30 * 60
    verifier = JwtVerifier(
        issuer=ISSUER,
        audience=RESOURCE,
        jwks=Jwks.from_file(keys / JWKS_FILE),
        role_claim=settings().cl_role_claim,
    )
    principal = principal_from(verifier.verify(body["access_token"]))
    assert principal is not None
    assert principal.role is role


@pytest.mark.anyio
@pytest.mark.parametrize(
    "body",
    [
        b'{"role": "admin"}',
        b'{"role": "Sales"}',
        b'{"role": ["sales"]}',
        b'{"role": null}',
        b"{}",
        b'["sales"]',
        b"not json",
        b"",
    ],
)
async def test_anything_but_a_known_role_is_refused(keys: Path, body: bytes) -> None:
    response = await call(keys, "POST", body)
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_request"
    assert "access_token" not in response.text


@pytest.mark.anyio
async def test_a_token_is_only_ever_posted_for(keys: Path) -> None:
    assert (await call(keys, "GET")).status_code == 405


def test_the_issuer_keeps_its_key_and_shares_only_the_public_key_set(tmp_path: Path) -> None:
    keys, public = tmp_path / "keys", tmp_path / "public" / "jwks.json"
    dev_issuer.prepare(keys, public)
    first = (keys / KEY_FILE).read_bytes()
    dev_issuer.prepare(keys, public)  # a restart keeps the key the services already trust
    assert (keys / KEY_FILE).read_bytes() == first
    shared = json.loads(public.read_text(encoding="utf-8"))
    assert shared == json.loads((keys / JWKS_FILE).read_text(encoding="utf-8"))
    assert all("d" not in key for key in shared["keys"])  # no private part


def test_the_issuer_will_not_start_in_the_hosted_token_mode(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CL_AUTH_MODE", "cognito")
    served: list[int] = []
    monkeypatch.setattr(dev_issuer, "serve", lambda app, host, port: served.append(port))
    assert dev_issuer.main(["--keys", str(tmp_path / "keys")]) == 2
    assert served == []
    assert not (tmp_path / "keys").exists()
    assert "CL_AUTH_MODE" in capsys.readouterr().err


def test_the_issuer_serves_on_loopback_by_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("CL_AUTH_MODE", "local")
    served: list[tuple[str, int]] = []

    def serve(app: ASGIApp, host: str, port: int) -> None:
        served.append((host, port))

    monkeypatch.setattr(dev_issuer, "serve", serve)
    public = tmp_path / "public" / "jwks.json"
    assert dev_issuer.main(["--keys", str(tmp_path / "keys"), "--jwks-out", str(public)]) == 0
    assert served == [("127.0.0.1", 8200)]
    assert public.exists()
