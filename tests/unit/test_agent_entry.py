"""How the agent API is served and what it holds (POLICY.md sections 9 and 10; review 3).

Uvicorn trusts no forwarded headers, so a client cannot choose the address its question
record keeps: before review 3 the API took X-Forwarded-For from any loopback client,
which on a loopback server is every client. And the API holds one database credential,
the question writer's, never the MCP server's logins.
"""

from __future__ import annotations

import logging
import socket
import threading
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx2
import pytest
import uvicorn
from pydantic import ValidationError

import agent.__main__ as entry
from agent.api import ApiLimits
from agent.config import AgentSettings
from agent.llm.ledger import LedgerMissingError
from agent.tracing import tracer_provider
from mcp_server.config import DatabaseSettings, QuestionLogSettings, ServerSettings
from mcp_server.policy.forwarded import ForwardedClient
from scripts import serving


async def client_host(scope: Any, receive: Any, send: Any) -> None:
    """Answers every request with the client address the server gave it."""
    if scope["type"] == "lifespan":
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                await send({"type": "lifespan.shutdown.complete"})
                return
    host = (scope.get("client") or ("", 0))[0]
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": host.encode()})


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def test_the_agent_api_trusts_no_forwarded_headers() -> None:
    config = entry.uvicorn_config(client_host, host="127.0.0.1", port=8100)
    assert config.proxy_headers is False
    assert config.server_header is False


def test_a_forwarded_address_is_ignored_when_served() -> None:
    port = free_port()
    server = uvicorn.Server(entry.uvicorn_config(client_host, host="127.0.0.1", port=port))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert time.monotonic() < deadline, "the server did not start"
        time.sleep(0.02)
    try:
        response = httpx2.get(
            f"http://127.0.0.1:{port}/", headers={"X-Forwarded-For": "203.0.113.77"}
        )
    finally:
        server.should_exit = True
        thread.join(timeout=10)
    assert response.text == "127.0.0.1"


def serve_agent_with_fakes(monkeypatch: pytest.MonkeyPatch) -> list[uvicorn.Config]:
    """Run the entry point's serving with fakes; returns the configurations served."""
    served: list[uvicorn.Config] = []

    class FakeServer:
        def __init__(self, config: uvicorn.Config) -> None:
            served.append(config)

        def run(self) -> None:
            return None

    def serve_elsewhere(*_: object, **__: object) -> None:
        raise AssertionError("served without the shared configuration")

    monkeypatch.setattr(logging, "basicConfig", lambda **_: None)
    monkeypatch.setattr(entry, "build_services", lambda settings, server: object())
    monkeypatch.setattr(entry, "create_app", lambda services: client_host)
    monkeypatch.setattr(uvicorn, "Server", FakeServer)
    monkeypatch.setattr(uvicorn, "run", serve_elsewhere)
    return served


def test_the_entry_point_and_the_samples_run_serve_with_that_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    served = serve_agent_with_fakes(monkeypatch)
    assert entry.main() == 0
    (config,) = served
    assert config.proxy_headers is False
    assert serving.agent_config(client_host, free_port()).proxy_headers is False


def test_the_agent_takes_forwarded_addresses_from_its_trusted_proxies_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CL_TRUSTED_PROXIES", "10.0.0.0/16")
    served = serve_agent_with_fakes(monkeypatch)
    assert entry.main() == 0
    (config,) = served
    assert config.proxy_headers is False
    assert isinstance(config.app, ForwardedClient)
    assert [str(network) for network in config.app.trusted] == ["10.0.0.0/16"]


def test_the_agent_refuses_a_wildcard_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CL_TRUSTED_PROXIES", "*")
    served = serve_agent_with_fakes(monkeypatch)
    assert entry.main() == 2
    assert served == []


def test_the_question_log_settings_hold_one_password() -> None:
    passwords = {name for name in QuestionLogSettings.model_fields if name.endswith("_password")}
    assert passwords == {"cl_question_writer_password"}
    assert "cl_question_writer_password" not in DatabaseSettings.model_fields


def test_the_api_opens_its_question_log_with_those_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opened: list[object] = []

    class FakeLog:
        def __init__(self, settings: object, **_: object) -> None:
            opened.append(settings)

        def check_login(self, timeout_s: float) -> None:
            return None

        def close(self) -> None:
            return None

    monkeypatch.setattr(entry, "QuestionLog", FakeLog)
    entry.open_question_log()
    (settings,) = opened
    assert type(settings) is QuestionLogSettings


