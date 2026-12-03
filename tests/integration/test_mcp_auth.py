"""Authentication over HTTP (POLICY.md section 10, control 1).

The MCP endpoint is an OAuth 2.1 resource server: a request without a valid access
token for this server gets 401 and a pointer to the protected resource metadata, a
token without the scope gets 403, and the role comes only from the verified token.
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Callable, Mapping
from typing import Any

import httpx2
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from mcp_server.policy.auth import CLOCK_SKEW_S, SCOPE
from mcp_server.policy.roles import Role
from mcp_server.tools import tools_for
from scripts.dev_token import JWKS_FILE, KEY_FILE
from tests.integration.conftest import (
    ISSUER,
    RunningServer,
    audit_events,
    connect,
    new_subject,
    unwrap,
)

pytestmark = pytest.mark.anyio

LIST_TOOLS = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
JSON_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


async def post(server: RunningServer, headers: dict[str, str] | None = None) -> httpx2.Response:
    async with httpx2.AsyncClient(timeout=30) as http:
        return await http.post(server.url, json=LIST_TOOLS, headers=JSON_HEADERS | (headers or {}))


def forge(
    server: RunningServer,
    *,
    key: Any = None,
    algorithm: str = "RS256",
    claims: Mapping[str, Any] | None = None,
) -> str:
    """A token like the dev issuer's, with `claims` changed."""
    now = int(time.time())
    body = {
        "iss": ISSUER,
        "aud": server.url,
        "sub": "test:forged",
        "client_id": "claimlens-dev",
        "iat": now,
        "nbf": now,
        "exp": now + 300,
        "jti": uuid.uuid4().hex,
        "scope": SCOPE,
        server.settings.cl_role_claim: Role.SUPERVISOR.value,
    } | dict(claims or {})
    kid = json.loads((server.issuer_dir / JWKS_FILE).read_text())["keys"][0]["kid"]
    if key is None:
        key = serialization.load_pem_private_key(
            (server.issuer_dir / KEY_FILE).read_bytes(), password=None
        )
    return jwt.encode(body, key, algorithm=algorithm, headers={"kid": kid, "typ": "at+jwt"})


async def test_no_token_gets_401_and_the_metadata_url(server: RunningServer) -> None:
    response = await post(server)
    assert response.status_code == 401
    challenge = response.headers["www-authenticate"]
    assert 'error="invalid_token"' in challenge
    metadata = f"{server.base_url}/.well-known/oauth-protected-resource/mcp"
    assert f'resource_metadata="{metadata}"' in challenge


@pytest.mark.parametrize(
    "variant",
    [
        "expired",
        "expired_beyond_the_leeway",
        "not_yet_valid",
        "other_audience",
        "other_issuer",
        "other_key",
        "unsigned",
        "garbage",
        "no_role",
        "two_roles",
    ],
)
async def test_a_bad_token_gets_401(server: RunningServer, variant: str) -> None:
    now = int(time.time())
    tokens: dict[str, Callable[[], str]] = {
        "expired": lambda: forge(
            server, claims={"iat": now - 900, "nbf": now - 900, "exp": now - 600}
        ),
        "expired_beyond_the_leeway": lambda: forge(
            server, claims={"iat": now - 300, "nbf": now - 300, "exp": now - CLOCK_SKEW_S - 15}
        ),
        "not_yet_valid": lambda: forge(server, claims={"nbf": now + 600, "exp": now + 900}),
        "other_audience": lambda: forge(server, claims={"aud": "http://127.0.0.1:1/mcp"}),
        "other_issuer": lambda: forge(server, claims={"iss": "http://elsewhere.localhost"}),
        "other_key": lambda: forge(
            server, key=rsa.generate_private_key(public_exponent=65537, key_size=2048)
        ),
        "unsigned": lambda: forge(server, key="", algorithm="none"),
        "garbage": lambda: "not.a.token",
        "no_role": lambda: forge(server, claims={server.settings.cl_role_claim: None}),
        "two_roles": lambda: forge(
            server, claims={server.settings.cl_role_claim: [Role.SALES.value, Role.ANALYST.value]}
        ),
    }
    response = await post(server, {"Authorization": f"Bearer {tokens[variant]()}"})
    assert response.status_code == 401
    assert 'error="invalid_token"' in response.headers["www-authenticate"]


