"""A trace sent to the Langfuse on this machine reads back through its API, with its user
and tags (agent/tracing.py; docs/OBSERVABILITY.md).

Skipped unless Langfuse answers at http://localhost:3000 and `.env` holds its keys:
`docker compose up -d langfuse-web langfuse-worker`.
"""

from __future__ import annotations

import datetime as dt
import time
import uuid
from typing import Any

import httpx2
import pytest

from agent.config import AgentSettings
from agent.tracing import LangfuseExport, span, trace_attributes, tracer_provider

pytestmark = pytest.mark.integration

HOST = "http://localhost:3000"
WAIT_S = 60.0  # Langfuse's worker writes observations shortly after it receives them


def langfuse_or_skip() -> LangfuseExport:
    settings = AgentSettings()
    if settings.cl_langfuse_public_key is None or settings.cl_langfuse_secret_key is None:
        pytest.skip("no Langfuse keys in .env")
    try:
        httpx2.get(f"{HOST}/api/public/health", timeout=2).raise_for_status()
    except httpx2.HTTPError:
        pytest.skip("Langfuse is not running")
    return LangfuseExport(
        host=HOST,
        public_key=settings.cl_langfuse_public_key.get_secret_value(),
        secret_key=settings.cl_langfuse_secret_key,
    )


def test_a_span_sent_to_langfuse_reads_back_with_its_user_and_tags() -> None:
    export = langfuse_or_skip()
    since = (dt.datetime.now(dt.UTC) - dt.timedelta(minutes=5)).isoformat().replace("+00:00", "Z")
    provider = tracer_provider(None, export)
    user = f"test:langfuse:{uuid.uuid4().hex}"
    tags = ["role:analyst", "outcome:answered"]
    attributes = {"langfuse.user.id": user, "langfuse.trace.tags": tags}
    with trace_attributes(attributes), span(provider.get_tracer("test"), "test.probe"):
        pass
    assert provider.force_flush()
    params = {"userId": user, "fromStartTime": since, "fields": "basic,trace_context"}
    found: list[dict[str, Any]] = []
    deadline = time.monotonic() + WAIT_S
    with httpx2.Client(base_url=HOST, headers=export.headers(), timeout=10) as client:
        while not found and time.monotonic() < deadline:
            response = client.get("/api/public/v2/observations", params=params)
            response.raise_for_status()
            found = response.json()["data"]
            if not found:
                time.sleep(1)
    provider.shutdown()
    assert [one["name"] for one in found] == ["test.probe"]
    assert set(tags) <= set(found[0]["tags"])
