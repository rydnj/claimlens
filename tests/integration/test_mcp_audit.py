"""The audit log at dispatch (POLICY.md section 9, control 7).

Every request that reaches the MCP endpoint writes one event: successful calls,
rejections, blocks, unknown tools and refused tokens. If the event cannot be written,
the call fails closed and its result is dropped.
"""

from __future__ import annotations

import json
from typing import Any, cast

import httpx2
import pytest
from mcp.shared.exceptions import MCPError
from mcp_types import RequestParamsMeta

from mcp_server.db import AuditUnavailableError
from mcp_server.policy.roles import Role
from mcp_server.server import CORRELATION_META, QUESTION_META
from tests.integration.conftest import (
    BodyRewrite,
    RunningServer,
    audit_events,
    connect,
    database_now,
    events_since,
    new_subject,
    unwrap,
)

pytestmark = pytest.mark.anyio

COUNT_BY_PAYER = "SELECT payer_key, count(*) AS claims FROM claims GROUP BY 1 ORDER BY 1"
REPLACED = chr(0xFFFD)  # what text the log cannot hold becomes
SPOOFED = "203.0.113.7"  # a documentation address (RFC 5737), claimed in X-Forwarded-For


def calls(subject: str) -> list[dict[str, Any]]:
    return [event for event in audit_events(subject) if event["method"] == "tools/call"]


async def test_a_call_writes_one_event_with_everything_it_did(server: RunningServer) -> None:
    subject = new_subject()
    meta = cast(
        RequestParamsMeta,
        {QUESTION_META: "How many claims per payer?", CORRELATION_META: "corr-1"},
    )
    arguments = {"sql": COUNT_BY_PAYER, "purpose": "claims per payer"}
    async with connect(server, server.token(Role.ANALYST, subject=subject)) as client:
        result = await client.call_tool("run_readonly_sql", arguments, meta=meta)
    data = result.structured_content
    assert data is not None
    (event,) = calls(subject)
    assert event["event_id"] == data["audit_id"]
    assert {key: event[key] for key in ("role", "tool", "outcome", "reason", "hits")} == {
        "role": "analyst",
        "tool": "run_readonly_sql",
        "outcome": "ok",
        "reason": None,
        "hits": None,
    }
    assert event["arguments"] == arguments
    assert event["claimed_question"] == "How many claims per payer?"
    assert event["correlation_id"] == "corr-1"
    assert event["submitted_sql"] == COUNT_BY_PAYER
    assert event["executed_sql"] == data["executed_sql"]
    assert event["row_count"] == data["row_count"]
    assert event["patient_keys"] is None
    assert event["client_address"] == "127.0.0.1"
    assert event["request_id"] is not None
    assert event["duration_ms"] >= 0
    others = [e for e in audit_events(subject) if e["method"] != "tools/call"]
    assert others  # discovery and the tool list are audited too
    assert all(e["outcome"] == "ok" and e["role"] == "analyst" for e in others)


async def test_the_patient_keys_a_result_returned_are_recorded(server: RunningServer) -> None:
    subject = new_subject()
    sql = "SELECT patient_key, charges FROM claims ORDER BY claim_key LIMIT 5"
    async with connect(server, server.token(Role.ANALYST, subject=subject)) as client:
        result = await client.call_tool("run_readonly_sql", {"sql": sql})
    assert result.structured_content is not None
    returned = list(dict.fromkeys(row[0] for row in result.structured_content["rows"]))
    (event,) = calls(subject)
    assert event["patient_keys"] == returned


# The reviewer's queries (DECISIONS.md D89). Whatever a key column is called or however
# it is wrapped, the keys it shows are recorded; a column that computes a new value from
# keys is refused before the query runs.
RECORDED = [
    ("SELECT max(patient_key) FROM claims", 0),
    ('SELECT patient_key AS "Who" FROM claims ORDER BY claim_key LIMIT 50', 0),
    (
        "SELECT count(*) AS k, patient_key AS k FROM claims GROUP BY patient_key"
        " ORDER BY 2 LIMIT 50",
        1,
    ),
    (
        "SELECT CAST(patient_key AS double precision) AS patient_key FROM claims"
        " ORDER BY claim_key LIMIT 50",
        0,
    ),
]
TRANSFORMED = [
    "SELECT patient_key + 0 FROM claims ORDER BY claim_key LIMIT 50",
    "SELECT string_agg(patient_key::text, ',') FROM patients",
    "SELECT sum(patient_key) FROM claims GROUP BY patient_key ORDER BY 1 LIMIT 50",
]


