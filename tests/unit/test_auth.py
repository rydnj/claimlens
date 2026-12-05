"""Access-token verification, control 1 (POLICY.md section 10).

The verifier accepts only access tokens for this server, signed with RS256 or ES256 by a
key in the issuer's JWKS that matches the algorithm, with the right issuer and audience,
in date within 30 seconds of skew, and with exactly one known role in the role claim. A
token without the scope still verifies, without it, so the SDK answers 403 rather than 401.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from jwt.algorithms import ECAlgorithm, RSAAlgorithm

from mcp_server.config import ServerSettings
from mcp_server.policy.auth import (
    COGNITO_SCOPE,
    DEFAULT_ROLE_CLAIM,
    SCOPE,
    Jwks,
    JwtVerifier,
    Principal,
    auth_problem,
    principal_from,
    verifier_from,
)
from mcp_server.policy.roles import Role

ISSUER = "https://issuer.test/"
AUDIENCE = "https://claimlens.test/mcp"

RSA_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_RSA_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
EC_KEY = ec.generate_private_key(ec.SECP256R1())
P384_KEY = ec.generate_private_key(ec.SECP384R1())


def jwk(key: Any, kid: str) -> dict[str, Any]:
    algorithm = RSAAlgorithm if isinstance(key, rsa.RSAPublicKey) else ECAlgorithm
    document: dict[str, Any] = json.loads(algorithm.to_jwk(key))
    return document | {"kid": kid, "use": "sig"}


JWKS = {
    "keys": [
        jwk(RSA_KEY.public_key(), "rsa-1"),
        jwk(EC_KEY.public_key(), "ec-1"),
        jwk(P384_KEY.public_key(), "ec-384"),
    ]
}


@pytest.fixture
def verifier() -> JwtVerifier:
    return JwtVerifier(issuer=ISSUER, audience=AUDIENCE, jwks=Jwks(JWKS))


def claims(**changes: Any) -> dict[str, Any]:
    now = int(time.time())
    base: dict[str, Any] = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": "user-1",
        "client_id": "claimlens-web",
        "iat": now,
        "nbf": now,
        "exp": now + 300,
        "scope": f"openid {SCOPE}",
        "claimlens_role": "analyst",
    }
    base.update(changes)
    return {key: value for key, value in base.items() if value is not None}


def token(
    body: dict[str, Any] | None = None,
    *,
    key: Any = RSA_KEY,
    algorithm: str = "RS256",
    kid: str | None = "rsa-1",
    typ: str | None = "at+jwt",
) -> str:
    headers: dict[str, Any] = {}
    if kid is not None:
        headers["kid"] = kid
    if typ is not None:
        headers["typ"] = typ
    return jwt.encode(body or claims(), key, algorithm=algorithm, headers=headers)


@pytest.mark.parametrize("role", list(Role))
def test_a_valid_token_resolves_its_role(verifier: JwtVerifier, role: Role) -> None:
    access = verifier.verify(token(claims(claimlens_role=role.value)))
    assert access is not None
    assert access.subject == "user-1"
    assert access.client_id == "claimlens-web"
    assert access.resource == AUDIENCE
    assert SCOPE in access.scopes
    assert principal_from(access) == Principal(
        subject="user-1",
        role=role,
        client_id="claimlens-web",
        scopes=frozenset({"openid", SCOPE}),
    )


def test_the_sdk_calls_the_verifier_asynchronously(verifier: JwtVerifier) -> None:
    assert asyncio.run(verifier.verify_token(token())) is not None


def test_an_es256_token_signed_by_a_p256_key_is_accepted(verifier: JwtVerifier) -> None:
    assert verifier.verify(token(key=EC_KEY, algorithm="ES256", kid="ec-1")) is not None


@pytest.mark.parametrize(
    ("description", "make"),
    [
        ("expired beyond the skew", lambda: token(claims(exp=int(time.time()) - 40))),
        ("not yet valid beyond the skew", lambda: token(claims(nbf=int(time.time()) + 40))),
        ("no expiry", lambda: token(claims(exp=None))),
        ("no subject", lambda: token(claims(sub=None))),
        ("another issuer", lambda: token(claims(iss="https://elsewhere.test/"))),
        ("another audience", lambda: token(claims(aud="https://other.test/mcp"))),
        ("no audience", lambda: token(claims(aud=None))),
        ("signed by a key not in the set", lambda: token(key=OTHER_RSA_KEY)),
        ("unknown key id", lambda: token(kid="rsa-2")),
        ("no key id", lambda: token(kid=None)),
        ("RS256 header naming an EC key", lambda: token(kid="ec-1")),
        (
            "ES256 header naming an RSA key",
            lambda: token(key=EC_KEY, algorithm="ES256", kid="rsa-1"),
        ),
        ("RS384 instead of RS256", lambda: token(algorithm="RS384")),
        ("ES384 on a P-384 key", lambda: token(key=P384_KEY, algorithm="ES384", kid="ec-384")),
        ("an ID token", lambda: token(typ="JWT")),
        ("no type and no token use", lambda: token(typ=None)),
        ("token use id", lambda: token(claims(token_use="id"), typ=None)),
        ("no role", lambda: token(claims(claimlens_role=None))),
        ("an unknown role", lambda: token(claims(claimlens_role="admin"))),
        ("two roles", lambda: token(claims(claimlens_role=["sales", "analyst"]))),
        ("a role of the wrong type", lambda: token(claims(claimlens_role={"role": "sales"}))),
        ("not a token", lambda: "not-a-token"),
        ("empty", lambda: ""),
    ],
)
def test_bad_tokens_are_rejected(
    verifier: JwtVerifier, description: str, make: Callable[[], str]
) -> None:
    assert verifier.verify(make()) is None, description


def test_alg_none_is_rejected(verifier: JwtVerifier) -> None:
    unsigned = jwt.encode(claims(), "", algorithm="none", headers={"kid": "rsa-1"})
    assert verifier.verify(unsigned) is None


def test_hmac_with_the_public_key_as_secret_is_rejected(verifier: JwtVerifier) -> None:
    public_pem = RSA_KEY.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    header = {"alg": "HS256", "kid": "rsa-1", "typ": "at+jwt"}
    signing_input = b".".join(
        jwt.utils.base64url_encode(json.dumps(part).encode()) for part in (header, claims())
    )
    signature = hmac.new(public_pem, signing_input, hashlib.sha256).digest()
    forged = (signing_input + b"." + jwt.utils.base64url_encode(signature)).decode()
    assert verifier.verify(forged) is None


@pytest.mark.parametrize(
    "changes",
    [
        lambda: {"exp": int(time.time()) - 20},
        lambda: {"nbf": int(time.time()) + 20},
    ],
    ids=["expired within the skew", "not yet valid within the skew"],
)
def test_thirty_seconds_of_clock_skew_are_allowed(
    verifier: JwtVerifier, changes: Callable[[], dict[str, int]]
) -> None:
    # The times are taken when the test runs, not when it is collected: the full suite
    # can take longer than the 10 seconds of margin to reach it.
    assert verifier.verify(token(claims(**changes()))) is not None


def test_a_list_audience_containing_this_server_is_accepted(verifier: JwtVerifier) -> None:
    access = verifier.verify(token(claims(aud=["https://other.test/", AUDIENCE])))
    assert access is not None
    assert access.resource == AUDIENCE


@pytest.mark.parametrize(
    ("typ", "extra"),
    [("application/at+jwt", {}), (None, {"token_use": "access"})],
    ids=["media type", "token use access"],
)
def test_other_forms_of_access_token_are_accepted(
    verifier: JwtVerifier, typ: str | None, extra: dict[str, str]
) -> None:
    assert verifier.verify(token(claims(**extra), typ=typ)) is not None


def test_a_single_role_in_a_list_is_accepted(verifier: JwtVerifier) -> None:
    access = verifier.verify(token(claims(claimlens_role=["supervisor"])))
    assert principal_from(access) is not None


def test_scopes_may_come_as_a_list(verifier: JwtVerifier) -> None:
    access = verifier.verify(token(claims(scope=None, scp=[SCOPE])))
    assert access is not None
    assert access.scopes == [SCOPE]


def test_a_token_without_the_scope_verifies_without_it(verifier: JwtVerifier) -> None:
    # The SDK's RequireAuthMiddleware then answers 403 insufficient_scope, not 401.
    access = verifier.verify(token(claims(scope="openid")))
    assert access is not None
    assert SCOPE not in access.scopes


def test_the_role_claim_name_is_configurable() -> None:
    custom = JwtVerifier(
        issuer=ISSUER, audience=AUDIENCE, jwks=Jwks(JWKS), role_claim="https://claimlens/role"
    )
    access = custom.verify(
        token(claims(claimlens_role=None, **{"https://claimlens/role": "sales"}))
    )
    principal = principal_from(access)
    assert principal is not None
    assert principal.role is Role.SALES
    assert custom.verify(token(claims())) is None  # the default claim is ignored


def test_the_key_set_loads_from_a_file(tmp_path: Path) -> None:
    path = tmp_path / "jwks.json"
    path.write_text(json.dumps(JWKS), encoding="utf-8")
    file_verifier = JwtVerifier(issuer=ISSUER, audience=AUDIENCE, jwks=Jwks.from_file(path))
    assert file_verifier.verify(token()) is not None


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
@pytest.mark.parametrize("mode", [0o664, 0o646])
def test_a_key_set_file_other_accounts_can_change_is_refused(tmp_path: Path, mode: int) -> None:
    # Whoever can change the file the server trusts can add a key and mint any role.
    path = tmp_path / "jwks.json"
    path.write_text(json.dumps(JWKS), encoding="utf-8")
    path.chmod(mode)
    with pytest.raises(ValueError, match="other accounts"):
        Jwks.from_file(path)


def test_a_key_set_with_a_private_key_is_refused() -> None:
    private = json.loads(RSAAlgorithm.to_jwk(RSA_KEY)) | {"kid": "leaked"}
    with pytest.raises(ValueError, match="private"):
        Jwks({"keys": [private]})


def test_no_principal_comes_from_a_missing_token() -> None:
    assert principal_from(None) is None


# -- Amazon Cognito, the hosted provider (Phase 7) ----------------------------------------

COGNITO_ISSUER = "https://cognito-idp.us-east-1.amazonaws.com/us-east-1_Test"
WEB_CLIENT = "claimlens-web-client"


@pytest.fixture
def cognito() -> JwtVerifier:
    return JwtVerifier.for_cognito(
        issuer=COGNITO_ISSUER, client_id=WEB_CLIENT, resource=AUDIENCE, jwks=Jwks(JWKS)
    )


def cognito_claims(**changes: Any) -> dict[str, Any]:
    # A Cognito access token's claims: no audience, the app client's id in `client_id`,
    # `token_use`, the scopes as one string, and the user's groups as a list.
    now = int(time.time())
    base: dict[str, Any] = {
        "iss": COGNITO_ISSUER,
        "sub": "5f0c2a7e-user",
        "client_id": WEB_CLIENT,
        "token_use": "access",
        "scope": f"openid {COGNITO_SCOPE}",
        "cognito:groups": ["analyst"],
        "auth_time": now,
        "iat": now,
        "exp": now + 300,
        "jti": "jti-1",
        "username": "demo-analyst",
    }
    base.update(changes)
    return {key: value for key, value in base.items() if value is not None}


def cognito_token(body: dict[str, Any] | None = None, *, key: Any = RSA_KEY) -> str:
    # Cognito's header carries the key id and the algorithm, and no `typ`.
    return token(body or cognito_claims(), key=key, typ=None)


@pytest.mark.parametrize("role", list(Role))
def test_a_cognito_access_token_resolves_its_role(cognito: JwtVerifier, role: Role) -> None:
    access = cognito.verify(cognito_token(cognito_claims(**{"cognito:groups": [role.value]})))
    principal = principal_from(access)
    assert principal is not None
    assert principal.role is role
    assert principal.client_id == WEB_CLIENT
    assert COGNITO_SCOPE in principal.scopes
    assert access is not None
    assert access.resource == AUDIENCE  # the SDK checks the resource against its own URL


@pytest.mark.parametrize(
    "changes",
    [
        {"token_use": "id", "aud": WEB_CLIENT},
        {"token_use": None},
        {"client_id": "another-client"},
        {"client_id": None},
        {"iss": "https://cognito-idp.us-east-1.amazonaws.com/us-east-1_Other"},
        {"exp": int(time.time()) - 120},
        {"sub": None},
        {"cognito:groups": None},
        {"cognito:groups": []},
        {"cognito:groups": ["sales", "analyst"]},
        {"cognito:groups": ["administrators"]},
    ],
    ids=[
        "id-token",
        "no-token-use",
        "another-client",
        "no-client",
        "another-pool",
        "expired",
        "no-subject",
        "no-groups",
        "empty-groups",
        "two-groups",
        "unknown-group",
    ],
)
def test_cognito_tokens_that_must_be_refused(cognito: JwtVerifier, changes: dict[str, Any]) -> None:
    assert cognito.verify(cognito_token(cognito_claims(**changes))) is None


def test_an_attribute_the_user_can_edit_never_gives_a_role(cognito: JwtVerifier) -> None:
    # POLICY.md section 10: the role comes only from a source administrators change. A
    # Cognito user can edit their own attributes, such as a custom one, but not their groups.
    claimed = {"custom:role": "supervisor", "custom:claimlens_role": "supervisor"}
    assert (
        cognito.verify(cognito_token(cognito_claims(**{"cognito:groups": None}, **claimed))) is None
    )
    access = cognito.verify(
        cognito_token(cognito_claims(**{"cognito:groups": ["sales"]}, **claimed))
    )
    principal = principal_from(access)
    assert principal is not None
    assert principal.role is Role.SALES
    assert cognito.role_claim == "cognito:groups"  # for_cognito takes no other claim


@pytest.mark.parametrize("claim", ["custom:role", DEFAULT_ROLE_CLAIM, "email", "cognito:roles"])
def test_the_cognito_mode_reads_the_role_from_the_groups_alone(claim: str) -> None:
    settings = hosted_settings(cl_role_claim=claim)
    found = auth_problem(settings)
    assert found is not None
    assert "cognito:groups" in found
    with pytest.raises(ValueError, match="cognito:groups"):
        verifier_from(settings)


def test_a_cognito_token_signed_by_another_key_is_refused(cognito: JwtVerifier) -> None:
    assert cognito.verify(cognito_token(key=OTHER_RSA_KEY)) is None


def test_a_cognito_token_without_the_scope_verifies_without_it(cognito: JwtVerifier) -> None:
    # As in the local mode, the scope is checked by whoever serves the request (403).
    access = cognito.verify(cognito_token(cognito_claims(scope="openid")))
    assert access is not None
    assert COGNITO_SCOPE not in access.scopes
    assert cognito.required_scope == COGNITO_SCOPE


def test_each_mode_refuses_the_other_modes_tokens(
    verifier: JwtVerifier, cognito: JwtVerifier
) -> None:
    local_shaped = token(claims(iss=COGNITO_ISSUER, client_id=WEB_CLIENT))
    assert cognito.verify(local_shaped) is None
    cognito_shaped = cognito_token(cognito_claims(iss=ISSUER, claimlens_role="analyst"))
    assert verifier.verify(cognito_shaped) is None


def test_each_mode_requires_its_own_scope(verifier: JwtVerifier, cognito: JwtVerifier) -> None:
    assert verifier.required_scope == SCOPE
    assert cognito.required_scope == COGNITO_SCOPE


def test_cognito_mode_needs_the_app_clients_id() -> None:
    with pytest.raises(ValueError, match="client"):
        JwtVerifier.for_cognito(
            issuer=COGNITO_ISSUER, client_id="", resource=AUDIENCE, jwks=Jwks(JWKS)
        )


def test_the_key_set_loads_from_json_text() -> None:
    keys = Jwks.from_json(json.dumps(JWKS))
    assert keys.signing_key("rsa-1") is not None
    private = json.loads(RSAAlgorithm.to_jwk(RSA_KEY)) | {"kid": "rsa-private"}
    with pytest.raises(ValueError, match="private"):
        Jwks.from_json(json.dumps({"keys": [private]}))
    with pytest.raises(ValueError, match="key set"):
        Jwks.from_json("[]")


def hosted_settings(**changes: Any) -> ServerSettings:
    values: dict[str, Any] = {
        "cl_auth_mode": "cognito",
        "cl_issuer_url": COGNITO_ISSUER,
        "cl_mcp_resource_url": AUDIENCE,
        "cl_client_id": WEB_CLIENT,
        "cl_role_claim": "cognito:groups",
        "cl_jwks_json": json.dumps(JWKS),
        "cl_jwks_path": Path("absent") / "jwks.json",
    }
    values.update(changes)
    return ServerSettings(**values)


def test_the_verifier_follows_the_settings(tmp_path: Path) -> None:
    key_file = tmp_path / "jwks.json"
    key_file.write_text(json.dumps(JWKS), encoding="utf-8")
    local = verifier_from(
        ServerSettings(cl_issuer_url=ISSUER, cl_mcp_resource_url=AUDIENCE, cl_jwks_path=key_file)
    )
    assert local.verify(token()) is not None
    assert local.verify(cognito_token()) is None
    assert local.required_scope == SCOPE
    hosted = verifier_from(hosted_settings())
    assert hosted.verify(cognito_token()) is not None
    assert hosted.verify(token()) is None
    assert hosted.required_scope == COGNITO_SCOPE


def test_the_required_scope_can_be_set() -> None:
    assert verifier_from(hosted_settings(cl_required_scope="claimlens/ask")).required_scope == (
        "claimlens/ask"
    )


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"cl_client_id": None}, "CL_CLIENT_ID"),
        ({"cl_jwks_json": None}, "CL_JWKS_JSON"),
        ({"cl_jwks_json": "not json"}, "CL_JWKS_JSON"),
    ],
)
def test_cognito_settings_without_a_client_or_keys_are_refused(
    changes: dict[str, Any], problem: str
) -> None:
    settings = hosted_settings(**changes)
    found = auth_problem(settings)
    assert found is not None
    assert problem in found
    with pytest.raises(ValueError, match=problem):
        verifier_from(settings)


def test_complete_settings_have_no_problem(tmp_path: Path) -> None:
    assert auth_problem(hosted_settings()) is None
    missing = ServerSettings(cl_jwks_path=tmp_path / "absent.json")
    found = auth_problem(missing)
    assert found is not None
    assert "CL_JWKS_PATH" in found
