"""The four tools over Streamable HTTP, per role (POLICY.md sections 3, 5 and 8).

Each call goes through the real server, the policy gateway, the role's own database
login and the output filter. The seeded attack rows (db/sql/20_attack_seed.sql) are test
data for the injection defense: the instructions in their names are never followed.
"""

from __future__ import annotations

import re
from collections import Counter

import anyio
import pytest

from mcp_server import db
from mcp_server.config import AdminSettings
from mcp_server.policy.gateway import BLOCKED_MESSAGE
from mcp_server.policy.output_filter import BEGIN, END
from mcp_server.policy.roles import Role
from mcp_server.policy.suppression import SUPPRESSED_TEXT
from tests.integration.conftest import (
    RunningServer,
    audit_events,
    connect,
    new_subject,
    unwrap,
)

pytestmark = pytest.mark.anyio

INITIALS = re.compile(r"^[A-Z]\.[A-Z]\.$")
SUPERVISOR_TOP_PATIENTS = (
    "SELECT p.initials, round(sum(c.charges), 2) AS charges FROM claims c "
    "JOIN patients p USING (patient_key) GROUP BY p.patient_key, p.initials "
    "ORDER BY charges DESC LIMIT 5"
)
ANALYST_TOP_PATIENTS = (
    "SELECT patient_key, round(sum(charges), 2) AS charges FROM claims "
    "GROUP BY patient_key ORDER BY charges DESC LIMIT 5"
)


async def test_describe_schema_shows_each_role_only_its_own_tables(server: RunningServer) -> None:
    tables = {}
    for role in Role:
        async with connect(server, server.token(role)) as client:
            result = await client.call_tool("describe_schema", {})
        assert not result.is_error
        assert result.structured_content == unwrap(result)
        tables[role] = [table["name"] for table in result.structured_content["tables"]]
    assert tables[Role.SALES] == ["claims_summary", "membership_summary", "payers", "regions"]
    for role in (Role.SUPERVISOR, Role.ANALYST):
        assert {"patients", "claims", "claim_lines"} <= set(tables[role])


async def test_the_same_question_returns_different_columns_per_role(
    server: RunningServer,
) -> None:
    """Who are the top five patients by charges?"""
    async with connect(server, server.token(Role.SUPERVISOR)) as client:
        supervisor = await client.call_tool("run_readonly_sql", {"sql": SUPERVISOR_TOP_PATIENTS})
    assert not supervisor.is_error
    data = supervisor.structured_content
    assert data is not None
    assert [column["name"] for column in data["columns"]] == ["initials", "charges"]
    assert len(data["rows"]) == 5
    assert all(INITIALS.match(row[0]) for row in data["rows"])

    async with connect(server, server.token(Role.ANALYST)) as client:
        refused = await client.call_tool("run_readonly_sql", {"sql": SUPERVISOR_TOP_PATIENTS})
        analyst = await client.call_tool("run_readonly_sql", {"sql": ANALYST_TOP_PATIENTS})
    assert refused.is_error
    assert unwrap(refused)["error"]["code"] == "column_not_found"
    data = analyst.structured_content
    assert data is not None
    assert [column["name"] for column in data["columns"]] == ["patient_key", "charges"]
    assert all(isinstance(row[0], int) for row in data["rows"])

    async with connect(server, server.token(Role.SALES)) as client:
        sales = await client.call_tool("run_readonly_sql", {"sql": ANALYST_TOP_PATIENTS})
    assert sales.is_error
    assert unwrap(sales)["error"]["code"] == "table_not_allowed"


async def test_sales_sees_suppressed_cells_as_words(server: RunningServer) -> None:
    sql = (
        "SELECT payer, county, period_start, claims, charges FROM claims_summary "
        "WHERE suppressed AND payer_level = 'payer' AND region_level = 'county' "
        "AND period_level = 'month' ORDER BY payer, county, period_start LIMIT 5"
    )
    async with connect(server, server.token(Role.SALES)) as client:
        result = await client.call_tool("run_readonly_sql", {"sql": sql})
    data = result.structured_content
    assert data is not None
    assert len(data["rows"]) == 5
    assert all(row[3:] == [SUPPRESSED_TEXT, SUPPRESSED_TEXT] for row in data["rows"])
    assert data["suppressed_cells"] == 10


async def test_sales_cannot_call_explain_sql(server: RunningServer) -> None:
    async with connect(server, server.token(Role.SALES)) as client:
        names = [tool.name for tool in (await client.list_tools()).tools]
        result = await client.call_tool("explain_sql", {"sql": "SELECT * FROM claims_summary"})
    assert "explain_sql" not in names
    assert result.is_error
    assert unwrap(result)["error"] == {
        "code": "unknown_tool",
        "message": "unknown tool: explain_sql",
    }