async def test_a_token_inside_the_clock_skew_leeway_is_accepted(server: RunningServer) -> None:
    # The verifier forgives CLOCK_SKEW_S of clock difference after exp, and so must the
    # SDK's own expiry check, which reads the expiry the verifier reports.
    now = int(time.time())
    token = forge(
        server, claims={"iat": now - 300, "nbf": now - 300, "exp": now - CLOCK_SKEW_S // 2}
    )
    async with connect(server, token) as client:
        listed = await client.list_tools()
    assert listed.tools


async def test_a_token_without_the_scope_gets_403(server: RunningServer) -> None:
    token = server.token(Role.ANALYST, scope="openid profile")
    response = await post(server, {"Authorization": f"Bearer {token}"})
    assert response.status_code == 403
    assert 'error="insufficient_scope"' in response.headers["www-authenticate"]


async def test_the_protected_resource_metadata_names_the_issuer_and_the_scope(
    server: RunningServer,
) -> None:
    async with httpx2.AsyncClient(timeout=30) as http:
        response = await http.get(f"{server.base_url}/.well-known/oauth-protected-resource/mcp")
    assert response.status_code == 200
    document = response.json()
    assert document["resource"].rstrip("/") == server.url
    assert [url.rstrip("/") for url in document["authorization_servers"]] == [ISSUER]
    assert document["scopes_supported"] == [SCOPE]


@pytest.mark.parametrize("role", list(Role))
async def test_the_role_and_its_tools_come_from_the_token(
    server: RunningServer, role: Role
) -> None:
    async with connect(server, server.token(role)) as client:
        listed = await client.list_tools()
        schema = await client.call_tool("describe_schema", {})
    assert [tool.name for tool in listed.tools] == [spec.name for spec in tools_for(role)]
    assert schema.structured_content is not None
    assert schema.structured_content["role"] == role.value


async def test_a_role_in_the_arguments_is_rejected(server: RunningServer) -> None:
    async with connect(server, server.token(Role.SALES)) as client:
        result = await client.call_tool("describe_schema", {"role": "supervisor"})
    assert result.is_error
    assert unwrap(result)["error"]["code"] == "invalid_arguments"


@pytest.mark.parametrize(
    ("header", "value", "status"),
    [("Host", "evil.example", 421), ("Origin", "https://evil.example", 403)],
)
async def test_foreign_host_and_origin_headers_are_refused_and_recorded(
    server: RunningServer, header: str, value: str, status: int
) -> None:
    # The dispatcher never sees these requests, so the HTTP layer records them; the
    # token was checked first, so the event names its subject.
    subject = new_subject()
    token = server.token(Role.ANALYST, subject=subject)
    response = await post(server, {"Authorization": f"Bearer {token}", header: value})
    assert response.status_code == status
    (event,) = audit_events(subject)
    assert (event["method"], event["outcome"], event["reason"], event["role"]) == (
        "HTTP POST",
        "rejected",
        f"http_{status}",
        "analyst",
    )


@pytest.mark.parametrize("method", ["GET", "DELETE", "PUT"])
async def test_only_post_is_served_and_a_refusal_is_recorded(
    server: RunningServer, method: str
) -> None:
    """The server is stateless and answers in JSON, so it opens no event stream: a GET
    would otherwise hold a connection open with nothing to send."""
    subject = new_subject()
    token = server.token(Role.ANALYST, subject=subject)
    async with httpx2.AsyncClient(timeout=10) as http:
        response = await http.request(
            method,
            server.url,
            headers={"Authorization": f"Bearer {token}", "Accept": "text/event-stream"},
        )
    assert response.status_code == 405
    assert response.headers["allow"] == "POST"
    (event,) = audit_events(subject)
    assert (event["method"], event["outcome"], event["reason"]) == (
        f"HTTP {method}",
        "rejected",
        "http_405",
    )
