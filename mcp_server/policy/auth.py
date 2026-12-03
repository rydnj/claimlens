"""Access-token verification, control 1 (POLICY.md section 10).

The MCP server is an OAuth 2.1 resource server. `JwtVerifier` implements the SDK's
`TokenVerifier`: it accepts a bearer token only if it is a JWT access token
(`typ: at+jwt`, or the provider's `token_use = access`) signed with RS256 by an RSA key
or ES256 by a P-256 key from the issuer's JWKS, never `none` or an HMAC algorithm, with
this server's issuer and audience (RFC 8707), unexpired and in force within 30 seconds of
clock skew, with a subject, and with exactly one of the three role names in the
configured role claim. Anything else verifies as nothing, which the SDK answers with 401.

A token without the `claimlens.query` scope still verifies, carrying the scopes it has,
so the SDK's `RequireAuthMiddleware` answers 403 `insufficient_scope` (section 10).

The role comes only from this verified claim. `principal_from` turns the SDK's
`AccessToken` into the `Principal` the policy layer works with.
"""

from __future__ import annotations

import json
import os
import stat
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import jwt
from mcp.server.auth.provider import AccessToken

from mcp_server.policy.roles import Role

SCOPE = "claimlens.query"
CLOCK_SKEW_S = 30
DEFAULT_ROLE_CLAIM = "claimlens_role"
ACCESS_TOKEN_TYPES = frozenset({"at+jwt", "application/at+jwt"})
REQUIRED_CLAIMS = ("exp", "iss", "aud", "sub")


@dataclass(frozen=True)
class Principal:
    """The verified caller: who, in which role, through which client, with which scopes."""

    subject: str
    role: Role
    client_id: str
    scopes: frozenset[str]


class Jwks:
    """The issuer's public signing keys, by key id, each with the one algorithm it may
    sign with: RS256 for RSA keys and ES256 for P-256 keys. Other keys sign nothing."""

    def __init__(self, document: Mapping[str, Any]) -> None:
        self._keys: dict[str, tuple[Any, str | None]] = {}
        for entry in document.get("keys", []):
            if "d" in entry:
                raise ValueError("the key set holds a private key; publish public keys only")
            kid = entry.get("kid")
            if not isinstance(kid, str) or not kid:
                raise ValueError("every signing key needs a key id")
            if entry.get("use", "sig") != "sig":
                continue
            if kid in self._keys:
                raise ValueError(f"key id {kid} appears twice")
            self._keys[kid] = (jwt.PyJWK(dict(entry)).key, _algorithm_for(entry))

    @classmethod
    def from_file(cls, path: Path) -> Jwks:
        """Load the key set from a file other accounts cannot change: whoever can write
        it can add a key and mint a token for any role. The mode is checked on POSIX; on
        Windows the dev issuer writes the file for its owner alone."""
        if os.name != "nt" and path.stat().st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            raise ValueError(f"{path} can be changed by other accounts; run chmod go-w on it")
        return cls(json.loads(path.read_text(encoding="utf-8")))

    def signing_key(self, kid: str) -> tuple[Any, str] | None:
        """The key with this id and its algorithm, if it may sign at all."""
        found = self._keys.get(kid)
        if found is None or found[1] is None:
            return None
        return found[0], found[1]


def _algorithm_for(entry: Mapping[str, Any]) -> str | None:
    if entry.get("kty") == "RSA":
        return "RS256"
    if entry.get("kty") == "EC" and entry.get("crv") == "P-256":
        return "ES256"
    return None


class JwtVerifier:
    """Verifies access tokens for one issuer and one audience (this server's URL)."""

    def __init__(
        self,
        *,
        issuer: str,
        audience: str,
        jwks: Jwks,
        role_claim: str = DEFAULT_ROLE_CLAIM,
        leeway_s: int = CLOCK_SKEW_S,
    ) -> None:
        self.issuer = issuer
        self.audience = audience
        self.jwks = jwks
        self.role_claim = role_claim
        self.leeway_s = leeway_s

    async def verify_token(self, token: str) -> AccessToken | None:
        """The SDK's entry point. Verification is local computation, so it runs inline."""
        return self.verify(token)

    def verify(self, token: str) -> AccessToken | None:
        """The token's access information, or None if it must be refused."""
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            return None
        kid = header.get("kid")
        found = self.jwks.signing_key(kid) if isinstance(kid, str) else None
        if found is None or header.get("alg") != found[1]:
            return None
        key, algorithm = found
        try:
            claims: dict[str, Any] = jwt.decode(
                token,
                key,
                algorithms=[algorithm],
                audience=self.audience,
                issuer=self.issuer,
                leeway=self.leeway_s,
                options={"require": list(REQUIRED_CLAIMS)},
            )
        except jwt.PyJWTError:
            return None
        role = _single_role(claims.get(self.role_claim))
        if role is None or not _is_access_token(header, claims):
            return None
        subject = claims["sub"]
        if not isinstance(subject, str) or not subject:
            return None
        client_id = claims.get("client_id") or claims.get("azp") or subject
        return AccessToken(
            token=token,
            client_id=str(client_id),
            scopes=_scopes(claims),
            # The SDK refuses a token once expires_at has passed, with no leeway of its
            # own, so it is told the end of the leeway this check allowed.
            expires_at=int(claims["exp"]) + self.leeway_s,
            resource=self.audience,
            subject=subject,
            claims={"iss": claims["iss"], "role": role.value},
        )


def _single_role(value: object) -> Role | None:
    if isinstance(value, list) and len(value) == 1:
        value = value[0]
    if not isinstance(value, str):
        return None
    try:
        return Role(value)
    except ValueError:
        return None


def _is_access_token(header: Mapping[str, Any], claims: Mapping[str, Any]) -> bool:
    declared_use = claims.get("token_use")  # Cognito's marker: "access" or "id"
    if declared_use is not None:
        return bool(declared_use == "access")
    return str(header.get("typ", "")).lower() in ACCESS_TOKEN_TYPES


def _scopes(claims: Mapping[str, Any]) -> list[str]:
    scope = claims.get("scope")
    if isinstance(scope, str):
        found = scope.split()
    else:
        scp = claims.get("scp")
        found = [s for s in scp if isinstance(s, str)] if isinstance(scp, list) else []
    return list(dict.fromkeys(found))


def principal_from(token: AccessToken | None) -> Principal | None:
    """The principal of a token this module verified, or None."""
    if token is None or not token.subject or token.claims is None:
        return None
    role = _single_role(token.claims.get("role"))
    if role is None:
        return None
    return Principal(
        subject=token.subject,
        role=role,
        client_id=token.client_id,
        scopes=frozenset(token.scopes),
    )
