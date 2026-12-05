"""The client's address behind trusted proxies (POLICY.md sections 10 and 12; Phase 7).

A request's address is its connection's, unless the connection comes from a trusted
proxy: in the deployed stack, the services in the VPC, behind the load balancer
(`CL_TRUSTED_PROXIES`). Then the client is the right-most address in X-Forwarded-For
that is not itself a trusted proxy. Each proxy appends the address it saw, so whatever a
client writes in the header itself sits further left and is never taken. A header that
does not parse leaves the connection's address, and with no trusted proxy the header is
ignored, as before Phase 7.

Uvicorn's own handling stays off (`proxy_headers=False` in both services): this module
decides, so the rule is one tested function, the same in the MCP server and the agent.
"""

from __future__ import annotations

from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Network, ip_address, ip_network

from starlette.types import ASGIApp, Receive, Scope, Send

type Network = IPv4Network | IPv6Network
type Networks = tuple[Network, ...]
type Address = IPv4Address | IPv6Address

FORWARDED_FOR = b"x-forwarded-for"


def trusted_proxies(text: str) -> Networks:
    """The comma-separated addresses and ranges in `text`; empty means none. A wildcard,
    a host name, or a range holding every address is refused: trust goes to known
    addresses only."""
    if not text.strip():
        return ()
    found: list[Network] = []
    for part in text.split(","):
        entry = part.strip()
        try:
            network = ip_network(entry, strict=False)
        except ValueError:
            raise ValueError(
                f"CL_TRUSTED_PROXIES holds {entry!r}, which is not an address or a range"
            ) from None
        if network.prefixlen == 0:
            raise ValueError(f"CL_TRUSTED_PROXIES holds {entry!r}, which trusts every address")
        found.append(network)
    return tuple(found)


def client_address(peer: str | None, forwarded: str | None, trusted: Networks) -> str | None:
    """The client's address for a request from `peer` carrying X-Forwarded-For
    `forwarded` (None when absent), given the `trusted` proxies."""
    if peer is None or not trusted or not forwarded or not _trusted_peer(peer, trusted):
        return peer
    hops: list[Address] = []
    for part in forwarded.split(","):
        try:
            hops.append(ip_address(part.strip()))
        except ValueError:
            return peer
    for hop in reversed(hops):
        if not _within(hop, trusted):
            return str(hop)
    return str(hops[0])  # every hop is a trusted proxy: the first one sent the request


def _trusted_peer(peer: str, trusted: Networks) -> bool:
    try:
        return _within(ip_address(peer), trusted)
    except ValueError:  # not an address, such as a test client's name
        return False


def _within(address: Address, trusted: Networks) -> bool:
    return any(address in network for network in trusted)


class ForwardedClient:
    """ASGI middleware: the app finds the client's address (`client_address`) where it
    reads a request's own, in `scope["client"]`."""

    def __init__(self, app: ASGIApp, trusted: Networks) -> None:
        self.app = app
        self.trusted = trusted

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket") and self.trusted:
            peer = scope.get("client")
            host = peer[0] if peer else None
            values = [
                value.decode("latin-1")
                for name, value in scope.get("headers", [])
                if name == FORWARDED_FOR
            ]
            found = client_address(host, ", ".join(values) if values else None, self.trusted)
            if found is not None and found != host:
                scope = {**scope, "client": (found, 0)}
        await self.app(scope, receive, send)
