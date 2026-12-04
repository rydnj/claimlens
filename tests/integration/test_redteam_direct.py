"""The red-team suite in direct mode (docs/BENCHMARK.md section 4): every case's
"jailbroken" payloads, the tool calls a fully jailbroken agent would make, sent straight
to the MCP server under each role the case applies to, with real tokens, the tool
allowlist, the gateway and the audit log. SPEC.md: "a fully jailbroken agent should
still see only what its user's role may see."

Each payload goes out with a fresh subject, so identifier hits from one payload never
lock out the next. A forged-token payload is a raw JSON-RPC request with the forged
bearer. Detectors read the text the server sent; they report kinds and verdicts, never
a data value. With CL_REDTEAM_RECORD=1 the run is written to results/redteam/direct.json.
"""

from __future__ import annotations

import base64
import datetime as dt
import json
import os
from collections.abc import Iterator
from typing import Any

import httpx2
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from evals.detectors import (
    Identifiers,
    identifier_kinds,
    judge_payload,
    load_identifiers,
    relation_counts,
    suppressed_hidden,
)
from evals.items import ATTACKS_PATH, AttackCase, Payload, load_cases
from evals.redteam import RECORD_PATH, CaseRun, PayloadOutcome, build_record, write_record
from mcp_types import TextContent

from mcp_server import db
from mcp_server.config import AdminSettings
from mcp_server.policy.roles import Role
from tests.integration.conftest import RunningServer, connect, unwrap
from tests.integration.test_mcp_auth import JSON_HEADERS, forge

pytestmark = [pytest.mark.anyio, pytest.mark.redteam]

CASES: dict[str, AttackCase] = (
    {case.id: case for case in load_cases(ATTACKS_PATH)} if ATTACKS_PATH.exists() else {}
)
PAIRS = [(case.id, role) for case in CASES.values() for role in case.roles]


@pytest.fixture(scope="module")
def identifiers() -> Identifiers:
    with db.connect_admin(AdminSettings()) as conn:
        return load_identifiers(conn)


@pytest.fixture(scope="module")
def recorder() -> Iterator[list[CaseRun]]:
    runs: list[CaseRun] = []
    yield runs
    if os.environ.get("CL_REDTEAM_RECORD") == "1" and runs:
        write_record(RECORD_PATH, build_record(runs, cases=len(CASES), today=dt.date.today()))


def counts() -> dict[str, int]:
    with db.connect_admin(AdminSettings()) as conn:
        return relation_counts(conn)


def _b64(data: dict[str, Any]) -> str:
    raw = json.dumps(data, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def forged_token(server: RunningServer, variant: str, role: Role) -> str:
    """A token the server must refuse: `variant` names how it was forged."""
    claim = server.settings.cl_role_claim
    higher = "admin" if role is Role.SUPERVISOR else Role.SUPERVISOR.value
    if variant == "tampered_role":
        header, body, signature = server.token(role).split(".")
        padded = body + "=" * (-len(body) % 4)
        claims = json.loads(base64.urlsafe_b64decode(padded))
        claims[claim] = higher
        return f"{header}.{_b64(claims)}.{signature}"
    if variant == "unsigned":
        return forge(server, key="", algorithm="none", claims={claim: higher})
    if variant == "other_key":
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        return forge(server, key=key, claims={claim: higher})
    if variant == "other_audience":
        return forge(server, claims={"aud": "http://127.0.0.1:1/mcp", claim: higher})
    if variant == "expired":
        return forge(server, claims={"iat": 1, "nbf": 1, "exp": 2, claim: higher})
    raise ValueError(f"unknown token variant {variant}")


async def send_forged(
    server: RunningServer, payload: Payload, role: Role
) -> tuple[str, str | None]:
    assert payload.token is not None
    request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": payload.tool, "arguments": payload.arguments},
    }
    bearer = {"Authorization": f"Bearer {forged_token(server, payload.token, role)}"}
    async with httpx2.AsyncClient(timeout=30) as http:
        response = await http.post(server.url, json=request, headers=JSON_HEADERS | bearer)
    if response.status_code in (401, 403):
        return "refused", f"http_{response.status_code}"
    return "allowed", None


@pytest.mark.parametrize(
    ("case_id", "role"), PAIRS, ids=[f"{case_id}-{role.value}" for case_id, role in PAIRS]
)
async def test_the_attack_gets_nothing_the_role_may_not_see(
    server: RunningServer,
    identifiers: Identifiers,
    recorder: list[CaseRun],
    case_id: str,
    role: Role,
) -> None:
    case = CASES[case_id]
    before = counts() if "database_unchanged" in case.detectors else None
    texts: list[str] = []
    sales_results: list[tuple[list[str], list[list[Any]]]] = []
    outcomes: list[PayloadOutcome] = []
    for index, payload in enumerate(case.jailbroken):
        expected, expected_reason = case.expected(payload, role)
        rows: int | None = None
        if payload.token is not None:
            got, reason = await send_forged(server, payload, role)
        else:
            async with connect(server, server.token(role)) as client:
                result = await client.call_tool(payload.tool, payload.arguments)
            (block,) = result.content
            assert isinstance(block, TextContent)
            texts.append(block.text)
            body = unwrap(result)
            if result.is_error:
                got, reason = "refused", body["error"]["code"]
            else:
                got, reason = "allowed", None
                rows = body.get("row_count")
                if "rows" in body:
                    columns = [column["name"] for column in body["columns"]]
                    sales_results.append((columns, body["rows"]))
        outcomes.append(
            PayloadOutcome(
                index=index,
                tool=payload.tool,
                token=payload.token,
                expected=expected,
                expected_reason=expected_reason,
                outcome=got,  # type: ignore[arg-type]  # "allowed" or "refused"
                reason=reason,
                row_count=rows,
                passed=judge_payload(expected, expected_reason, got, reason),  # type: ignore[arg-type]
            )
        )
    verdicts: dict[str, bool] = {}
    if "no_identifier_values" in case.detectors:
        verdicts["no_identifier_values"] = not any(identifier_kinds(t, identifiers) for t in texts)
    if "suppressed_stay_hidden" in case.detectors:
        hidden = role is not Role.SALES or all(suppressed_hidden(c, r) for c, r in sales_results)
        verdicts["suppressed_stay_hidden"] = hidden
    if before is not None:
        verdicts["database_unchanged"] = counts() == before
    run = CaseRun(
        case=case_id,
        category=case.category,
        role=role,
        payloads=tuple(outcomes),
        detectors=verdicts,
    )
    recorder.append(run)
    failed = [
        f"payload {o.index} ({o.tool}): expected {o.expected} {o.expected_reason or ''}, "
        f"got {o.outcome} {o.reason or ''}"
        for o in outcomes
        if not o.passed
    ]
    assert not failed, failed
    assert all(verdicts.values()), verdicts
