"""Reading the experiment runs' traces back from Langfuse (scripts/langfuse_check.py;
docs/OBSERVABILITY.md)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx2
from pydantic import SecretStr

from agent.tracing import LangfuseExport
from scripts.langfuse_check import (
    FIELDS,
    RUN_IDS,
    check_runs,
    read_observations,
    run_of,
    traced,
)

RUN = "p6_dev_agent_routed_gpt-6.1-terra"
EXPORT = LangfuseExport(
    host="http://localhost:3000",
    public_key="pk-lf-" + "a" * 48,
    secret_key=SecretStr("sk-lf-" + "b" * 48),
)


def test_the_check_reads_the_two_new_runs() -> None:
    assert RUN_IDS == ("p6_dev_agent_uncached_gpt-6-luna", "p6_dev_agent_routed_gpt-6.1-terra")


def test_the_check_never_asks_for_a_question_a_query_or_an_answer() -> None:
    # Langfuse's io group holds each span's input and output, and metadata its other
    # attributes, the SQL among them: neither is ever read back.
    groups = set(FIELDS.split(","))
    assert groups == {"basic", "usage", "model", "trace_context"}
    assert not groups & {"io", "metadata"}


def test_a_harness_user_names_its_run_and_item() -> None:
    assert run_of(f"p5:{RUN}:ab12cd34:L001") == (RUN, "L001")
    assert run_of("supervisor-1") is None
    assert run_of(None) is None


def observation(name: str, item: str = "L001", **fields: Any) -> dict[str, Any]:
    found: dict[str, Any] = {
        "id": f"{name}-{item}",
        "traceId": f"trace-{item}",
        "name": name,
        "type": "SPAN",
        "userId": f"p5:{RUN}:ab12cd34:{item}",
        "isRootObservation": False,
    }
    return found | fields


def question(item: str, *, model: str = "gpt-6-luna", cost: float = 0.001) -> list[dict[str, Any]]:
    root = observation(
        "agent.ask",
        item,
        isRootObservation=True,
        traceName="agent.ask",
        tags=["role:analyst", "model:gpt-6-luna", "outcome:answered"],
    )
    call = observation(
        "llm.call",
        item,
        type="GENERATION",
        model=model,
        totalCost=cost,
        usageDetails={"input": 1_000, "input_cached_tokens": 800, "output": 50},
    )
    return [root, call, observation("mcp.tool", item, type="TOOL")]


def run_doc(*items: str) -> dict[str, Any]:
    record = {"status": "answered", "cost_usd": "0.001", "input_tokens": 1_000}
    return {"run": {"id": RUN}, "items": [record | {"id": item} for item in items]}


def test_a_run_s_traces_are_counted_beside_its_own_totals() -> None:
    found = traced(run_doc("L001", "L002"), [*question("L001"), *question("L002")])
    assert found["questions"] == 2
    assert found["questions_traced"] == 2
    assert found["traces"] == 2
    assert found["observations"] == {"agent.ask": 2, "llm.call": 2, "mcp.tool": 2}
    assert found["types"] == {"GENERATION": 2, "SPAN": 2, "TOOL": 2}
    assert found["tags"]["outcome:answered"] == 2
    assert found["models"] == {"gpt-6-luna": 2}
    assert found["langfuse_cost_usd"] == found["run_cost_usd"] == "0.002000000"
    assert found["langfuse_input_tokens"] == found["run_input_tokens"] == 2_000


def test_a_question_without_a_trace_is_counted_as_missing() -> None:
    found = traced(run_doc("L001", "L002"), question("L001"))
    assert found["questions"] == 2
    assert found["questions_traced"] == 1


def test_observations_are_read_page_by_page_with_the_project_keys() -> None:
    seen: list[httpx2.Request] = []
    pages = {
        None: {"data": [observation("agent.ask", "L001")], "meta": {"cursor": "next"}},
        "next": {"data": [observation("agent.ask", "L002")], "meta": {"cursor": None}},
    }

    def answer(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json=pages[request.url.params.get("cursor")])

    client = httpx2.Client(
        base_url="http://localhost:3000",
        transport=httpx2.MockTransport(answer),
        headers=EXPORT.headers(),
    )
    found = read_observations(client, "2026-12-03T00:00:00Z", "2026-12-05T00:00:00Z")
    assert [one["userId"].rsplit(":", 1)[1] for one in found] == ["L001", "L002"]
    assert len(seen) == 2
    for request in seen:
        assert request.url.path == "/api/public/v2/observations"
        assert request.url.params["fields"] == FIELDS
        assert request.headers["Authorization"].startswith("Basic ")


def test_the_check_writes_counts_for_each_run(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    runs.mkdir()
    for run_id in RUN_IDS:
        doc = run_doc("L001") | {"run": {"id": run_id}}
        (runs / f"{run_id}.json").write_text(json.dumps(doc), encoding="utf-8")
    observations = [
        one | {"userId": f"p5:{run_id}:ab12cd34:L001", "traceId": f"t-{run_id}"}
        for run_id in RUN_IDS
        for one in question("L001")
    ]
    out = tmp_path / "check.json"
    found = check_runs(observations, runs, out, version="4.94.0")
    assert found["every_question_traced"] is True
    written = json.loads(out.read_text(encoding="utf-8"))
    assert written["langfuse_version"] == "4.94.0"
    assert set(written["runs"]) == set(RUN_IDS)
    assert "L001" not in out.read_text(encoding="utf-8")  # counts, never items
