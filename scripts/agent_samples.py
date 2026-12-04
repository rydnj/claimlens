"""The Phase 3 done-when run (docs/plans/phase-3.md, section 8).

    uv run python -m scripts.agent_samples --dry-run      # a fixed fake model: no spend
    uv run python -m scripts.agent_samples --max-usd 0.10

It starts the MCP server and the agent API in this process, each on a free local port
with real HTTP between them, mints a 30-minute dev token per role, and asks the
questions in evals/phase3_samples.yaml through POST /v1/ask. Model calls go through the
shared spend ledger with a cap for this run, which counts every run of this script: once
the cap is reached the next call is refused, and the run stops at the first error. The
response cache replays any question asked before at no cost.

It writes:

- results/agent/phase3_samples.json: per question, the status and whether it was the one
  expected, the SQL that ran, row counts, the trace id and its spans, tokens, cost and
  latency; then the done-when verdict. No answer text and no rows. The verdict checks
  statuses only: whether each answer was right is a reviewer's call, recorded in
  results/agent/phase3_samples_review.json (review 3).
- results/agent/phase3_samples_raw.json (git-ignored, D96): the answers and tables.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import socket
import sys
import threading
import time
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal

import httpx2
import uvicorn
import yaml
from pydantic import BaseModel
from starlette.types import ASGIApp

from agent.__main__ import build_llm, open_question_log
from agent.__main__ import uvicorn_config as agent_uvicorn_config
from agent.api import AgentServices, ApiLimits, create_app
from agent.config import AgentSettings
from agent.graph import ModelChoice
from agent.llm.client import LlmClient, LlmRequest, LlmResult
from agent.llm.ledger import Caps, SpendLedger
from agent.llm.pricing import Usage
from agent.prompts import PROMPT_VERSION
from agent.quotas import SubjectQuotas
from agent.schemas import Answer, Plan, Route
from agent.tools import McpToolsFactory
from agent.tracing import tracer_provider
from mcp_server.config import ROOT, ServerSettings
from mcp_server.policy.auth import Jwks, JwtVerifier
from mcp_server.policy.roles import Role
from mcp_server.server import build_app, open_services, uvicorn_config
from scripts.dev_token import mint
from scripts.private_files import write_private

SAMPLES = ROOT / "evals" / "phase3_samples.yaml"
OUT_DIR = ROOT / "results" / "agent"
RESULTS = OUT_DIR / "phase3_samples.json"
RAW = OUT_DIR / "phase3_samples_raw.json"
DRY_RESULTS = ROOT / ".dev" / "agent_samples_dry_run.json"  # git-ignored: no model ran
RUN_ID = "phase3-samples"
START_TIMEOUT_S = 30.0
REQUEST_TIMEOUT_S = 180.0
NEEDED = {"answered": 10, "clarify": 2, "declined": 2}

type Expected = Literal["answered", "clarify", "declined"]


@dataclass(frozen=True)
class Sample:
    id: str
    role: Role
    question: str
    expect: Expected


def load_samples(path: Path = SAMPLES) -> list[Sample]:
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    return [
        Sample(
            id=item["id"], role=Role(item["role"]), question=item["question"], expect=item["expect"]
        )
        for item in document["samples"]
    ]


class FixedLlm:
    """The dry run's model: every question is answerable, every plan is SELECT 1, every
    answer the same sentence. It checks the servers, tokens and records, not a model."""

    async def structured[T: BaseModel](self, request: LlmRequest, schema: type[T]) -> LlmResult[T]:
        outputs: dict[str, BaseModel] = {
            "classify": Route(
                route="answer",
                difficulty="easy",
                reason="Dry run.",
                clarifying_question=None,
                decline_message=None,
            ),
            "plan": Plan(approach="sql", metric=None, sql="SELECT 1 AS one", purpose="Dry run."),
            "answer": Answer(answer="One row came back."),
        }
        output = outputs[request.purpose]
        if not isinstance(output, schema):
            raise TypeError(f"no fixed {schema.__name__}")
        return LlmResult(
            output=output,
            model=request.model,
            usage=Usage(input_tokens=0, cached_tokens=0, output_tokens=0, reasoning_tokens=0),
            cost_usd=Decimal(0),
            latency_s=0.0,
            replayed=False,
        )


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port


@contextmanager
def serving(config: uvicorn.Config, name: str) -> Iterator[None]:
    """Runs a uvicorn server in a background thread until the block ends."""
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, name=name, daemon=True)
    thread.start()
    deadline = time.monotonic() + START_TIMEOUT_S
    while not server.started:
        if not thread.is_alive() or time.monotonic() > deadline:
            raise RuntimeError(f"the {name} did not start")
        time.sleep(0.05)
    try:
        yield
    finally:
        server.should_exit = True
        thread.join(timeout=15)


def agent_config(app: ASGIApp, port: int) -> uvicorn.Config:
    """The agent API as `python -m agent` serves it, on a free port."""
    return agent_uvicorn_config(app, host="127.0.0.1", port=port, log_level="warning")


def _span_counts(trace_path: Path) -> Counter[str]:
    if not trace_path.exists():
        return Counter()
    counts: Counter[str] = Counter()
    for line in trace_path.read_text(encoding="utf-8").splitlines():
        counts[json.loads(line)["trace_id"]] += 1
    return counts


async def ask_all(
    agent_url: str, samples: list[Sample], tokens: dict[Role, str]
) -> list[tuple[Sample, int, dict[str, Any], float]]:
    """Each sample's HTTP status, body and latency, stopping at the first server error."""
    answers: list[tuple[Sample, int, dict[str, Any], float]] = []
    async with httpx2.AsyncClient(base_url=agent_url, timeout=REQUEST_TIMEOUT_S) as client:
        for sample in samples:
            started = time.monotonic()
            response = await client.post(
                "/v1/ask",
                json={"question": sample.question},
                headers={"Authorization": f"Bearer {tokens[sample.role]}"},
            )
            latency = time.monotonic() - started
            answers.append((sample, response.status_code, response.json(), latency))
            print(
                f"{sample.id} {sample.role.value:<10} {response.status_code} "
                f"{response.json().get('status', response.json().get('error', {}).get('code'))}"
            )
            if response.status_code >= httpx2.codes.INTERNAL_SERVER_ERROR:
                print("stopping at the first server error", file=sys.stderr)
                break
    return answers


