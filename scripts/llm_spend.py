"""What the models have cost so far (docs/plans/phase-3.md, section 1).

    uv run python -m scripts.llm_spend          # a table
    uv run python -m scripts.llm_spend --json   # the same, as JSON
    uv run python -m scripts.llm_spend --init --spent-before 0.00

It reads the spend ledger every spending process shares (CL_LLM_LEDGER_PATH) and prints
the total, by model, by purpose and by run, the tokens, and what is left under the total
and daily caps. A call still unsettled counts at its worst case, as it does for the caps.
The ledger holds amounts and token counts only, never prompt text.

`--init` starts a ledger: no model call is made without one (review 3). Give it what the
OpenAI wallet had already spent, from the billing page, which then counts toward the
total cap. It never writes over a ledger that exists.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from collections.abc import Callable, Iterable
from decimal import Decimal
from typing import Any

from agent.config import AgentSettings
from agent.llm.ledger import CallSpend, Caps, LedgerCorruptError, SpendLedger


def _group(calls: Iterable[CallSpend], key: Callable[[CallSpend], str]) -> dict[str, Any]:
    groups: dict[str, list[CallSpend]] = {}
    for call in calls:
        groups.setdefault(key(call), []).append(call)
    return {name: _sum(members) for name, members in sorted(groups.items())}


def _sum(calls: list[CallSpend]) -> dict[str, Any]:
    return {
        "calls": len(calls),
        "unsettled": sum(not call.settled for call in calls),
        "usd": str(sum((call.usd for call in calls), Decimal(0))),
        "input_tokens": sum(call.input_tokens for call in calls),
        "cached_tokens": sum(call.cached_tokens for call in calls),
        "output_tokens": sum(call.output_tokens for call in calls),
        "reasoning_tokens": sum(call.reasoning_tokens for call in calls),
    }


def report(ledger: SpendLedger, today: dt.date | None = None) -> dict[str, Any]:
    """The ledger summed in all, by model, purpose, run and day, with the caps."""
    calls = ledger.calls()
    today = today or dt.datetime.now(dt.UTC).date()
    before = ledger.spent_before()
    spent = before + sum((call.usd for call in calls), Decimal(0))
    spent_today = sum((call.usd for call in calls if call.day == today), Decimal(0))
    caps = ledger.caps
    return {
        "ledger": ledger.path.name,
        "total": _sum(calls),
        "caps": {
            "total_usd": str(caps.total_usd),
            "spent_before_ledger_usd": str(before),
            "total_left_usd": str(max(caps.total_usd - spent, Decimal(0))),
            "daily_usd": None if caps.daily_usd is None else str(caps.daily_usd),
            "today_usd": str(spent_today),
        },
        "by_model": _group(calls, lambda call: call.model),
        "by_purpose": _group(calls, lambda call: call.purpose),
        "by_run": _group(calls, lambda call: call.run),
        "by_day": _group(calls, lambda call: call.day.isoformat()),
    }


def _table(summary: dict[str, Any]) -> str:
    total, caps = summary["total"], summary["caps"]
    lines = [
        f"{summary['ledger']}: {total['calls']} calls, {total['unsettled']} unsettled",
        f"spent ${total['usd']} through the ledger, ${caps['spent_before_ledger_usd']} before "
        f"it; ${caps['total_left_usd']} left of the ${caps['total_usd']} cap",
        f"today ${caps['today_usd']}" + (f" of ${caps['daily_usd']}" if caps["daily_usd"] else ""),
    ]
    for title in ("by_model", "by_purpose", "by_run", "by_day"):
        lines.append(f"{title.replace('_', ' ')}:")
        for name, row in summary[title].items():
            lines.append(
                f"  {name or '(none)':<24} {row['calls']:>5} calls  ${row['usd']:<14} "
                f"in {row['input_tokens']:,} (cached {row['cached_tokens']:,})  "
                f"out {row['output_tokens']:,} (reasoning {row['reasoning_tokens']:,})"
            )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m scripts.llm_spend", description=__doc__)
    parser.add_argument("--json", action="store_true", help="print JSON")
    parser.add_argument("--init", action="store_true", help="start a ledger, once")
    parser.add_argument(
        "--spent-before",
        type=Decimal,
        help="with --init: what the wallet had spent before the ledger, in US dollars",
    )
    args = parser.parse_args(argv)
    settings = AgentSettings()
    caps = Caps(total_usd=settings.cl_llm_budget_usd, daily_usd=settings.cl_llm_daily_budget_usd)
    ledger = SpendLedger(settings.cl_llm_ledger_path, caps, run_id="report")
    if args.init:
        if args.spent_before is None:
            parser.error("--init needs --spent-before (0 if nothing was spent before)")
        try:
            ledger.start(spent_before=args.spent_before)
        except FileExistsError:
            print(f"llm_spend: {ledger.path.name} already exists; nothing written", file=sys.stderr)
            return 2
        except ValueError as error:
            parser.error(str(error))
        print(f"started {ledger.path.name} with ${args.spent_before} spent before it")
        return 0
    try:
        summary = report(ledger)
    except LedgerCorruptError as error:
        print(f"llm_spend: {error}", file=sys.stderr)
        return 2
    print(json.dumps(summary, indent=2) if args.json else _table(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