@pytest.fixture
def offline(monkeypatch: pytest.MonkeyPatch) -> None:
    """build_services with no database, no model client, no token settings and no
    trace file."""
    monkeypatch.setattr(entry, "open_question_log", lambda settings=None: object())
    monkeypatch.setattr(entry, "auth_problem", lambda server: None)
    monkeypatch.setattr(entry, "verifier_from", lambda server: object())
    monkeypatch.setattr(entry, "build_llm", lambda settings, ledger: object())
    monkeypatch.setattr(
        entry, "tracer_provider", lambda path, langfuse, recent: tracer_provider(None, None, recent)
    )


@pytest.mark.usefixtures("offline")
def test_python_m_agent_always_builds_the_full_agent(tmp_path: Path) -> None:
    # The agent without metrics is an evaluation baseline (docs/plans/phase-5.md section
    # 2): no setting or request turns the metrics layer off in the served API.
    settings = AgentSettings(cl_llm_ledger_path=tmp_path / "spend.jsonl")
    built = entry.build_services(settings, ServerSettings())
    assert built.metrics is True
    assert built.traces is not None  # the served agent keeps its traces for the trace view


@pytest.mark.usefixtures("offline")
def test_a_new_ledger_begins_from_what_was_spent_before_once(tmp_path: Path) -> None:
    # Deployed, the ledger is new on the agent's own file system (Phase 7): it begins
    # from what the wallet spent elsewhere, so the total cap holds across both. A
    # restart with the same setting keeps counting from the ledger it finds.
    path = tmp_path / "spend.jsonl"
    settings = AgentSettings(cl_llm_ledger_path=path, cl_llm_spent_before=Decimal("8.10"))
    built = entry.build_services(settings, ServerSettings())
    assert built.ledger.totals().total == Decimal("8.10")
    entry.build_services(settings, ServerSettings())
    assert path.read_text(encoding="utf-8").count('"event":"open"') == 1


@pytest.mark.usefixtures("offline")
def test_without_what_was_spent_before_a_missing_ledger_still_refuses(tmp_path: Path) -> None:
    path = tmp_path / "spend.jsonl"
    built = entry.build_services(AgentSettings(cl_llm_ledger_path=path), ServerSettings())
    assert not path.exists()
    with pytest.raises(LedgerMissingError):
        built.ledger.remaining()


@pytest.mark.usefixtures("offline")
def test_a_negative_amount_spent_before_stops_the_agent(tmp_path: Path) -> None:
    path = tmp_path / "spend.jsonl"
    settings = AgentSettings(cl_llm_ledger_path=path, cl_llm_spent_before=Decimal("-0.01"))
    with pytest.raises(entry.StartupError, match="CL_LLM_SPENT_BEFORE"):
        entry.build_services(settings, ServerSettings())
    assert not path.exists()


def test_an_empty_amount_spent_before_means_none() -> None:
    assert AgentSettings(cl_llm_spent_before="").cl_llm_spent_before is None


@pytest.mark.usefixtures("offline")
def test_the_agents_time_limit_is_a_setting(tmp_path: Path) -> None:
    # Deployed behind CloudFront, which waits at most 60 s, and the web, which waits
    # 58 s, the agent gives up first (Phase 7). Locally the limit stays as it was.
    path = tmp_path / "spend.jsonl"
    hosted = AgentSettings(cl_llm_ledger_path=path, cl_agent_timeout_s=55)
    assert entry.build_services(hosted, ServerSettings()).limits.timeout_s == 55
    local = AgentSettings(cl_llm_ledger_path=path)
    assert entry.build_services(local, ServerSettings()).limits.timeout_s == ApiLimits().timeout_s


@pytest.mark.parametrize("seconds", [0, -1])
def test_the_agents_time_limit_must_be_positive(seconds: float) -> None:
    with pytest.raises(ValidationError):
        AgentSettings(cl_agent_timeout_s=seconds)


def test_the_agent_refuses_to_start_without_its_token_settings(tmp_path: Path) -> None:
    # The same check as the MCP server's: settings that could verify no token stop the
    # service at startup, with what to set, instead of refusing every request.
    server = ServerSettings(
        cl_auth_mode="cognito", cl_client_id=None, cl_role_claim="cognito:groups"
    )
    settings = AgentSettings(cl_llm_ledger_path=tmp_path / "spend.jsonl")
    with pytest.raises(entry.StartupError, match="CL_CLIENT_ID"):
        entry.build_services(settings, server)