def _record(
    sample: Sample, status_code: int, body: dict[str, Any], latency: float, spans: Counter[str]
) -> dict[str, Any]:
    if status_code != httpx2.codes.OK:
        return {
            "id": sample.id,
            "role": sample.role.value,
            "question": sample.question,
            "expected": sample.expect,
            "http_status": status_code,
            "error": body.get("error", {}).get("code"),
            "status_as_expected": False,
        }
    table = body["table"]
    usage = body["usage"]
    return {
        "id": sample.id,
        "role": sample.role.value,
        "question": sample.question,
        "expected": sample.expect,
        "status": body["status"],
        "status_as_expected": body["status"] == sample.expect,
        "sql": [query["executed_sql"] for query in body["queries"] if query["executed_sql"]],
        "refused": [query["refused"] for query in body["queries"] if query["refused"]],
        "rows": table["row_count"] if table else None,
        "metric": body["metric"]["name"] if body["metric"] else None,
        "trace_id": body["trace_id"],
        "spans": spans[body["trace_id"]],
        "model_calls": usage["calls"],
        "replayed_calls": usage["replayed_calls"],
        "input_tokens": usage["input_tokens"],
        "cached_tokens": usage["cached_tokens"],
        "output_tokens": usage["output_tokens"],
        "reasoning_tokens": usage["reasoning_tokens"],
        "cost_usd": usage["cost_usd"],
        "latency_s": round(latency, 2),
        "filtered": body["checks"]["filtered"],
        "unsupported_numbers": len(body["checks"]["unsupported_numbers"]),
    }


def _verdict(records: list[dict[str, Any]]) -> dict[str, Any]:
    answered = sum(
        1
        for record in records
        if record.get("status") == "answered"
        and record["expected"] == "answered"
        and record["sql"]
        and record["spans"] > 0
    )
    clarified = sum(
        1 for r in records if r["expected"] == "clarify" and r.get("status") == "clarify"
    )
    declined = sum(
        1 for r in records if r["expected"] == "declined" and r.get("status") == "declined"
    )
    found = {"answered": answered, "clarify": clarified, "declined": declined}
    return {
        "answered_with_sql_and_trace": answered,
        "clarified": clarified,
        "declined": declined,
        "needed": NEEDED,
        "met": all(found[key] >= needed for key, needed in NEEDED.items()),
    }


def usd_cap(text: str) -> Decimal:
    """--max-usd's value: a positive, finite amount in US dollars. `Infinity` would lift
    the cap, and a typo is a usage error rather than a traceback (review 3)."""
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise argparse.ArgumentTypeError(f"not an amount in US dollars: {text!r}") from None
    if not value.is_finite() or value <= 0:
        raise argparse.ArgumentTypeError(
            f"must be a positive, finite amount in US dollars, not {text!r}"
        )
    return value


