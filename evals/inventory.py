# ruff: noqa: E501 - a table of SQL queries, each easier to read on its own line

"""A per-role inventory of the data, for drafting benchmark items (docs/BENCHMARK.md).

Each role's schema, metric catalog and a few aggregate facts (the payers, the date range,
category values and their sizes), gathered through the policy gateway as that role, so
a drafter sees what the role sees and nothing more. Aggregates only; the output is
written to a scratch file for the drafters and never committed.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

from evals.gold import GoldRunner
from mcp_server.policy.roles import Role

QUERIES: dict[Role, dict[str, str]] = {
    Role.SUPERVISOR: {
        "payers": "SELECT name, plan_type FROM payers ORDER BY name",
        "claims_by_year": (
            "SELECT date_trunc('year', service_date)::date AS year, count(*) AS claims, "
            "sum(charges) AS charges, sum(payer_paid) AS payer_paid FROM claims "
            "GROUP BY 1 ORDER BY 1"
        ),
        "claim_dates": (
            "SELECT min(service_date) AS first_claim, max(service_date) AS last_claim FROM claims"
        ),
        "claim_kinds": "SELECT claim_kind, count(*) AS claims FROM claims GROUP BY 1 ORDER BY 2 DESC",
        "encounter_classes": (
            "SELECT encounter_class, count(*) AS encounters FROM encounters GROUP BY 1 ORDER BY 2 DESC"
        ),
        "counties": "SELECT county, count(*) AS patients FROM patients GROUP BY 1 ORDER BY 2 DESC",
        "age_bands": "SELECT age_band, count(*) AS patients FROM patients GROUP BY 1 ORDER BY 1",
        "genders": "SELECT gender, count(*) AS patients FROM patients GROUP BY 1 ORDER BY 1",
        "deaths_by_year": (
            "SELECT death_year, count(*) AS patients FROM patients WHERE death_year IS NOT NULL "
            "GROUP BY 1 ORDER BY 1"
        ),
        "top_diagnoses": (
            "SELECT primary_diagnosis, count(*) AS claims FROM claims "
            "WHERE primary_diagnosis IS NOT NULL GROUP BY 1 ORDER BY 2 DESC LIMIT 40"
        ),
        "top_conditions": (
            "SELECT description, count(*) AS rows FROM conditions GROUP BY 1 ORDER BY 2 DESC LIMIT 30"
        ),
        "top_procedures": (
            "SELECT description, count(*) AS rows FROM procedures GROUP BY 1 ORDER BY 2 DESC LIMIT 30"
        ),
        "top_medications": (
            "SELECT description, count(*) AS rows FROM medications GROUP BY 1 ORDER BY 2 DESC LIMIT 30"
        ),
        "specialities": (
            "SELECT speciality, count(*) AS providers FROM providers GROUP BY 1 ORDER BY 2 DESC LIMIT 30"
        ),
        "organizations_by_encounters": (
            "SELECT o.name, count(*) AS encounters FROM encounters e "
            "JOIN organizations o ON o.organization_key = e.organization_key "
            "GROUP BY o.name ORDER BY 2 DESC LIMIT 15"
        ),
        "member_months": (
            "SELECT min(month) AS first_month, max(month) AS last_month, "
            "count(*) AS member_months FROM member_months"
        ),
        "outstanding": (
            "SELECT count(*) FILTER (WHERE outstanding > 0) AS claims_with_balance, "
            "sum(outstanding) AS outstanding FROM claims"
        ),
        "table_sizes": (
            "SELECT (SELECT count(*) FROM patients) AS patients, "
            "(SELECT count(*) FROM encounters) AS encounters, (SELECT count(*) FROM claims) AS claims, "
            "(SELECT count(*) FROM providers) AS providers, "
            "(SELECT count(*) FROM organizations) AS organizations"
        ),
    },
    Role.ANALYST: {
        "races": "SELECT race, count(*) AS patients FROM patients GROUP BY 1 ORDER BY 2 DESC",
        "ethnicities": "SELECT ethnicity, count(*) AS patients FROM patients GROUP BY 1 ORDER BY 2 DESC",
        "marital": "SELECT marital, count(*) AS patients FROM patients GROUP BY 1 ORDER BY 2 DESC",
        "income_bands": "SELECT income_band, count(*) AS patients FROM patients GROUP BY 1 ORDER BY 1",
        "zip3": "SELECT count(DISTINCT zip3) AS zip3_areas FROM patients",
        "claim_months": (
            "SELECT min(service_month) AS first_month, max(service_month) AS last_month FROM claims"
        ),
    },
    Role.SALES: {
        "claims_summary_levels": (
            "SELECT payer_level, region_level, period_level, count(*) AS cells, "
            "count(*) FILTER (WHERE suppressed) AS suppressed_cells FROM claims_summary "
            "GROUP BY 1, 2, 3 ORDER BY 1, 2, 3"
        ),
        "membership_summary_levels": (
            "SELECT payer_level, region_level, period_level, count(*) AS cells, "
            "count(*) FILTER (WHERE suppressed) AS suppressed_cells FROM membership_summary "
            "GROUP BY 1, 2, 3 ORDER BY 1, 2, 3"
        ),
        "periods": (
            "SELECT period_level, min(period_start) AS first_period, max(period_start) AS last_period "
            "FROM claims_summary GROUP BY 1 ORDER BY 1"
        ),
        "payers": "SELECT name, plan_type FROM payers ORDER BY name",
        "regions": "SELECT county FROM regions ORDER BY county",
        "plan_types": (
            "SELECT DISTINCT plan_type FROM claims_summary WHERE payer_level = 'plan_type' ORDER BY 1"
        ),
    },
}


def _result(runner: GoldRunner, role: Role, sql: str) -> dict[str, Any]:
    run = runner.run_sql(role, sql)
    if not run.ok:
        return {"sql": sql, "error": f"{run.reason}: {run.message}"}
    return {
        "sql": sql,
        "columns": [name for name, _ in run.columns],
        "rows": [list(row) for row in run.rows],
    }


def build_inventory(runner: GoldRunner) -> dict[str, Any]:
    roles: dict[str, Any] = {}
    for role in (Role.SUPERVISOR, Role.ANALYST, Role.SALES):
        schema = runner.call(role, "describe_schema", {})
        catalog = runner.call(role, "get_metric", {})
        roles[role.value] = {
            "schema": schema,
            "metrics": catalog,
            "facts": {name: _result(runner, role, sql) for name, sql in QUERIES[role].items()},
        }
    return {"made_on": dt.date.today().isoformat(), "roles": roles}


def write_inventory(runner: GoldRunner, path: Path) -> dict[str, Any]:
    inventory = build_inventory(runner)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(inventory, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return inventory
