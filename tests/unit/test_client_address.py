"""The client's address behind trusted proxies (POLICY.md sections 10 and 12; Phase 7).

A request's address is its connection's, unless the connection comes from a trusted
proxy (`CL_TRUSTED_PROXIES`). Then the client is the right-most forwarded address that is
not itself a trusted proxy, so a client cannot choose the address its records keep by
sending X-Forwarded-For itself. A header that does not parse leaves the connection's
address, and with no trusted proxy the header is ignored, as before Phase 7.
"""

from __future__ import annotations

from typing import Any

import pytest
from starlette.types import Message, Receive, Scope, Send

from mcp_server.policy.forwarded import ForwardedClient, Networks, client_address, trusted_proxies

VPC = trusted_proxies("10.0.0.0/16")
PROXY = "10.0.1.5"


def test_with_no_trusted_proxy_the_header_is_ignored() -> None:
    assert client_address(PROXY, "203.0.113.9", ()) == PROXY


def test_a_header_from_an_untrusted_peer_is_ignored() -> None:
    assert client_address("198.51.100.7", "203.0.113.9", VPC) == "198.51.100.7"


@pytest.mark.parametrize(
    ("forwarded", "client"),
    [
        ("203.0.113.9", "203.0.113.9"),
        ("203.0.113.9, 10.0.5.6", "203.0.113.9"),
        # A client may send a header of its own; each proxy appends what it saw, so the
        # right-most untrusted address is the one a trusted proxy saw, not the claim.
        ("198.51.100.1, 203.0.113.9", "203.0.113.9"),
        ("198.51.100.1, 203.0.113.9, 10.0.2.2", "203.0.113.9"),
    ],
)
def test_behind_a_trusted_proxy_the_right_most_untrusted_address_wins(
    forwarded: str, client: str
) -> None:
    assert client_address(PROXY, forwarded, VPC) == client


@pytest.mark.parametrize(
    "forwarded", ["not-an-address", "203.0.113.9:443", "", " , ", "203.0.113.9,,10.0.2.2"]
)
def test_a_header_that_does_not_parse_leaves_the_peer(forwarded: str) -> None:
    assert client_address(PROXY, forwarded, VPC) == PROXY


def test_when_every_hop_is_trusted_the_first_is_the_client() -> None:
    assert client_address(PROXY, "10.0.9.9, 10.0.2.2", VPC) == "10.0.9.9"


def test_ipv6_addresses_and_ranges_work() -> None:
    assert client_address("fd00::1", "2001:db8::5", trusted_proxies("fd00::/8")) == "2001:db8::5"


def test_a_peer_that_is_not_an_address_is_never_trusted() -> None:
    assert client_address("testclient", "203.0.113.9", VPC) == "testclient"
    assert client_address(None, "203.0.113.9", VPC) is None


def test_trusted_proxies_are_addresses_and_ranges() -> None:
    assert trusted_proxies("") == ()
    found = trusted_proxies(" 10.0.0.0/16 , 192.0.2.10 ")
    assert [str(network) for network in found] == ["10.0.0.0/16", "192.0.2.10/32"]


@pytest.mark.parametrize(
    "text", ["*", "10.0.0.0/33", "proxy.example.com", "10.0.0.0/16,*", ",", "0.0.0.0/0", "::/0"]
)
def test_a_wildcard_a_name_or_a_bad_range_is_refused(text: str) -> None:
    # A range that holds every address would trust every client's header.
    with pytest.raises(ValueError, match="CL_TRUSTED_PROXIES"):
        trusted_proxies(text)


def http_scope(peer: tuple[str, int] | None, *forwarded: str) -> dict[str, Any]:
    headers = [(b"x-forwarded-for", value.encode()) for value in forwarded]
    return {"type": "http", "method": "GET", "path": "/", "headers": headers, "client": peer}


async def seen_by_app(trusted: Networks, scope: dict[str, Any]) -> dict[str, Any]:
    seen: dict[str, Any] = {}

    async def app(inner: Scope, receive: Receive, send: Send) -> None:
        seen.update(inner)

    async def receive() -> Message:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: Message) -> None:
        return None

    await ForwardedClient(app, trusted)(scope, receive, send)
    return seen


@pytest.mark.anyio
async def test_the_middleware_gives_the_app_the_clients_address() -> None:
    seen = await seen_by_app(VPC, http_scope((PROXY, 41000), "198.51.100.1, 203.0.113.9"))
    assert seen["client"][0] == "203.0.113.9"


@pytest.mark.anyio
async def test_several_header_lines_read_as_one_list() -> None:
    seen = await seen_by_app(VPC, http_scope((PROXY, 41000), "198.51.100.1", "203.0.113.9"))
    assert seen["client"][0] == "203.0.113.9"


@pytest.mark.anyio
async def test_the_middleware_leaves_other_requests_as_they_came() -> None:
    untrusted = await seen_by_app(VPC, http_scope(("198.51.100.7", 5000), "203.0.113.9"))
    assert untrusted["client"] == ("198.51.100.7", 5000)
    unconfigured = await seen_by_app((), http_scope((PROXY, 41000), "203.0.113.9"))
    assert unconfigured["client"] == (PROXY, 41000)
    lifespan = await seen_by_app(VPC, {"type": "lifespan"})
    assert "client" not in lifespan
