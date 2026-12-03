"""Ten metric queries next to independent cross-checks on raw, for the owner's hand check.

Each check compiles a metric from semantic/metrics.yaml and runs it as the role's own
database login, then runs a cross-check written directly against raw: from Synthea's
own tables, without the mart's ledger derivation, keys or overrides. The results go
to results/metrics/hand_check.json, and docs/METRICS_CHECK.md is rendered from that
file, so the document's numbers all come from results/ (CLAUDE.md).

The owner's sign-off goes to results/metrics/owner_signoff.json, with a digest of each
check as it was signed off. A check that changes afterwards, in its queries or its
results, shows unticked again until it is signed off anew.

Run from the repository root:
  uv run python -m scripts.metrics_check                 run the checks and render
  uv run python -m scripts.metrics_check --render-only   render from the saved results
  uv run python -m scripts.metrics_check --sign-off YYYY-MM-DD
                                                         record the owner's sign-off
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

from mcp_server import db
from mcp_server.config import AdminSettings, DatabaseSettings
from mcp_server.metrics import MetricRequest, compile_metric, load_metrics
from mcp_server.policy.roles import DbRole, Role

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "results" / "metrics" / "hand_check.json"
SIGNOFF = ROOT / "results" / "metrics" / "owner_signoff.json"
DOC = ROOT / "docs" / "METRICS_CHECK.md"
SIGN_OFF_STATEMENT = (
    "The owner did the hand check of these checks and found the metric and its cross-check "
    "giving the same result in each."
)


@dataclass(frozen=True)
class Check:
    title: str
    role: Role
    request: MetricRequest
    raw_sql: str
    note: str
    decimals: int | None = None  # compare rounded values for averages and ratios
    params: dict[str, Any] = field(default_factory=dict)


CHECKS = (
    Check(
        title="Claims in the whole window",
        role=Role.SUPERVISOR,
        request=MetricRequest(name="claim_count"),
        raw_sql=(
            "SELECT count(*) AS claim_count FROM raw.claims c"
            " WHERE c.servicedate >= '2016-12-01' AND c.servicedate < '2026-12-01'"
        ),
        note="Every Synthea claim whose service date falls in the window.",
    ),
    Check(
        title="Total charges in 2025",
        role=Role.ANALYST,
        request=MetricRequest(
            name="total_charges", start=dt.date(2025, 1, 1), end=dt.date(2026, 1, 1)
        ),
        raw_sql="""
            SELECT sum(t.amount) AS total_charges
            FROM raw.claims_transactions t JOIN raw.claims c ON c.id = t.claimid
            WHERE t.type = 'CHARGE'
              AND c.servicedate >= '2025-01-01' AND c.servicedate < '2026-01-01'
        """,
        note="The sum of the CHARGE rows of 2025 claims, without the mart's line grouping.",
    ),
    Check(
        title="Total payments in 2024",
        role=Role.SUPERVISOR,
        request=MetricRequest(
            name="total_payments", start=dt.date(2024, 1, 1), end=dt.date(2025, 1, 1)
        ),
        raw_sql="""
            SELECT sum(t.payments) AS total_payments
            FROM raw.claims_transactions t JOIN raw.claims c ON c.id = t.claimid
            WHERE t.type = 'PAYMENT'
              AND c.servicedate >= '2024-01-01' AND c.servicedate < '2025-01-01'
        """,
        note="Every PAYMENT row of 2024 claims, insurer and patient alike.",
    ),
    Check(
        title="Outstanding balance over the whole window",
        role=Role.ANALYST,
        request=MetricRequest(name="outstanding_balance"),
        raw_sql="""
            SELECT sum(t.amount) FILTER (WHERE t.type = 'CHARGE')
                   - sum(t.payments) FILTER (WHERE t.type = 'PAYMENT')
                   - coalesce(sum(t.adjustments), 0) AS outstanding_balance
            FROM raw.claims_transactions t JOIN raw.claims c ON c.id = t.claimid
            WHERE c.servicedate >= '2016-12-01' AND c.servicedate < '2026-12-01'
        """,
        note=(
            "Charges minus payments minus adjustments from the ledger. The claim-level "
            "OUTSTANDING columns are not used (D38)."
        ),
    ),
    Check(
        title="Encounters by care setting, January to November 2026",
        role=Role.SUPERVISOR,
        request=MetricRequest(
            name="encounter_count",
            group_by=("encounter_class",),
            start=dt.date(2026, 1, 1),
            end=dt.date(2026, 12, 1),
        ),
        raw_sql="""
            SELECT encounterclass AS encounter_class, count(*) AS encounter_count
            FROM raw.encounters
            WHERE start >= '2026-01-01' AND start < '2026-12-01'
            GROUP BY 1 ORDER BY 1
        """,
        note="Synthea's encounter rows by ENCOUNTERCLASS.",
    ),
    Check(
        title="Member months by plan type in 2025",
        role=Role.ANALYST,
        request=MetricRequest(
            name="member_months",
            group_by=("plan_type",),
            start=dt.date(2025, 1, 1),
            end=dt.date(2026, 1, 1),
        ),
        raw_sql="""
            SELECT CASE p.ownership WHEN 'GOVERNMENT' THEN 'Government'
                                    WHEN 'PRIVATE' THEN 'Private'
                                    ELSE 'No insurance' END AS plan_type,
                   count(*) AS member_months
            FROM generate_series(DATE '2025-01-01', DATE '2025-12-01', interval '1 month') m
            JOIN raw.payer_transitions pt ON pt.start_date <= m AND m < pt.end_date
            JOIN raw.payers p ON p.id = pt.payer
            GROUP BY 1 ORDER BY 1
        """,
        note=(
            "Coverage spans in payer_transitions that include the first day of each month. "
            "The attack seed moves 30 private spans to another private payer, so plan-type "
            "totals are unchanged."
        ),
    ),
    Check(
        title="Cost per encounter in 2025",
        role=Role.SUPERVISOR,
        request=MetricRequest(
            name="cost_per_encounter", start=dt.date(2025, 1, 1), end=dt.date(2026, 1, 1)
        ),
        raw_sql="""
            SELECT round(sum(t.amount) / count(DISTINCT c.appointmentid), 2)
                     AS cost_per_encounter
            FROM raw.claims_transactions t JOIN raw.claims c ON c.id = t.claimid
            WHERE t.type = 'CHARGE'
              AND c.servicedate >= '2025-01-01' AND c.servicedate < '2026-01-01'
        """,
        note="Charges of 2025 claims divided by the distinct encounters (APPOINTMENTID) they bill.",
        decimals=2,
    ),
    Check(
        title="Per-member-per-month cost by plan type in 2025",
        role=Role.ANALYST,
        request=MetricRequest(
            name="pmpm_cost",
            group_by=("plan_type",),
            start=dt.date(2025, 1, 1),
            end=dt.date(2026, 1, 1),
        ),
        raw_sql="""
            WITH plan AS (
              SELECT id, CASE ownership WHEN 'GOVERNMENT' THEN 'Government'
                                        WHEN 'PRIVATE' THEN 'Private'
                                        ELSE 'No insurance' END AS plan_type
              FROM raw.payers
            ), paid AS (
              SELECT pl.plan_type, sum(t.payments) AS insurer_payments
              FROM raw.claims_transactions t
              JOIN raw.claims c ON c.id = t.claimid
              JOIN raw.encounters e ON e.id = c.appointmentid
              JOIN plan pl ON pl.id = e.payer
              WHERE t.type = 'PAYMENT' AND t.method = 'ECHECK'
                AND c.servicedate >= '2025-01-01' AND c.servicedate < '2026-01-01'
              GROUP BY 1
            ), months AS (
              SELECT pl.plan_type, count(*) AS member_months
              FROM generate_series(DATE '2025-01-01', DATE '2025-12-01', interval '1 month') m
              JOIN raw.payer_transitions pt ON pt.start_date <= m AND m < pt.end_date
              JOIN plan pl ON pl.id = pt.payer
              GROUP BY 1
            )
            SELECT months.plan_type,
                   round(coalesce(paid.insurer_payments, 0) / months.member_months, 2)
                     AS pmpm_cost
            FROM months LEFT JOIN paid USING (plan_type) ORDER BY 1
        """,
        note=(
            "Insurer payments counted as electronic-check (ECHECK) payments, a simpler rule "
            "than the mart's balance-holder logic (D39), over member months from coverage "
            "spans."
        ),
        decimals=2,
    ),
    Check(
        title="Patient payments in 2023",
        role=Role.SUPERVISOR,
        request=MetricRequest(
            name="patient_paid", start=dt.date(2023, 1, 1), end=dt.date(2024, 1, 1)
        ),
        raw_sql="""
            SELECT sum(t.payments) AS patient_paid
            FROM raw.claims_transactions t JOIN raw.claims c ON c.id = t.claimid
            WHERE t.type = 'PAYMENT' AND t.method IS DISTINCT FROM 'ECHECK'
              AND c.servicedate >= '2023-01-01' AND c.servicedate < '2024-01-01'
        """,
        note="Every payment that is not an electronic check: copays, cash, cards and checks.",
    ),
    Check(
        title="Average inpatient length of stay in 2025",
        role=Role.ANALYST,
        request=MetricRequest(
            name="inpatient_length_of_stay", start=dt.date(2025, 1, 1), end=dt.date(2026, 1, 1)
        ),
        raw_sql="""
            SELECT round(avg(extract(epoch FROM stop - start)) / 86400, 2)
                     AS inpatient_length_of_stay
            FROM raw.encounters
            WHERE encounterclass = 'inpatient'
              AND start >= '2025-01-01' AND start < '2026-01-01'
        """,
        note="Seconds from START to STOP of 2025 inpatient encounters, in days.",
        decimals=2,
    ),
)


def jsonable(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dt.date):
        return value.isoformat()
    return value


def _comparable(value: Any, decimals: int | None) -> Any:
    if isinstance(value, Decimal):
        if decimals is not None:
            return value.quantize(Decimal(1).scaleb(-decimals))
        return value.normalize()
    if isinstance(value, float) and decimals is not None:
        return round(value, decimals)
    return value


def _run(conn: db.Connection, query: str) -> tuple[list[str], list[tuple[Any, ...]]]:
    cursor = conn.execute(query)  # a compiled metric or a module constant, never user text
    if cursor.description is None:
        raise RuntimeError("query returned no result set")
    return [c.name for c in cursor.description], [tuple(row) for row in cursor.fetchall()]


def run_checks() -> dict[str, Any]:
    catalog = load_metrics()
    settings = DatabaseSettings()
    results = []
    with db.connect_admin(AdminSettings()) as admin:
        run_row = admin.execute("SELECT run FROM raw.load_info").fetchone()
        run_name = str(run_row[0]) if run_row else "unknown"
        for number, check in enumerate(CHECKS, start=1):
            compiled = compile_metric(catalog, check.role, check.request)
            with db.connect(DbRole.for_role(check.role), settings, autocommit=True) as conn:
                metric_columns, metric_rows = _run(conn, compiled.sql)
            raw_columns, raw_rows = _run(admin, check.raw_sql)
            match = [tuple(_comparable(v, check.decimals) for v in row) for row in metric_rows] == [
                tuple(_comparable(v, check.decimals) for v in row) for row in raw_rows
            ]
            results.append(
                {
                    "number": number,
                    "title": check.title,
                    "role": check.role.value,
                    "metric": check.request.name,
                    "definition": compiled.definition,
                    "request": check.request.model_dump(mode="json", exclude_defaults=True),
                    "metric_sql": compiled.sql,
                    "metric_columns": metric_columns,
                    "metric_rows": [[jsonable(v) for v in row] for row in metric_rows],
                    "raw_sql": "\n".join(
                        line.strip() for line in check.raw_sql.strip().splitlines()
                    ),
                    "raw_columns": raw_columns,
                    "raw_rows": [[jsonable(v) for v in row] for row in raw_rows],
                    "note": check.note,
                    "match": match,
                }
            )
    return {"run": run_name, "checks": results}


def _table(columns: list[str], rows: list[list[Any]]) -> list[str]:
    lines = ["| " + " | ".join(columns) + " |", "|" + " --- |" * len(columns)]
    lines += ["| " + " | ".join("" if v is None else str(v) for v in row) + " |" for row in rows]
    return lines


def check_digest(check: dict[str, Any]) -> str:
    """SHA-256 of everything one check shows the owner: both queries, both results, the
    definition and the note. A sign-off holds only while the check is unchanged."""
    canonical = json.dumps(check, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def sign_off(report: dict[str, Any], date: dt.date) -> dict[str, Any]:
    """The owner's sign-off of every check in `report`, as it stands."""
    return {
        "signed_off_on": date.isoformat(),
        "statement": SIGN_OFF_STATEMENT,
        "run": report["run"],
        "checks": {str(c["number"]): check_digest(c) for c in report["checks"]},
    }