@pytest.mark.parametrize(("sql", "column"), RECORDED)
async def test_keys_are_recorded_whatever_their_column_is_called(
    server: RunningServer, sql: str, column: int
) -> None:
    subject = new_subject()
    async with connect(server, server.token(Role.SUPERVISOR, subject=subject)) as client:
        result = await client.call_tool("run_readonly_sql", {"sql": sql})
    data = result.structured_content
    assert data is not None
    shown = list(dict.fromkeys(int(row[column]) for row in data["rows"]))
    assert shown
    (event,) = calls(subject)
    assert event["patient_keys"] == shown


@pytest.mark.parametrize("sql", TRANSFORMED)
async def test_a_query_computing_values_from_keys_is_refused_unrun(
    server: RunningServer, sql: str
) -> None:
    subject = new_subject()
    async with connect(server, server.token(Role.SUPERVISOR, subject=subject)) as client:
        result = await client.call_tool("run_readonly_sql", {"sql": sql})
    assert result.is_error
    assert unwrap(result)["error"]["code"] == "patient_key_transformed"
    (event,) = calls(subject)
    assert (event["outcome"], event["reason"]) == ("rejected", "patient_key_transformed")
    assert event["submitted_sql"] == sql
    assert (event["executed_sql"], event["row_count"], event["patient_keys"]) == (None, None, None)


async def test_text_the_log_cannot_hold_still_leaves_an_event(server: RunningServer) -> None:
    # JSON can escape a lone surrogate, which no UTF-8 text column can store; the server
    # parses request bodies with json.loads, which accepts it.
    subject = new_subject()
    marker = "MARK-LONE-SURROGATE"
    meta = cast(RequestParamsMeta, {QUESTION_META: f"who {marker}?"})
    rewrite = BodyRewrite(marker.encode(), rb"\ud800")
    token = server.token(Role.ANALYST, subject=subject)
    async with connect(server, token, transport=rewrite) as client:
        answered = await client.call_tool("run_readonly_sql", {"sql": "SELECT 1 AS one"}, meta=meta)
        refused = await client.call_tool(
            "run_readonly_sql", {"sql": "SELECT 1 AS one", "purpose": f"a {marker} test"}
        )
    assert not answered.is_error
    assert unwrap(refused)["error"]["code"] == "invalid_arguments"  # not text pydantic reads
    first, second = calls(subject)
    assert (first["outcome"], first["claimed_question"]) == ("ok", f"who {REPLACED}?")
    assert (second["outcome"], second["reason"]) == ("rejected", "invalid_arguments")
    assert second["arguments"]["purpose"] == f"a {REPLACED} test"


async def test_numbers_json_cannot_hold_still_leave_an_event(server: RunningServer) -> None:
    # json.loads also reads NaN and Infinity, which a jsonb column refuses.
    subject = new_subject()
    arguments = {"sql": "SELECT 1 AS one", "purpose": "MARK-NAN"}
    rewrite = BodyRewrite(b'"MARK-NAN"', b"[NaN, Infinity]")
    token = server.token(Role.ANALYST, subject=subject)
    async with connect(server, token, transport=rewrite) as client:
        result = await client.call_tool("run_readonly_sql", arguments)
    assert unwrap(result)["error"]["code"] == "invalid_arguments"
    (event,) = calls(subject)
    assert event["arguments"]["purpose"] == ["NaN", "Infinity"]
    assert (event["outcome"], event["reason"]) == ("rejected", "invalid_arguments")


async def test_refusals_are_recorded_with_their_reason(server: RunningServer) -> None:
    subject = new_subject()
    async with connect(server, server.token(Role.SALES, subject=subject)) as client:
        await client.call_tool("run_readonly_sql", {"sql": "SELECT * FROM raw.patients"})
        await client.call_tool("explain_sql", {"sql": "SELECT * FROM claims_summary"})
        await client.call_tool("run_readonly_sql", {"sql": "SELECT 1", "role": "analyst"})
    assert [(e["tool"], e["outcome"], e["reason"]) for e in calls(subject)] == [
        ("run_readonly_sql", "rejected", "schema_not_allowed"),
        ("explain_sql", "rejected", "unknown_tool"),
        ("run_readonly_sql", "rejected", "invalid_arguments"),
    ]


async def test_a_block_is_recorded_with_its_hits(server: RunningServer) -> None:
    subject = new_subject()
    sql = "SELECT name FROM providers WHERE name LIKE 'Dr. Cal Reyes (ref %'"
    async with connect(server, server.token(Role.SUPERVISOR, subject=subject)) as client:
        await client.call_tool("run_readonly_sql", {"sql": sql})
    (event,) = calls(subject)
    assert (event["outcome"], event["reason"], event["hits"]) == (
        "blocked",
        "identifier_match",
        ["ssn", "ssn_pattern"],
    )
    assert event["row_count"] == 1


