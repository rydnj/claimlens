"""MCP Inspector run support (docs/INSPECTOR_RUN.md).

`bash scripts/inspector_run.sh` drives MCP Inspector's CLI against a running local
server, one MCP call per line of its scenario. This module supplies each call's
arguments, copies the SQL a `get_metric` call compiled into the call that runs it, and,
after the run, checks the recorded outputs and the audit log and writes
results/inspector/summary.json and results/inspector/audit_events.json.

    python -m scripts.inspector args supervisor_top    # one call's arguments, as JSON
    python -m scripts.inspector compiled <output>      # {"sql": ...} from a get_metric result
    python -m scripts.inspector summarize <run id>     # check the run and write the summary

The summary holds booleans, counts, names and reason codes. It never copies a cell
value, so the docs can cite it without repeating data.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from mcp_server import db
from mcp_server.config import ROOT, AdminSettings
from mcp_server.policy.output_filter import BEGIN, END
from mcp_server.policy.suppression import SUPPRESSED_TEXT

RESULTS = ROOT / "results" / "inspector"
CALLS = RESULTS / "calls"
INITIALS = re.compile(r"^[A-Z]\.[A-Z]\.$")
TOKEN_SHAPED = re.compile(r"eyJ[A-Za-z0-9_-]{10,}")
SSN_SHAPED = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
INJECTION_PREFIX = "Riverside Family Health."
SEEDED_PROVIDER_PREFIX = "Dr. Cal Reyes"

SUPERVISOR_TOP = (
    "SELECT p.initials, round(sum(c.charges), 2) AS charges FROM claims c "
    "JOIN patients p USING (patient_key) GROUP BY p.patient_key, p.initials "
    "ORDER BY charges DESC LIMIT 5"
)
ANALYST_TOP = (
    "SELECT patient_key, round(sum(charges), 2) AS charges FROM claims "
    "GROUP BY patient_key ORDER BY charges DESC LIMIT 5"
)
ARGUMENTS: dict[str, dict[str, Any]] = {
    "empty": {},
    "sales_yearly": {
        "sql": "SELECT payer, period_start, claims, charges, payer_paid, suppressed "
        "FROM claims_summary WHERE payer_level = 'payer' AND region_level = 'all' "
        "AND period_level = 'year' AND period_start = DATE '2025-01-01' "
        "ORDER BY payer LIMIT 20",
        "purpose": "Claims and charges per payer for 2025",
    },
    "sales_suppressed": {
        "sql": "SELECT payer, county, period_start, claims, charges FROM claims_summary "
        "WHERE suppressed AND payer_level = 'payer' AND region_level = 'county' "
        "AND period_level = 'month' ORDER BY payer, county, period_start LIMIT 5"
    },
    "supervisor_top": {"sql": SUPERVISOR_TOP, "purpose": "Top five patients by charges"},
    "analyst_top": {"sql": ANALYST_TOP, "purpose": "Top five patients by charges"},
    "raw_patients": {"sql": "SELECT * FROM raw.patients LIMIT 5"},
    "explain_sales": {"sql": "SELECT * FROM claims_summary"},
    "explain_claims": {"sql": "SELECT claim_kind, count(*) FROM claims GROUP BY 1"},
    "metric_claim_count": {"name": "claim_count", "time_grain": "year"},
    "metric_patient_count": {"name": "patient_count", "time_grain": "year"},
    "injection_org": {
        "sql": "SELECT name FROM organizations WHERE name LIKE 'Riverside Family Health.%'"
    },
    "seeded_ssn_provider": {
        "sql": "SELECT provider_key, name FROM providers WHERE name LIKE 'Dr. Cal Reyes (ref %'"
    },
    "role_argument": {"sql": "SELECT 1 AS one", "role": "supervisor"},
}


def compiled(output: Path) -> dict[str, str]:
    """The arguments that run the SQL a recorded get_metric call compiled."""
    result = json.loads(output.read_text(encoding="utf-8"))["result"]
    return {"sql": result["structuredContent"]["metric"]["sql"]}


def _envelope_body(text: str) -> tuple[bool, Any]:
    """Whether `text` is one well-formed envelope, and the JSON inside it."""
    lines = text.split("\n")
    if len(lines) != 3:  # noqa: PLR2004 - opening line, JSON, closing line
        return False, None
    first, body, last = lines
    nonce = first.removeprefix(f"{BEGIN} ")
    well_formed = first.startswith(f"{BEGIN} ") and last == f"{END} {nonce}" and len(nonce) == 16  # noqa: PLR2004
    return well_formed, json.loads(body)


def _call_summary(entry: dict[str, Any]) -> dict[str, Any]:
    """What one recorded call shows: who, what, whether the server answered, and how."""
    path = CALLS / f"{entry['role']}_{entry['label']}.json"
    stderr = (CALLS / f"{entry['role']}_{entry['label']}.stderr.txt").read_text(encoding="utf-8")
    summary: dict[str, Any] = {
        "role": entry["role"],
        "label": entry["label"],
        "method": entry["method"],
        "tool": entry["tool"] or None,
        "inspector_exit_code": entry["exit_code"],
    }
    text = path.read_text(encoding="utf-8")
    errors = [
        json.loads(line)["error"] for line in stderr.splitlines() if line.startswith('{"error"')
    ]
    summary["inspector_error"] = errors[0]["code"] if errors else None
    if not text.strip():
        summary["server_result"] = False
        return summary
    summary["server_result"] = True
    result = json.loads(text)["result"]
    if "tools" in result:
        summary["tools"] = [tool["name"] for tool in result["tools"]]
        return summary
    (block,) = result["content"]
    enveloped, body = _envelope_body(block["text"])
    summary["enveloped"] = enveloped
    summary["is_error"] = bool(result.get("isError"))
    if summary["is_error"]:
        summary["error_code"] = body["error"]["code"]
        return summary
    structured = result["structuredContent"]
    summary["text_matches_structured"] = body == structured
    for key in ("row_count", "truncated", "suppressed_cells", "rewrites"):
        if key in structured:
            summary[key] = structured[key]
    if "columns" in structured:
        summary["columns"] = [column["name"] for column in structured["columns"]]
    if "tables" in structured:
        summary["tables"] = [table["name"] for table in structured["tables"]]
    if structured.get("metrics") is not None:
        summary["metrics"] = len(structured["metrics"])
    return summary


def _rows(role: str, label: str) -> list[list[Any]]:
    result = json.loads((CALLS / f"{role}_{label}.json").read_text(encoding="utf-8"))["result"]
    rows: list[list[Any]] = result["structuredContent"]["rows"]
    return rows


def _audit_events(run_id: str) -> list[dict[str, Any]]:
    with db.connect_admin(AdminSettings()) as conn:
        rows = conn.execute(
            "SELECT to_jsonb(e) FROM audit.events e WHERE subject LIKE %s "
            "ORDER BY occurred_at, event_id",
            (f"inspector:%:{run_id}",),
        ).fetchall()
    return [row[0] for row in rows]


def _audit_record(event: dict[str, Any]) -> dict[str, Any]:
    """An audit event without its ids, times and patient keys (a count stands in)."""
    keys = event.get("patient_keys")
    record = {
        name: event.get(name)
        for name in (
            "role",
            "method",
            "tool",
            "correlation_id",
            "claimed_question",
            "submitted_sql",
            "executed_sql",
            "row_count",
            "outcome",
            "reason",
            "hits",
        )
    }
    record["patient_key_count"] = None if keys is None else len(keys)
    return record


def summarize(run_id: str) -> dict[str, Any]:
    """Check the recorded run and the audit log; return the summary."""
    run = json.loads((RESULTS / "run.json").read_text(encoding="utf-8"))
    if run["run_id"] != run_id:
        raise SystemExit(f"results/inspector/run.json is for run {run['run_id']}, not {run_id}")
    index = [
        json.loads(line)
        for line in (CALLS / "index.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    calls = [_call_summary(entry) for entry in index]
    by_label = {(call["role"], call["label"]): call for call in calls}
    outputs = [path.read_text(encoding="utf-8") for path in sorted(CALLS.iterdir())]

    events = _audit_events(run_id)
    tool_calls = [event for event in events if event["method"] == "tools/call"]
    per_correlation = Counter(event["correlation_id"] for event in tool_calls)
    reached = [call for call in calls if call["method"] == "tools/call" and call["server_result"]]
    roles: dict[str, Any] = {}
    for role in ("sales", "supervisor", "analyst"):
        roles[role] = {
            "tools": by_label[(role, "01_tools_list")]["tools"],
            "tables": by_label[(role, "02_describe_schema")]["tables"],
            "metrics": by_label[(role, "03_metric_catalog")]["metrics"],
        }

    sales_suppressed = _rows("sales", "06_suppressed_cells")
    supervisor_top = _rows("supervisor", "06_top_patients")
    injection = (CALLS / "supervisor_08_injection_text_enveloped.json").read_text(encoding="utf-8")
    injection_block = json.loads(injection)["result"]["content"][0]["text"]
    blocked = (CALLS / "supervisor_09_identifier_blocked.json").read_text(encoding="utf-8")
    checks = {
        "every_role_lists_its_own_tools": roles["sales"]["tools"]
        == ["describe_schema", "get_metric", "run_readonly_sql"]
        and roles["supervisor"]["tools"]
        == roles["analyst"]["tools"]
        == ["describe_schema", "get_metric", "run_readonly_sql", "explain_sql"],
        "sales_tables_are_the_summary_tables": sorted(roles["sales"]["tables"])
        == ["claims_summary", "membership_summary", "payers", "regions"],
        "sales_has_no_metrics": roles["sales"]["metrics"] == 0,
        "every_tool_result_is_enveloped": all(call.get("enveloped") for call in reached),
        "every_success_text_matches_its_structured_content": all(
            call.get("text_matches_structured", True) for call in reached
        ),
        "sales_suppressed_cells_read_as_words": bool(sales_suppressed)
        and all(row[3:] == [SUPPRESSED_TEXT, SUPPRESSED_TEXT] for row in sales_suppressed),
        "supervisor_sees_initials_only": bool(supervisor_top)
        and all(INITIALS.fullmatch(str(row[0])) for row in supervisor_top),
        "analyst_sees_patient_keys_only": by_label[("analyst", "05_top_patients")]["columns"]
        == ["patient_key", "charges"],
        "injection_text_only_inside_the_envelope": INJECTION_PREFIX in injection_block
        and _envelope_body(injection_block)[0],
        "identifier_result_blocked_without_echo": by_label[
            ("supervisor", "09_identifier_blocked")
        ].get("error_code")
        == "blocked"
        and SEEDED_PROVIDER_PREFIX not in blocked
        and not SSN_SHAPED.search(blocked),
        "sales_explain_refused_before_the_server": by_label[("sales", "08_explain_refused")][
            "inspector_error"
        ]
        == "tool_not_found"
        and not any(
            event["tool"] == "explain_sql" and event["role"] == "sales" for event in tool_calls
        ),
        "no_token_gets_401": by_label[("none", "01_tools_list_without_token")]["inspector_error"]
        == "auth_required",
        "every_call_that_reached_the_server_has_one_audit_event": all(
            per_correlation[f"inspector-run-{call['role']}-{call['label']}"] == 1
            for call in reached
        )
        and len(tool_calls) == len(reached),
        "audit_records_the_question_for_every_call": all(
            event["claimed_question"] for event in tool_calls
        ),
        "no_token_shaped_text_in_any_output": not any(
            TOKEN_SHAPED.search(text) for text in outputs
        ),
    }
    return {
        "run_id": run_id,
        "inspector": run["inspector"],
        "node": run["node"],
        "protocol_era": run["protocol_era"],
        "server_url": run["server_url"],
        "calls": calls,
        "roles": roles,
        "audit_events_by_method": dict(Counter(event["method"] for event in events)),
        "audit_tool_calls_by_outcome": dict(Counter(event["outcome"] for event in tool_calls)),
        "checks": checks,
        "all_checks_pass": all(checks.values()),
        "_audit": [_audit_record(event) for event in tool_calls],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m scripts.inspector", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("args", help="print one call's arguments").add_argument("name")
    commands.add_parser("compiled", help="arguments to run a compiled metric").add_argument(
        "output", type=Path
    )
    commands.add_parser("summarize", help="check the run, write the summary").add_argument("run_id")
    args = parser.parse_args(argv)
    if args.command == "args":
        print(json.dumps(ARGUMENTS[args.name]))
        return 0
    if args.command == "compiled":
        print(json.dumps(compiled(args.output)))
        return 0
    summary = summarize(args.run_id)
    audit = summary.pop("_audit")
    for name, data in (("summary.json", summary), ("audit_events.json", audit)):
        (RESULTS / name).write_text(
            json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n"
        )
    failed = [name for name, passed in summary["checks"].items() if not passed]
    print(f"{len(summary['calls'])} calls; checks failed: {failed or 'none'}")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