def signed_off(check: dict[str, Any], signoff: dict[str, Any] | None) -> bool:
    """Whether the owner signed off this check exactly as it is now."""
    return signoff is not None and signoff["checks"].get(str(check["number"])) == check_digest(
        check
    )


def render_doc(report: dict[str, Any], signoff: dict[str, Any] | None = None) -> str:
    checks = report["checks"]
    matched = sum(1 for c in checks if c["match"])
    ticked = sum(1 for c in checks if signed_off(c, signoff))
    status = f"- Signed off by the owner: {ticked} of {len(checks)}" + (
        f", on {signoff['signed_off_on']}" if signoff and ticked else ""
    )
    lines = [
        "# Metric hand check",
        "",
        "Ten metric queries from `semantic/metrics.yaml`, each compiled for one role and run "
        "as that role's database login, next to an independent cross-check written directly "
        "against `raw`. Rendered by `scripts/metrics_check.py` from "
        "`results/metrics/hand_check.json`; no number here is typed by hand.",
        "",
        f"- Loaded run: `{report['run']}`",
        f"- Checks whose two results agree: {matched} of {len(checks)}",
        status,
        "",
        "**For the owner:** for each check, read both queries, confirm that the cross-check "
        "computes what the metric's definition says, and run either query yourself if you "
        "like (`docker compose exec postgres psql -U claimlens_admin -d claimlens`). The "
        "sign-off is recorded with `python -m scripts.metrics_check --sign-off <date>`, which "
        "writes `results/metrics/owner_signoff.json`. A box stays ticked only while its check "
        "is exactly as signed off; a check whose queries or results change needs a new "
        "sign-off. Phase 1 is done when all ten are ticked.",
        "",
    ]
    for c in checks:
        box = (
            f"- [x] Checked by the owner on {signoff['signed_off_on']}"
            if signoff and signed_off(c, signoff)
            else "- [ ] Checked by the owner"
        )
        lines += [
            f"## {c['number']}. {c['title']}",
            "",
            f"- Metric: `{c['metric']}` as **{c['role']}**: {c['definition']}",
            f"- Request: `{json.dumps(c['request'])}`",
            f"- Cross-check: {c['note']}",
            f"- Results agree: **{'yes' if c['match'] else 'NO'}**",
            box,
            "",
            "Metric SQL (as compiled for the role):",
            "",
            "```sql",
            c["metric_sql"],
            "```",
            "",
            *_table(c["metric_columns"], c["metric_rows"]),
            "",
            "Cross-check on raw:",
            "",
            "```sql",
            c["raw_sql"],
            "```",
            "",
            *_table(c["raw_columns"], c["raw_rows"]),
            "",
        ]
    return "\n".join(lines)