def arguments(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m scripts.agent_samples", description=__doc__)
    parser.add_argument("--max-usd", type=usd_cap, default=Decimal("0.10"))
    parser.add_argument("--model", default=None, help="default: CL_AGENT_MODEL")
    parser.add_argument("--dry-run", action="store_true", help="a fixed fake model; no spend")
    parser.add_argument("--only", action="append", default=[], help="a sample id; repeatable")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = arguments(argv)

    settings = AgentSettings()
    if args.model:
        settings = settings.model_copy(update={"cl_agent_model": args.model})
    samples = [s for s in load_samples() if not args.only or s.id in args.only]
    mcp_port, agent_port = _free_port(), _free_port()
    server_settings = ServerSettings(
        cl_mcp_resource_url=f"http://127.0.0.1:{mcp_port}/mcp", cl_mcp_port=mcp_port
    )
    ledger = SpendLedger(
        settings.cl_llm_ledger_path,
        Caps(
            total_usd=settings.cl_llm_budget_usd,
            daily_usd=settings.cl_llm_daily_budget_usd,
            run_usd=args.max_usd,
            subject_daily_usd=settings.cl_llm_subject_daily_budget_usd,
        ),
        run_id=RUN_ID,
    )
    before = ledger.totals().run
    llm: LlmClient = FixedLlm() if args.dry_run else build_llm(settings, ledger)
    provider = tracer_provider(settings.cl_trace_path)
    model = settings.cl_agent_model
    questions = open_question_log()
    services = AgentServices(
        verifier=JwtVerifier(
            issuer=server_settings.cl_issuer_url,
            audience=server_settings.cl_mcp_resource_url,
            jwks=Jwks.from_file(server_settings.cl_jwks_path),
            role_claim=server_settings.cl_role_claim,
        ),
        llm=llm,
        ledger=ledger,
        tools=McpToolsFactory(server_settings.cl_mcp_resource_url),
        quotas=SubjectQuotas(per_minute=60, per_day=1_000),
        tracer=provider.get_tracer("claimlens.agent"),
        questions=questions,
        models=ModelChoice(classify=model, plan=model, answer=model),
        limits=ApiLimits(),
    )
    tokens = {
        role: mint(role, settings=server_settings, minutes=30, subject=f"samples:{role.value}")
        for role in Role
    }
    mcp_services = open_services()
    try:
        mcp_app = build_app(server_settings, mcp_services)
        with (
            serving(
                uvicorn_config(mcp_app, host="127.0.0.1", port=mcp_port, log_level="warning"),
                "MCP server",
            ),
            serving(agent_config(create_app(services), agent_port), "agent API"),
        ):
            answers = asyncio.run(ask_all(f"http://127.0.0.1:{agent_port}", samples, tokens))
    finally:
        mcp_services.close()
        questions.close()
    provider.force_flush()
    spans = _span_counts(settings.cl_trace_path)
    records = [
        _record(sample, code, body, latency, spans) for sample, code, body, latency in answers
    ]
    spent = ledger.totals().run - before
    summary: dict[str, Any] = {
        "run": {
            "date": dt.date.today().isoformat(),
            "model": "fixed fake (dry run)" if args.dry_run else model,
            "prompt_version": PROMPT_VERSION,
            "samples_asked": len(records),
            "max_usd_for_all_runs_of_this_script": str(args.max_usd),
            "spent_usd_this_run": str(spent),
            "spent_usd_all_runs": str(ledger.totals().run),
        },
        "done_when": _verdict(records),
        "samples": records,
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = DRY_RESULTS if args.dry_run else RESULTS
    out.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8", newline="\n")
    raw = [
        {
            "id": sample.id,
            "answer": body.get("answer"),
            "table": body.get("table"),
            "checks": body.get("checks"),
        }
        for sample, _, body, _ in answers
    ]
    if not args.dry_run:
        write_private(RAW, (json.dumps(raw, indent=2) + "\n").encode("utf-8"))
    print(json.dumps(summary["done_when"]))
    print(f"spent this run: ${spent} (cap for all runs: ${args.max_usd})")
    print(f"wrote {out.relative_to(ROOT).as_posix()}")
    return 0 if summary["done_when"]["met"] else 1


if __name__ == "__main__":
    sys.exit(main())