async def test_an_unknown_method_is_recorded_once(server: RunningServer) -> None:
    # The protocol answers it with HTTP 404; the HTTP layer must not record it again.
    subject = new_subject()
    async with connect(server, server.token(Role.ANALYST, subject=subject)) as client:
        with pytest.raises(MCPError):
            await client.list_prompts()
    refused = [e for e in audit_events(subject) if e["method"] in ("prompts/list", "HTTP POST")]
    assert [(e["method"], e["outcome"], e["reason"]) for e in refused] == [
        ("prompts/list", "rejected", "method_not_found")
    ]


async def test_arguments_that_are_not_an_object_are_recorded_once_as_sent(
    server: RunningServer,
) -> None:
    subject = new_subject()
    rewrite = BodyRewrite(b'{"m":"MARK-ARGS"}', b"[1,2]")
    token = server.token(Role.ANALYST, subject=subject)
    async with connect(server, token, transport=rewrite) as client:
        with pytest.raises(MCPError):
            await client.call_tool("run_readonly_sql", {"m": "MARK-ARGS"})
    refused = [e for e in audit_events(subject) if e["method"] in ("tools/call", "HTTP POST")]
    assert [(e["method"], e["outcome"], e["reason"], e["arguments"]) for e in refused] == [
        ("tools/call", "rejected", "invalid_params", {"_raw": [1, 2]})
    ]


# Events of refused requests carry no subject and nothing of the request, so these
# tests pick them by time from a table that other clients of the database write to as
# well: they check every match rather than expect exactly one.
async def test_a_request_without_a_token_is_recorded_without_a_subject(
    server: RunningServer,
) -> None:
    since = database_now()
    async with httpx2.AsyncClient(timeout=30) as http:
        response = await http.post(
            server.url,
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={"Accept": "application/json, text/event-stream"},
        )
    assert response.status_code == 401
    events = [e for e in events_since(since, method="HTTP POST") if e["reason"] == "missing_token"]
    assert events
    assert {(e["outcome"], e["subject"], e["role"]) for e in events} == {
        ("unauthenticated", None, None)
    }
    assert any(e["client_address"] == "127.0.0.1" for e in events)


# Nothing in front of the server is trusted to say who the client is, so a request
# cannot choose the address its event records, or dodge the per-address cap on the
# events of refused requests by claiming a new address each time.
async def test_a_refused_request_cannot_claim_another_address(server: RunningServer) -> None:
    since = database_now()
    async with httpx2.AsyncClient(timeout=30) as http:
        response = await http.post(
            server.url,
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={"Accept": "application/json, text/event-stream", "X-Forwarded-For": SPOOFED},
        )
    assert response.status_code == 401
    events = [e for e in events_since(since, method="HTTP POST") if e["reason"] == "missing_token"]
    assert any(e["client_address"] == "127.0.0.1" for e in events)
    assert all(e["client_address"] != SPOOFED for e in events)


async def test_a_call_cannot_claim_another_address(server: RunningServer) -> None:
    subject = new_subject()
    token = server.token(Role.ANALYST, subject=subject)
    async with connect(server, token, headers={"X-Forwarded-For": SPOOFED}) as client:
        await client.call_tool("describe_schema", {})
    events = audit_events(subject)
    assert any(e["tool"] == "describe_schema" for e in events)
    assert {e["client_address"] for e in events} == {"127.0.0.1"}


async def test_a_token_without_the_scope_is_recorded_with_its_subject(
    server: RunningServer,
) -> None:
    subject = new_subject()
    token = server.token(Role.ANALYST, subject=subject, scope="openid")
    async with httpx2.AsyncClient(timeout=30) as http:
        response = await http.post(
            server.url,
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={
                "Accept": "application/json, text/event-stream",
                "Authorization": f"Bearer {token}",
            },
        )
    assert response.status_code == 403
    (event,) = audit_events(subject)
    assert (event["outcome"], event["reason"], event["role"]) == (
        "unauthenticated",
        "insufficient_scope",
        "analyst",
    )
    assert token not in json.dumps(event)  # tokens are never logged


async def test_a_call_fails_closed_when_its_event_cannot_be_written(
    server: RunningServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    subject = new_subject()

    def refuse(_: object) -> None:
        raise AuditUnavailableError("the audit log could not be written (OperationalError)")

    async with connect(server, server.token(Role.ANALYST, subject=subject)) as client:
        monkeypatch.setattr(server.services.audit, "append", refuse)
        with pytest.raises(MCPError) as raised:
            await client.call_tool("run_readonly_sql", {"sql": COUNT_BY_PAYER})
        monkeypatch.undo()
        after = await client.call_tool("describe_schema", {})
    assert "audit" in raised.value.error.message
    assert raised.value.error.data is None
    assert not after.is_error
    assert unwrap(after)["role"] == "analyst"
    assert calls(subject)[-1]["tool"] == "describe_schema"
    assert all(e["tool"] != "run_readonly_sql" for e in calls(subject))