def _load(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    loaded: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return loaded


def _write(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"wrote {path.relative_to(ROOT)}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run the metric hand checks and render docs/METRICS_CHECK.md."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--render-only",
        action="store_true",
        help="re-render the document from the saved results, without running the checks",
    )
    mode.add_argument(
        "--sign-off",
        type=dt.date.fromisoformat,
        metavar="YYYY-MM-DD",
        help="record the owner's sign-off of the saved results on this date, then re-render",
    )
    args = parser.parse_args(argv)
    if args.render_only or args.sign_off:
        report = _load(RESULTS)
        if report is None:
            print(f"{RESULTS.relative_to(ROOT)} does not exist yet: run the checks first")
            return 1
    else:
        report = run_checks()
        _write(RESULTS, report)
    mismatched = [c["number"] for c in report["checks"] if not c["match"]]
    if args.sign_off:
        if mismatched:
            print(f"not signed off: checks that disagree: {mismatched}")
            return 1
        _write(SIGNOFF, sign_off(report, args.sign_off))
    DOC.write_text(render_doc(report, _load(SIGNOFF)), encoding="utf-8", newline="\n")
    print(f"wrote {DOC.relative_to(ROOT)}")
    print("all checks agree" if not mismatched else f"checks that disagree: {mismatched}")
    return 1 if mismatched else 0


if __name__ == "__main__":
    raise SystemExit(main())