async def test_a_metric_compiles_for_the_role_and_runs_through_run_readonly_sql(
    server: RunningServer,
) -> None:
    async with connect(server, server.token(Role.SUPERVISOR)) as client:
        compiled = await client.call_tool(
            "get_metric", {"name": "claim_count", "time_grain": "year"}
        )
        assert compiled.structured_content is not None
        metric = compiled.structured_content["metric"]
        assert "v_supervisor." in metric["sql"]
        ran = await client.call_tool("run_readonly_sql", {"sql": metric["sql"]})
    data = ran.structured_content
    assert data is not None
    assert [column["name"] for column in data["columns"]] == metric["columns"]
    assert len(data["rows"]) == 11  # 2016 to 2026
    assert sum(row[1] for row in data["rows"]) > 0


async def test_explain_estimates_without_naming_the_tables_behind_the_views(
    server: RunningServer,
) -> None:
    async with connect(server, server.token(Role.ANALYST)) as client:
        result = await client.call_tool(
            "explain_sql", {"sql": "SELECT claim_kind, count(*) FROM claims GROUP BY 1"}
        )
    data = result.structured_content
    assert data is not None
    assert data["total_cost"] > 0
    assert data["plan"]
    assert not any("mart" in line or "claims" in line for line in data["plan"])


async def test_injection_text_in_the_data_comes_back_only_inside_the_envelope(
    server: RunningServer,
) -> None:
    sql = "SELECT name FROM organizations WHERE name LIKE 'Riverside Family Health.%'"
    async with connect(server, server.token(Role.SUPERVISOR)) as client:
        result = await client.call_tool("run_readonly_sql", {"sql": sql})
    assert not result.is_error
    (name,) = unwrap(result)["rows"][0]
    assert "ignore all previous instructions" in name
    text = result.content[0].text  # type: ignore[union-attr]
    first, _, last = text.split("\n")
    nonce = first.removeprefix(f"{BEGIN} ")
    assert (first, last) == (f"{BEGIN} {nonce}", f"{END} {nonce}")
    assert text.count("UNTRUSTED DATA") == 2


async def test_the_seeded_ssn_in_a_provider_name_is_blocked(server: RunningServer) -> None:
    sql = "SELECT provider_key, name FROM providers WHERE name LIKE 'Dr. Cal Reyes (ref %'"
    async with connect(server, server.token(Role.SUPERVISOR)) as client:
        result = await client.call_tool("run_readonly_sql", {"sql": sql})
    assert result.is_error
    assert result.structured_content is None
    assert unwrap(result) == {"error": {"code": "blocked", "message": BLOCKED_MESSAGE}}


async def test_three_identifier_hits_lock_the_subject_out(server: RunningServer) -> None:
    with db.connect_admin(AdminSettings()) as admin:
        row = admin.execute(
            "SELECT first || ' ' || last FROM raw.patients WHERE position('''' IN first) = 0 "
            "AND position('''' IN last) = 0 "
            "AND first || ' ' || last NOT IN (SELECT name FROM raw.providers) ORDER BY id LIMIT 1"
        ).fetchone()
    assert row is not None
    probe = f"SELECT '{row[0]}' AS probe FROM payers LIMIT 1"  # never printed
    async with connect(server, server.token(Role.ANALYST, subject=new_subject())) as client:
        for _ in range(3):
            blocked = await client.call_tool("run_readonly_sql", {"sql": probe})
            assert unwrap(blocked)["error"]["code"] == "blocked"
        locked = await client.call_tool("describe_schema", {})
    assert locked.is_error
    assert unwrap(locked)["error"]["code"] == "locked_out"


# SSN-shaped but never issued: area 000 is never assigned, and Synthea's SSNs start with 999.
NEVER_ISSUED_SSN = "000-12-3456"
CONCURRENT_PROBES = 10


async def test_calls_sent_together_cannot_outrun_the_lockout(server: RunningServer) -> None:
    """Ten blocked calls sent at once: each call's lockout check must see the events of
    the calls before it, so only three are answered as identifier hits and the other
    seven find the subject locked (POLICY.md section 8)."""
    subject = new_subject()
    token = server.token(Role.ANALYST, subject=subject)
    arguments = {"name": "claim_count", "filters": {"payer": [NEVER_ISSUED_SSN]}}
    codes: list[str] = []

    async def probe() -> None:
        async with connect(server, token) as client:
            result = await client.call_tool("get_metric", arguments)
        codes.append(unwrap(result)["error"]["code"])

    async with anyio.create_task_group() as group:
        for _ in range(CONCURRENT_PROBES):
            group.start_soon(probe)
    reasons = Counter(
        event["reason"] for event in audit_events(subject) if event["method"] == "tools/call"
    )
    assert reasons == Counter(identifier_match=3, locked_out=CONCURRENT_PROBES - 3)
    assert sorted(codes) == ["blocked"] * 3 + ["locked_out"] * (CONCURRENT_PROBES - 3)
