"""Fakes for the agent's tests: the MCP server's side, scripted, with sample results.

No fake here touches the network or the database; tests/integration runs the agent
against the real MCP server.
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx2
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from agent.api import AgentServices, ApiLimits, create_app
from agent.api import QuestionLog as QuestionLogLike
from agent.graph import ModelChoice
from agent.llm.client import LlmClient
from agent.llm.fake import ScriptedLlm
from agent.llm.ledger import Caps, SpendLedger
from agent.quotas import SubjectQuotas
from agent.schemas import MetricCall, Route
from agent.tools import Cell, CompiledMetric, QueryResult, ToolRefusal
from agent.tools import ToolsFactory as OpenTools
from agent.tracing import RecentTraces, TraceAttributes
from mcp_server.config import ServerSettings
from mcp_server.policy.audit import QuestionRecord
from mcp_server.policy.auth import SCOPE, Jwks, JwtVerifier
from mcp_server.policy.roles import Role
from scripts.dev_token import init_issuer, mint

ISSUER = "http://dev-issuer.localhost"
RESOURCE = "http://127.0.0.1:8000/mcp"

SCHEMA: dict[str, Any] = {
    "role": "supervisor",
    "reference_date": "2026-12-01",
    "data_from": "2016-12-01",
    "data_through": "2026-11-30",
    "tables": [
        {
            "name": "claims",
            "description": "One row per claim.",
            "columns": [
                {"name": "claim_key", "type": "bigint", "description": "The claim."},
                {"name": "payer_name", "type": "text", "description": "The payer."},
                {"name": "total_charges", "type": "numeric", "description": "Billed, USD."},
            ],
        }
    ],
    "notes": ["Results arrive as JSON between BEGIN UNTRUSTED DATA and END UNTRUSTED DATA."],
    "tools": ["describe_schema", "get_metric", "run_readonly_sql", "explain_sql"],
}
CATALOG: dict[str, Any] = {
    "metrics": [
        {
            "name": "claim_count",
            "label": "Claim count",
            "definition": "Distinct claims.",
            "unit": "claims",
            "grain": "claim",
            "dimensions": ["payer", "service_year"],
        }
    ],
    "notes": ["Pass a metric's name to get its SQL."],
}
SALES_SCHEMA: dict[str, Any] = SCHEMA | {
    "role": "sales",
    "tables": [
        {
            "name": "claims_summary",
            "description": "Claims by payer, region and period.",
            "columns": [{"name": "payer_name", "type": "text", "description": "The payer."}],
        }
    ],
    "tools": ["describe_schema", "get_metric", "run_readonly_sql"],
}
EMPTY_CATALOG: dict[str, Any] = {"metrics": [], "notes": ["There are no metrics for sales."]}


def result(
    rows: Sequence[Sequence[Cell]],
    columns: Sequence[tuple[str, str]] = (("payer_name", "text"), ("claims", "bigint")),
    *,
    sql: str = "SELECT payer_name, count(*) AS claims FROM claims GROUP BY 1 LIMIT 1000",
    suppressed: int = 0,
    truncated: bool = False,
) -> QueryResult:
    return QueryResult(
        executed_sql=sql,
        columns=tuple(columns),
        rows=tuple(tuple(row) for row in rows),
        row_count=len(rows),
        truncated=truncated,
        suppressed_cells=suppressed,
        rewrites=(),
        audit_id="00000000-0000-0000-0000-000000000000",
    )


class FakeTools:
    """Answers run_sql with the scripted outcomes in order and records every call. The
    server's answer check passes every text, or raises `check` when one is given;
    describe_schema raises `describe` when it is set, as the server does for a user it
    has locked out."""

    def __init__(
        self,
        *outcomes: QueryResult | ToolRefusal,
        compiled: CompiledMetric | None = None,
        schema: dict[str, Any] = SCHEMA,
        catalog: dict[str, Any] = CATALOG,
        check: ToolRefusal | None = None,
        describe: ToolRefusal | None = None,
    ) -> None:
        self._outcomes = list(outcomes)
        self._compiled = compiled
        self._schema = schema
        self._catalog = catalog
        self._check = check
        self.describe = describe
        self.calls: list[tuple[str, Any]] = []

    async def check_answer(self, text: str) -> None:
        self.calls.append(("check_answer", text))
        if self._check is not None:
            raise self._check

    def checked(self) -> list[str]:
        """The texts sent to check_answer, in order."""
        return [str(argument) for name, argument in self.calls if name == "check_answer"]

    async def describe_schema(self) -> dict[str, Any]:
        self.calls.append(("describe_schema", None))
        if self.describe is not None:
            raise self.describe
        return self._schema

    async def metric_catalog(self) -> dict[str, Any]:
        self.calls.append(("metric_catalog", None))
        return self._catalog

    async def compile_metric(self, call: MetricCall) -> CompiledMetric:
        self.calls.append(("compile_metric", call))
        if self._compiled is None:
            raise ToolRefusal("get_metric", "metric_not_available", "No such metric.")
        return self._compiled

    async def run_sql(self, sql: str, purpose: str | None) -> QueryResult:
        self.calls.append(("run_sql", sql))
        if not self._outcomes:
            raise AssertionError("no scripted query outcome left")
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, ToolRefusal):
            raise outcome
        return outcome

    def ran(self) -> list[str]:
        """The SQL sent to run_sql, in order."""
        return [str(argument) for name, argument in self.calls if name == "run_sql"]


class FakeToolsFactory:
    """Stands in for connecting to the MCP server: records what each request sent."""

    def __init__(self, tools: FakeTools | None = None, *, error: Exception | None = None) -> None:
        self.tools = tools or FakeTools()
        self.error = error
        self.tokens: list[str] = []
        self.questions: list[str] = []
        self.request_ids: list[str] = []
        self.client_addresses: list[str | None] = []

    @asynccontextmanager
    async def __call__(
        self, token: str, question: str, request_id: str, client_address: str | None = None
    ) -> AsyncIterator[FakeTools]:
        self.tokens.append(token)
        self.questions.append(question)
        self.request_ids.append(request_id)
        self.client_addresses.append(client_address)
        if self.error is not None:
            raise self.error
        yield self.tools


class FakeQuestionLog:
    """Stands in for the question log (mcp_server.db.QuestionLog): keeps each record,
    raises `error` instead when one is given, and waits for `hold` first if given."""

    def __init__(
        self, *, error: Exception | None = None, hold: threading.Event | None = None
    ) -> None:
        self.records: list[QuestionRecord] = []
        self.error = error
        self.hold = hold
        self.ready_calls = 0

    def append(self, record: QuestionRecord) -> None:
        if self.hold is not None:
            self.hold.wait(timeout=30)
        if self.error is not None:
            raise self.error
        self.records.append(record)

    def ready(self) -> bool:
        self.ready_calls += 1
        return self.error is None


@dataclass(frozen=True)
class DevIssuer:
    """A throwaway development issuer, and the server settings that trust it."""

    directory: Path
    settings: ServerSettings

    @classmethod
    def create(cls, directory: Path, *, resource: str = RESOURCE) -> DevIssuer:
        _, jwks = init_issuer(directory)
        settings = ServerSettings(
            cl_mcp_resource_url=resource, cl_issuer_url=ISSUER, cl_jwks_path=jwks
        )
        return cls(directory, settings)

    def token(
        self, role: Role = Role.SUPERVISOR, *, scope: str = SCOPE, subject: str | None = None
    ) -> str:
        """A ten-minute token for `role`, for a fresh test subject unless one is given."""
        return mint(
            role,
            directory=self.directory,
            settings=self.settings,
            minutes=10,
            subject=subject or f"test:{uuid.uuid4()}",
            scope=scope,
        )

    def verifier(self) -> JwtVerifier:
        """The verifier the MCP server and the agent API build from these settings."""
        return JwtVerifier(
            issuer=self.settings.cl_issuer_url,
            audience=self.settings.cl_mcp_resource_url,
            jwks=Jwks.from_file(self.settings.cl_jwks_path),
            role_claim=self.settings.cl_role_claim,
        )


def decline_script(times: int = 3) -> ScriptedLlm:
    """A model that declines every question (the data holds no weather)."""
    route = Route(
        route="decline",
        difficulty="easy",
        reason="The data has no weather.",
        clarifying_question=None,
        decline_message="I can't answer that from this data: it holds no weather.",
    )
    return ScriptedLlm({"classify": [route] * times})


def agent_services(
    verifier: JwtVerifier,
    ledger_path: Path,
    *,
    llm: LlmClient | None = None,
    tools: OpenTools | None = None,
    total: str = "1.00",
    per_minute: int = 30,
    exporter: InMemorySpanExporter | None = None,
    questions: FakeQuestionLog | QuestionLogLike | None = None,
    audit_timeout_s: float = 5.0,
    daily: str | None = None,
    subject_daily: str | None = None,
    flood_per_minute: int = 30,
    traces: RecentTraces | None = None,
) -> AgentServices:
    """The API's services with a scripted model, scripted or given tools, a ledger at
    `ledger_path` capped at `total` dollars (and `daily` and `subject_daily` when
    given), a question log kept in memory unless one is given, and spans kept in
    memory."""
    provider = TracerProvider()
    provider.add_span_processor(TraceAttributes())
    provider.add_span_processor(SimpleSpanProcessor(exporter or InMemorySpanExporter()))
    if traces is not None:
        provider.add_span_processor(SimpleSpanProcessor(traces))
    caps = Caps(
        total_usd=Decimal(total),
        daily_usd=None if daily is None else Decimal(daily),
        subject_daily_usd=None if subject_daily is None else Decimal(subject_daily),
    )
    ledger = SpendLedger(ledger_path, caps, run_id="test")
    if not ledger_path.exists():
        ledger.start(spent_before=Decimal(0))
    return AgentServices(
        verifier=verifier,
        llm=llm or decline_script(),
        ledger=ledger,
        tools=tools or FakeToolsFactory(),
        quotas=SubjectQuotas(per_minute=per_minute, per_day=500),
        tracer=provider.get_tracer("test"),
        models=ModelChoice(),
        limits=ApiLimits(audit_timeout_s=audit_timeout_s, flood_per_minute=flood_per_minute),
        questions=questions or FakeQuestionLog(),
        traces=traces,
    )


async def post_ask(
    agent: AgentServices, body: dict[str, Any], bearer: str | None = None
) -> httpx2.Response:
    """POST /v1/ask to a fresh app over the services, in process."""
    headers = {"Authorization": f"Bearer {bearer}"} if bearer else {}
    transport = httpx2.ASGITransport(app=create_app(agent))
    async with httpx2.AsyncClient(transport=transport, base_url="http://agent.test") as client:
        return await client.post("/v1/ask", json=body, headers=headers)
