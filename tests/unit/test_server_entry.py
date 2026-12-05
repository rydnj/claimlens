"""How the server is served (POLICY.md section 10). Uvicorn trusts no forwarded headers,
so a client cannot choose the address its audit events and the per-address cap on
refused-request events record; `python -m mcp_server` serves with that configuration.
The server asks for the scope its token mode requires, and refuses to start when its
token settings could verify nothing (Phase 7)."""

from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import uvicorn

import mcp_server.__main__ as entry
from mcp_server import server
from mcp_server.config import ServerSettings
from mcp_server.policy.auth import COGNITO_SCOPE, SCOPE, Jwks, JwtVerifier
from mcp_server.policy.forwarded import ForwardedClient

COGNITO_ISSUER = "https://cognito-idp.us-east-1.amazonaws.com/us-east-1_Test"
RESOURCE = "http://mcp.claimlens.internal:8000/mcp"


async def app(scope: Any, receive: Any, send: Any) -> None:
    raise AssertionError("never served in these tests")


def test_the_server_trusts_no_forwarded_headers() -> None:
    config = server.uvicorn_config(app, host="127.0.0.1", port=8000, log_level="info")
    assert config.proxy_headers is False
    assert (config.host, config.port, config.lifespan) == ("127.0.0.1", 8000, "on")


def serve_with_fakes(monkeypatch: pytest.MonkeyPatch) -> list[uvicorn.Config]:
    """Run the entry point's serving with fakes; returns the configurations served."""
    served: list[uvicorn.Config] = []

    class FakeServer:
        def __init__(self, config: uvicorn.Config) -> None:
            served.append(config)
            self.started = True

        def run(self) -> None:
            return None

    def serve_elsewhere(*_: object, **__: object) -> None:
        raise AssertionError("served without the shared configuration")

    monkeypatch.setattr(logging, "basicConfig", lambda **_: None)
    monkeypatch.setattr(entry, "open_services", lambda: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(entry, "build_app", lambda settings, services: app)
    monkeypatch.setattr(uvicorn, "Server", FakeServer)
    monkeypatch.setattr(uvicorn, "run", serve_elsewhere)
    return served


def test_the_entry_point_serves_with_that_configuration(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    jwks = tmp_path / "jwks.json"
    jwks.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("CL_JWKS_PATH", str(jwks))
    served = serve_with_fakes(monkeypatch)
    assert entry.main() == 0
    (config,) = served
    assert config.proxy_headers is False


def hosted_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name, value in {
        "CL_AUTH_MODE": "cognito",
        "CL_CLIENT_ID": "claimlens-web-client",
        "CL_ROLE_CLAIM": "cognito:groups",
        "CL_JWKS_JSON": '{"keys": []}',
        "CL_JWKS_PATH": str(tmp_path / "absent.json"),
    }.items():
        monkeypatch.setenv(name, value)


def test_the_entry_point_needs_no_key_file_in_the_cognito_mode(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    hosted_environment(monkeypatch, tmp_path)
    served = serve_with_fakes(monkeypatch)
    assert entry.main() == 0
    assert len(served) == 1


@pytest.mark.parametrize("missing", ["CL_CLIENT_ID", "CL_JWKS_JSON"])
def test_the_entry_point_refuses_to_start_without_its_token_settings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, missing: str
) -> None:
    hosted_environment(monkeypatch, tmp_path)
    monkeypatch.delenv(missing)
    served = serve_with_fakes(monkeypatch)
    assert entry.main() == 1
    assert served == []


@pytest.mark.parametrize("mode", ["local", "cognito"])
def test_the_resource_server_asks_for_its_modes_scope(mode: str) -> None:
    keys = Jwks({"keys": []})
    verifier = (
        JwtVerifier(issuer=COGNITO_ISSUER, audience=RESOURCE, jwks=keys)
        if mode == "local"
        else JwtVerifier.for_cognito(
            issuer=COGNITO_ISSUER, client_id="claimlens-web-client", resource=RESOURCE, jwks=keys
        )
    )
    settings = ServerSettings(cl_issuer_url=COGNITO_ISSUER, cl_mcp_resource_url=RESOURCE)
    auth = server.auth_settings(settings, verifier)
    assert auth.required_scopes == [SCOPE if mode == "local" else COGNITO_SCOPE]
    assert str(auth.resource_server_url) == RESOURCE


def local_keys(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    jwks = tmp_path / "jwks.json"
    jwks.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("CL_JWKS_PATH", str(jwks))


def test_the_entry_point_takes_forwarded_addresses_from_its_trusted_proxies_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    local_keys(monkeypatch, tmp_path)
    monkeypatch.setenv("CL_TRUSTED_PROXIES", "10.0.0.0/16")
    served = serve_with_fakes(monkeypatch)
    assert entry.main() == 0
    (config,) = served
    assert config.proxy_headers is False  # uvicorn's own handling stays off
    assert isinstance(config.app, ForwardedClient)
    assert [str(network) for network in config.app.trusted] == ["10.0.0.0/16"]


def test_the_entry_point_refuses_a_wildcard_proxy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    local_keys(monkeypatch, tmp_path)
    monkeypatch.setenv("CL_TRUSTED_PROXIES", "*")
    served = serve_with_fakes(monkeypatch)
    assert entry.main() == 1
    assert served == []
