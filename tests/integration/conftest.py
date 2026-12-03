"""Fixtures for the MCP server over Streamable HTTP.

One real server runs on a free local port for the whole session, in a background
thread, with a throwaway development issuer and the loaded database. Every test mints
its own tokens, usually for a fresh subject, so audit events and lockouts never mix
between tests. Test subjects start with "test:".
"""

from __future__ import annotations

import json
import socket
import threading
import time
import uuid
from collections.abc import AsyncIterator, Iterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx2
import pytest
import uvicorn
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp_types import CallToolResult, TextContent

from mcp_server import db
from mcp_server.config import AdminSettings, ServerSettings
from mcp_server.policy.auth import SCOPE
from mcp_server.policy.output_filter import BEGIN, END
from mcp_server.policy.roles import Role
from mcp_server.server import Services, build_app, open_services, uvicorn_config
from scripts.dev_token import init_issuer, mint

ISSUER = "http://dev-issuer.localhost"
START_TIMEOUT_S = 30.0


@dataclass(frozen=True)
class RunningServer:
    base_url: str
    settings: ServerSettings
    issuer_dir: Path
    services: Services

    @property
    def url(self) -> str:
        return f"{self.base_url}/mcp"

    def token(
        self, role: Role, *, subject: str | None = None, scope: str = SCOPE, minutes: int = 10
    ) -> str:
        """A token for `role`; a fresh test subject unless one is given, so identifier
        hits, which count toward a lockout that outlives the test run, never accumulate
        on a shared subject."""
        return mint(
            role,
            directory=self.issuer_dir,
            settings=self.settings,
            minutes=minutes,
            subject=subject or new_subject(),
            scope=scope,
        )


def new_subject() -> str:
    return f"test:{uuid.uuid4()}"


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port


@pytest.fixture(scope="session")
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(scope="session")
def server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[RunningServer]:
    issuer_dir = tmp_path_factory.mktemp("issuer")
    _, jwks_path = init_issuer(issuer_dir)
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    settings = ServerSettings(
        cl_mcp_resource_url=f"{base_url}/mcp",
        cl_issuer_url=ISSUER,
        cl_jwks_path=jwks_path,
        cl_mcp_port=port,
    )
    services = open_services()
    # The tests send many refused requests from one address; the per-address cap on
    # their audit events has its own unit test.
    app = build_app(settings, services, refused_per_minute=10_000)
    runner = uvicorn.Server(uvicorn_config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=runner.run, name="mcp-server", daemon=True)
    thread.start()
    deadline = time.monotonic() + START_TIMEOUT_S
    while not runner.started:
        if not thread.is_alive() or time.monotonic() > deadline:
            services.close()
            raise RuntimeError("the MCP server did not start")
        time.sleep(0.05)
    try:
        yield RunningServer(base_url, settings, issuer_dir, services)
    finally:
        runner.should_exit = True
        thread.join(timeout=15)
        services.close()


@asynccontextmanager
async def connect(
    server: RunningServer,
    token: str,
    *,
    transport: httpx2.AsyncBaseTransport | None = None,
    headers: Mapping[str, str] | None = None,
) -> AsyncIterator[Client]:
    """An MCP client that sends `token`, and any other `headers`, with every request."""
    headers = {**(headers or {}), "Authorization": f"Bearer {token}"}
    async with (
        httpx2.AsyncClient(headers=headers, timeout=60, transport=transport) as http,
        Client(streamable_http_client(server.url, http_client=http)) as client,
    ):
        yield client


class BodyRewrite(httpx2.AsyncBaseTransport):
    """Sends each request with `old` in its body replaced by `new`, byte for byte, so a
    test can send JSON the SDK client would never write (a lone surrogate escape, NaN)."""

    def __init__(self, old: bytes, new: bytes) -> None:
        self.old, self.new = old, new
        self._inner = httpx2.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        body = await request.aread()
        if self.old in body:
            headers = [(k, v) for k, v in request.headers.raw if k.lower() != b"content-length"]
            request = httpx2.Request(
                request.method,
                request.url,
                headers=headers,
                content=body.replace(self.old, self.new),
                extensions=request.extensions,
            )
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self._inner.aclose()


def unwrap(result: CallToolResult) -> Any:
    """The JSON inside the untrusted-data envelope of a tool result."""
    (block,) = result.content
    assert isinstance(block, TextContent)
    first, body, last = block.text.split("\n")
    nonce = first.removeprefix(f"{BEGIN} ")
    assert len(nonce) == 16
    assert last == f"{END} {nonce}"
    return json.loads(body)


def audit_events(subject: str) -> list[dict[str, Any]]:
    """The subject's audit events, oldest first, read as the administrator."""
    with db.connect_admin(AdminSettings()) as conn:
        rows = conn.execute(
            "SELECT to_jsonb(e) FROM audit.events e WHERE subject = %s "
            "ORDER BY occurred_at, event_id",
            (subject,),
        ).fetchall()
    return [row[0] for row in rows]


def database_now() -> str:
    with db.connect_admin(AdminSettings()) as conn:
        row = conn.execute("SELECT clock_timestamp()::text").fetchone()
    assert row is not None
    now: str = row[0]
    return now


def events_since(since: str, *, method: str) -> list[dict[str, Any]]:
    """Events of one method written after `since`, oldest first."""
    with db.connect_admin(AdminSettings()) as conn:
        rows = conn.execute(
            "SELECT to_jsonb(e) FROM audit.events e WHERE occurred_at > %s::timestamptz "
            "AND method = %s ORDER BY occurred_at, event_id",
            (since, method),
        ).fetchall()
    return [row[0] for row in rows]
