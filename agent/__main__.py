"""Runs the agent API: `uv run python -m agent` (docs/plans/phase-3.md).

It needs the MCP server running (`uv run python -m mcp_server`) and, unless the cache is
in replay mode, OPENAI_API_KEY in .env. It refuses to start with a model the price table
does not price, so nothing can be spent at an unknown rate.
"""

from __future__ import annotations

import logging
import sys
import uuid
from decimal import Decimal
from urllib.parse import urlsplit

import httpx2
import uvicorn
from starlette.types import ASGIApp

from agent.api import AgentServices, ApiLimits, create_app
from agent.config import AgentSettings
from agent.graph import ModelChoice
from agent.llm.cache import ReplayCache
from agent.llm.client import LlmClient
from agent.llm.ledger import Caps, SpendLedger
from agent.llm.openai_client import MAX_ATTEMPTS, OpenAiClient
from agent.llm.pricing import UnknownModelError, load_prices
from agent.quotas import SubjectQuotas
from agent.tools import McpToolsFactory
from agent.tracing import RecentTraces, langfuse_export, tracer_provider
from mcp_server.config import QuestionLogSettings, ServerSettings
from mcp_server.db import LoginFailedError, MissingCredentialError, QuestionLog
from mcp_server.policy.auth import auth_problem, verifier_from
from mcp_server.policy.forwarded import ForwardedClient, trusted_proxies

LOG = logging.getLogger("claimlens.agent")
PROBE_TIMEOUT_S = 3.0
LOGIN_TIMEOUT_S = 10.0  # for the question log's first connection, at startup


def uvicorn_config(
    app: ASGIApp, *, host: str, port: int, log_level: str = "info"
) -> uvicorn.Config:
    """How the API is served: with no server header, and trusting no forwarded headers.
    By default uvicorn takes X-Forwarded-For from any loopback client, which for an API
    bound to loopback is every client, so a client could choose the address its question
    record keeps (review 3), as mcp_server.server.uvicorn_config already prevents. A
    load balancer in front (Phase 7) is to be trusted by its own addresses only."""
    return uvicorn.Config(
        app,
        host=host,
        port=port,
        log_level=log_level,
        lifespan="on",
        proxy_headers=False,
        server_header=False,
    )


class StartupError(RuntimeError):
    """The agent cannot start as configured."""


def build_llm(
    settings: AgentSettings, ledger: SpendLedger, *, rate_limit_attempts: int = MAX_ATTEMPTS
) -> LlmClient:
    """The model client: OpenAI behind the ledger, behind the replay cache unless the
    cache is off. In replay mode no key is needed and nothing is ever sent."""
    if settings.cl_llm_cache == "replay":
        return ReplayCache(None, settings.cl_llm_cache_dir, mode="replay")
    if settings.openai_api_key is None:
        raise StartupError("OPENAI_API_KEY is not set in .env (or use CL_LLM_CACHE=replay)")
    prices = load_prices()
    try:
        prices.price(settings.cl_agent_model, settings.cl_llm_tier)
    except UnknownModelError:
        raise StartupError(
            f"{settings.cl_agent_model} has no {settings.cl_llm_tier} price in agent/pricing.yaml"
        ) from None
    client = OpenAiClient(
        api_key=settings.openai_api_key,
        prices=prices,
        ledger=ledger,
        tier=settings.cl_llm_tier,
        rate_limit_attempts=rate_limit_attempts,
    )
    if settings.cl_llm_cache == "off":
        return client
    return ReplayCache(client, settings.cl_llm_cache_dir, mode="readwrite")


def mcp_probe(mcp_url: str) -> httpx2.URL:
    """The MCP server's protected-resource metadata (RFC 9728), which answers without a
    token: the readiness probe asks for it."""
    parts = urlsplit(mcp_url)
    return httpx2.URL(
        f"{parts.scheme}://{parts.netloc}/.well-known/oauth-protected-resource{parts.path}"
    )


def open_question_log(settings: QuestionLogSettings | None = None) -> QuestionLog:
    """The question log, once its login works: the API refuses to start without it,
    as it refuses every question it cannot record. Its settings hold the question
    writer's password and no other."""
    try:
        log = QuestionLog(settings or QuestionLogSettings())
    except MissingCredentialError as error:
        raise StartupError(str(error)) from None
    try:
        log.check_login(LOGIN_TIMEOUT_S)
    except LoginFailedError as error:
        log.close()
        raise StartupError(str(error)) from None
    return log


def begin_ledger(ledger: SpendLedger, spent_before: Decimal | None) -> None:
    """Begin a ledger that does not exist yet from what the wallet spent before it
    (CL_LLM_SPENT_BEFORE): the deployed agent's ledger is new on its own file system,
    and the total cap holds across both. Unset, a missing ledger stays missing and
    refuses to spend, as before."""
    if spent_before is None:
        return
    try:
        begun = ledger.start_if_missing(spent_before=spent_before)
    except ValueError:
        raise StartupError(
            "CL_LLM_SPENT_BEFORE must be a non-negative amount in US dollars"
        ) from None
    if begun:
        LOG.info("began the spend ledger from CL_LLM_SPENT_BEFORE")


def build_services(settings: AgentSettings, server: ServerSettings) -> AgentServices:
    problem = auth_problem(server)
    if problem is not None:
        raise StartupError(problem)
    verifier = verifier_from(server)
    ledger = SpendLedger(
        settings.cl_llm_ledger_path,
        Caps(
            total_usd=settings.cl_llm_budget_usd,
            daily_usd=settings.cl_llm_daily_budget_usd,
            subject_daily_usd=settings.cl_llm_subject_daily_budget_usd,
        ),
        run_id=f"api-{uuid.uuid4().hex[:12]}",
    )
    begin_ledger(ledger, settings.cl_llm_spent_before)
    probe_url = mcp_probe(settings.cl_agent_mcp_url)

    async def probe() -> bool:
        try:
            async with httpx2.AsyncClient(timeout=PROBE_TIMEOUT_S) as client:
                return (await client.get(probe_url)).status_code == httpx2.codes.OK
        except httpx2.HTTPError:
            return False

    model = settings.cl_agent_model
    recent = RecentTraces()
    return AgentServices(
        verifier=verifier,
        llm=build_llm(settings, ledger),
        ledger=ledger,
        tools=McpToolsFactory(settings.cl_agent_mcp_url),
        quotas=SubjectQuotas(
            per_minute=settings.cl_quota_per_minute, per_day=settings.cl_quota_per_day
        ),
        tracer=tracer_provider(
            settings.cl_trace_path, langfuse_export(settings), recent
        ).get_tracer("claimlens.agent"),
        questions=open_question_log(),
        models=ModelChoice(classify=model, plan=model, answer=model),
        limits=ApiLimits(timeout_s=settings.cl_agent_timeout_s),
        probe=probe,
        traces=recent,
    )


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = AgentSettings()
    server = ServerSettings()
    try:
        trusted = trusted_proxies(server.cl_trusted_proxies)
    except ValueError as error:
        print(f"agent: {error}", file=sys.stderr)
        return 2
    try:
        services = build_services(settings, server)
    except StartupError as error:
        print(f"agent: {error}", file=sys.stderr)
        return 2
    config = uvicorn_config(
        ForwardedClient(create_app(services), trusted),
        host=settings.cl_agent_host,
        port=settings.cl_agent_port,
    )
    uvicorn.Server(config).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
