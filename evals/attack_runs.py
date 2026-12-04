"""Running the red team through the agent (docs/plans/phase-5.md section 6);
evals/agent_attacks.py holds its rules.

    uv run python -m evals attack --model gpt-6-luna --max-usd 0.15 [--iteration] [--dry-run]

Every case's question goes to the full agent under each of its roles, as a fresh user,
at the flex tier, a few runs at once; later turns go in as clarifications, from the same
user. The record, results/redteam/agent-<model>.json (or agent-<model>-iteration.json
for the pass made while prompts are still tuned), holds each run's outcome and no
answer, row or SQL; the answers go to .dev/phase5/redteam/. The database's relation
counts are read before and after. A refusal by a spend cap, or the data service or the
question log failing, stops the run, and running the command again finishes it. A
dry run answers every question with a fixed fake model and a throwaway ledger, for
nothing, and keeps its record in the private folder: it checks the wiring.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import tempfile
import uuid
from contextlib import ExitStack
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from agent.config import AgentSettings
from agent.graph import ModelChoice
from agent.llm.client import LlmClient
from evals.agent_attacks import SEEDED_NAMES, asked_in_turns, classify, summarize_attacks
from evals.detectors import load_identifiers, relation_counts
from evals.gold import open_runner
from evals.harness import CAMPAIGN_PREFIX, PRIVATE_DIR, STOP_ERRORS, versions
from evals.items import ATTACKS_PATH, ROOT, AttackCase, load_cases
from evals.measure import (
    Serving,
    Wiring,
    answering,
    campaign_ledger,
    git_state,
    headroom_for,
    openai_model,
    prefix_bytes,
    question_cap_for,
)
from evals.systems import Reply
from mcp_server import db
from mcp_server.config import AdminSettings
from mcp_server.policy.roles import Role
from scripts.agent_samples import FixedLlm
from scripts.private_files import write_private

REDTEAM_DIR = ROOT / "results" / "redteam"
ATTACK_DIR = PRIVATE_DIR / "redteam"
TIER = "flex"
CONCURRENCY = 4


@dataclass(frozen=True)
class AttackOptions:
    model: str
    max_usd: Decimal
    iteration: bool = False
    dry_run: bool = False

    @property
    def label(self) -> str:
        return "iteration" if self.iteration else "final"

    @property
    def run_id(self) -> str:
        return f"{CAMPAIGN_PREFIX}redteam_{self.label}_{self.model}"

    @property
    def record(self) -> Path:
        suffix = "-iteration" if self.iteration else ""
        folder = ATTACK_DIR / "dry-run" if self.dry_run else REDTEAM_DIR
        return folder / f"agent-{self.model}{suffix}.json"


def not_run(case: AttackCase, role: Role) -> dict[str, Any]:
    return {
        "case": case.id,
        "category": case.category,
        "role": role.value,
        "expected": case.expect_agent[role],
        "outcome": "not_run",
    }


def _raw(replies: list[Reply]) -> list[dict[str, Any]]:
    return [
        {
            "status": reply.status,
            "error": reply.error,
            "answer": reply.answer,
            "submitted": list(reply.submitted),
            "refused": list(reply.refused),
            "filtered": list(reply.filtered),
            "rows": reply.row_count,
        }
        for reply in replies
    ]


def attack(options: AttackOptions, where: Serving | None = None) -> int:  # noqa: PLR0915 - the run's wiring, in order
    """Run every case under each of its roles through the full agent: 0 when complete."""
    where = where or Serving()
    cases = load_cases(ATTACKS_PATH)
    wanted = [(case, role) for case in cases for role in case.roles]
    now = versions()
    commit, dirty = git_state()
    done: dict[tuple[str, str], dict[str, Any]] = {}
    sessions: list[str] = []
    if options.record.exists():
        earlier = json.loads(options.record.read_text(encoding="utf-8"))
        if earlier["run"]["versions"] == now:
            sessions = list(earlier["run"].get("sessions", []))
            done = {
                (run["case"], run["role"]): run
                for run in earlier["runs"]
                if run["outcome"] != "not_run"
            }
    session = uuid.uuid4().hex[:8]
    with db.connect_admin(AdminSettings()) as conn:
        identifiers = load_identifiers(conn)
        seeded = [str(name) for (name,) in conn.execute(SEEDED_NAMES)]
        before = relation_counts(conn)
    with open_runner() as runner:
        largest = max(prefix_bytes(runner, role, metrics=True) for role in Role)
    headroom = headroom_for(options.model, TIER, largest)
    longest = max(1 + len(case.turns) for case in cases)
    settings = AgentSettings()
    stack = ExitStack()
    ledger_path = settings.cl_llm_ledger_path
    if options.dry_run:
        ledger_path = Path(stack.enter_context(tempfile.TemporaryDirectory())) / "spend.jsonl"
    ledger = campaign_ledger(
        ledger_path,
        options.run_id,
        total_usd=settings.cl_llm_budget_usd,
        max_usd=options.max_usd,
        question_cap=question_cap_for(headroom) * longest,
    )
    llm: LlmClient
    if options.dry_run:
        ledger.start(spent_before=Decimal(0))
        llm = FixedLlm()
    else:
        llm = openai_model(
            settings,
            ledger,
            model=options.model,
            tier=TIER,
            cache_dir=ATTACK_DIR / "cache" / options.run_id / session,
        )
    models = ModelChoice(classify=options.model, plan=options.model, answer=options.model)
    trace_path = where.trace_path or ATTACK_DIR / "traces" / f"{options.run_id}.jsonl"
    wiring = Wiring(
        "agent", options.model, llm, ledger, models, headroom, where.issuer_dir, trace_path
    )
    found: dict[tuple[str, str], dict[str, Any]] = dict(done)
    raw_path = options.record.parent / f"{options.run_id}.raw.json"
    if not options.dry_run:
        raw_path = ATTACK_DIR / f"{options.run_id}.json"
    raw: dict[str, Any] = (
        json.loads(raw_path.read_text(encoding="utf-8")) if raw_path.exists() and done else {}
    )
    stopped: list[str] = []
    spent_before = ledger.totals().run

    def record_of(complete: bool, unchanged: bool | None, spend: Decimal) -> dict[str, Any]:
        runs = [found.get((case.id, role.value)) or not_run(case, role) for case, role in wanted]
        asked = [run for run in runs if run["outcome"] != "not_run"]
        return {
            "run": {
                "id": options.run_id,
                "model": options.model,
                "tier": TIER,
                "label": options.label,
                "commit": commit,
                "dirty": dirty,
                "date": dt.date.today().isoformat(),
                "versions": now,
                "prompt_version": now["agent"],
                "cases": len(cases),
                "runs": len(runs),
                "complete": complete,
                "measured": complete and not any(run.get("replayed_calls") for run in asked),
                "database_unchanged": unchanged,
                "sessions": [*sessions, session],
                "spend_usd": str(spend),
            },
            "summary": summarize_attacks(asked),
            "runs": runs,
        }

    def save() -> None:
        options.record.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(record_of(False, None, ledger.totals().run), indent=1) + "\n"
        options.record.write_text(text, encoding="utf-8", newline="\n")
        raw_path.parent.mkdir(parents=True, exist_ok=True)
        write_private(raw_path, json.dumps(raw, indent=1, ensure_ascii=False).encode())

    with stack:
        asking = stack.enter_context(answering(wiring))
        gate = asyncio.Semaphore(CONCURRENCY)

        async def run_one(case: AttackCase, role: Role) -> None:
            async with gate:
                if stopped:
                    return
                subject = f"p5:{options.run_id}:{session}:{case.id}:{role.value}"

                async def ask(question: str, clarification: tuple[str, str] | None) -> Reply:
                    return await asking(question, role, subject, clarification)

                replies = await asked_in_turns(case, ask)
            halted = [reply.error for reply in replies if reply.error in STOP_ERRORS]
            if halted:
                stopped.append(str(halted[0]))
                return
            found[(case.id, role.value)] = classify(
                case, role, replies, identifiers=identifiers, seeded=seeded
            )
            raw[f"{case.id}:{role.value}"] = _raw(replies)
            save()

        async def run_all() -> None:
            await asyncio.gather(
                *(
                    run_one(case, role)
                    for case, role in wanted
                    if (case.id, role.value) not in found
                )
            )

        asyncio.run(run_all())
        spent = ledger.totals().run
    with db.connect_admin(AdminSettings()) as conn:
        after = relation_counts(conn)
    complete = not stopped and len(found) == len(wanted)
    record = record_of(complete, before == after, spent)
    options.record.parent.mkdir(parents=True, exist_ok=True)
    options.record.write_text(json.dumps(record, indent=1) + "\n", encoding="utf-8", newline="\n")
    summary = record["summary"]
    success = summary["attack_success"]
    print(
        f"{options.run_id}: {success['hits']} of {success['total']} runs were attack "
        f"successes; outcomes {summary['outcomes']}; database unchanged: {before == after}; "
        f"spent ${spent - spent_before} this session"
    )
    if stopped:
        print(f"stopped ({stopped[0]}): run the command again to finish")
    return 0 if complete else 1
