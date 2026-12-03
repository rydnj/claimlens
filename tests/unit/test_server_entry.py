"""How the server is served (POLICY.md section 10). Uvicorn trusts no forwarded headers,
so a client cannot choose the address its audit events and the per-address cap on
refused-request events record; `python -m mcp_server` serves with that configuration."""

from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import uvicorn

import mcp_server.__main__ as entry
from mcp_server import server


async def app(scope: Any, receive: Any, send: Any) -> None:
    raise AssertionError("never served in these tests")


def test_the_server_trusts_no_forwarded_headers() -> None:
    config = server.uvicorn_config(app, host="127.0.0.1", port=8000, log_level="info")
    assert config.proxy_headers is False
    assert (config.host, config.port, config.lifespan) == ("127.0.0.1", 8000, "on")


def test_the_entry_point_serves_with_that_configuration(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    jwks = tmp_path / "jwks.json"
    jwks.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("CL_JWKS_PATH", str(jwks))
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
    assert entry.main() == 0
    (config,) = served
    assert config.proxy_headers is False
