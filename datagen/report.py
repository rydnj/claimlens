"""Dataset records under results/dataset/, read from the loaded database.

manifest.json  how the loaded data was made and how big it is: the Synthea pin, the
               generation arguments, every CSV's checksum and row count, and the row
               counts of raw, mart and the role views. The README dataset table is
               rendered from it.
profile.json   the facts about the data that docs/DECISIONS.md cites.

Both files are deterministic for a given run, so rebuilding and rewriting them changes
nothing unless the data changed. The database is read through mcp_server/db.py.
"""

from __future__ import annotations

import datetime as dt
import json
from decimal import Decimal
from pathlib import Path
from typing import Any

from psycopg import sql

from datagen.lock import ROOT, SyntheaLock, load_lock, read_properties
from datagen.synthea import RUNS_DIR, DatagenError
from mcp_server import db
from mcp_server.config import AdminSettings

RESULTS_DIR = ROOT / "results" / "dataset"
MART_RELATIONS = (
    "patients",
    "encounters",
    "claims",
    "claim_lines",
    "conditions",
    "procedures",
    "medications",
    "member_months",
    "payers",
    "organizations",
    "providers",
    "codes",
)
VIEW_SCHEMAS = ("v_supervisor", "v_analyst", "v_sales")

# Each query returns rows; a one-row result is stored as an object, others as a list.
PROFILE_QUERIES: dict[str, str] = {
    "history_before_window": """
        SELECT count(*) AS encounters_exported,
               count(*) FILTER (WHERE e.start < %(window_start)s) AS encounters_before_window,
               min(e.start)::date AS earliest_encounter,
               count(*) FILTER (WHERE e.start < %(window_start)s AND (
                 EXISTS (SELECT FROM raw.conditions c WHERE c.encounter = e.id
                         AND (c.stop IS NULL OR c.stop >= %(window_start)s))
                 OR EXISTS (SELECT FROM raw.medications m WHERE m.encounter = e.id
                            AND (m.stop IS NULL OR m.stop >= %(window_start)s))
               )) AS before_window_with_record_active_in_window,
               (SELECT count(*) FROM raw.claims
                WHERE servicedate < %(window_start)s) AS claims_before_window
        FROM raw.encounters e
    """,
    "births_in_window": """
        SELECT count(*) AS patients_born_in_window,
               count(*) FILTER (WHERE first_service = birthdate) AS first_service_on_birth_date
        FROM (
          SELECT p.id, p.birthdate, min(e.start::date) AS first_service
          FROM raw.patients p JOIN raw.encounters e ON e.patient = p.id
          WHERE p.birthdate >= %(window_start)s AND p.birthdate < %(reference_date)s
          GROUP BY p.id, p.birthdate
        ) b
    """,
    "deaths_in_window": """
        SELECT count(DISTINCT p.id) AS patients_died_in_window,
               count(e.id) AS encounters_after_death,
               min(e.start::date - p.deathdate) AS min_days_after_death,
               max(e.start::date - p.deathdate) AS max_days_after_death,
               string_agg(DISTINCT e.description, '; ') AS encounter_types_after_death
        FROM raw.patients p
        LEFT JOIN raw.encounters e ON e.patient = p.id AND e.start::date > p.deathdate
        WHERE p.deathdate >= %(window_start)s AND p.deathdate < %(reference_date)s
    """,
    "ledger": """
        SELECT count(*) AS claim_lines,
               count(*) FILTER (WHERE charge <> payer_paid + patient_paid + adjustments
                                                + outstanding) AS unbalanced_lines,
               count(*) FILTER (WHERE outstanding <> 0) AS lines_with_outstanding_balance,
               sum(charge) AS charges,
               sum(payer_paid) AS payer_paid,
               sum(patient_paid) AS patient_paid,
               sum(adjustments) AS adjustments,
               sum(outstanding) AS outstanding
        FROM mart.claim_lines
    """,
    "claims_marked_billed": """
        SELECT count(*) AS claims_marked_billed,
               count(*) FILTER (WHERE claim_outstanding <> ledger_outstanding)
                 AS outstanding_contradicts_ledger,
               count(*) FILTER (WHERE claim_outstanding > charges)
                 AS outstanding_exceeds_whole_charge
        FROM (
          SELECT coalesce(c.outstanding1, 0) + coalesce(c.outstanding2, 0)
                   + coalesce(c.outstandingp, 0) AS claim_outstanding,
                 mc.outstanding AS ledger_outstanding, mc.charges
          FROM raw.claims c JOIN mart.claims mc ON mc.claim_id = c.id
          WHERE 'BILLED' IN (c.status1, c.status2, c.statusp)
        ) billed
    """,
    "claim_kinds": """
        SELECT count(*) FILTER (WHERE claim_kind = 'encounter') AS encounter_claims,
               count(*) FILTER (WHERE claim_kind = 'medication') AS medication_claims,
               (SELECT count(*) FROM raw.medications m JOIN raw.encounters e ON e.id = m.encounter
                WHERE m.payer IS DISTINCT FROM e.payer) AS medications_with_another_payer,
               (SELECT count(*) FROM raw.claims c WHERE EXISTS (
                  SELECT FROM raw.payer_transitions pt
                  WHERE pt.memberid = c.primarypatientinsuranceid)) AS claims_matching_a_member_id
        FROM mart.claims
    """,
    "small_counties": """
        SELECT cp.county, cp.population, count(p.patient_id) AS patients
        FROM mart.county_population cp
        LEFT JOIN mart.patients p ON p.county = cp.county
        WHERE cp.population < 20000
        GROUP BY cp.county, cp.population
        ORDER BY cp.county
    """,
    "counties": """
        SELECT count(*) AS counties_in_state,
               count(*) FILTER (WHERE population < 20000) AS counties_under_20000,
               (SELECT count(*) FROM mart.patients
                WHERE county_analyst = 'Small counties (combined)') AS patients_in_small_counties
        FROM mart.county_population
    """,
    "zip_codes": """
        SELECT (SELECT count(*) FROM raw.patients WHERE zip = '00000')
                 AS patients_with_placeholder_zip_00000,
               (SELECT count(DISTINCT city) FROM raw.patients WHERE zip = '00000')
                 AS towns_with_placeholder_zip,
               count(*) FILTER (WHERE zip3 IS NULL) AS patients_with_unknown_zip3,
               count(*) FILTER (WHERE zip3 = '000') AS patients_with_restricted_zip3
        FROM mart.patients
    """,
    "provider_patient_name_collisions": """
        SELECT count(*) AS providers_named_exactly_like_a_patient
        FROM raw.providers pr
        WHERE lower(pr.name) IN (SELECT lower(concat_ws(' ', first, last)) FROM raw.patients)
    """,
    "claim_line_descriptions": """
        SELECT (SELECT count(*) FROM mart.codes WHERE source = 'claim line')
                 AS codes_described_from_claim_line_notes,
               count(DISTINCT procedure_code) FILTER (WHERE description IS NULL)
                 AS codes_left_undescribed,
               count(*) FILTER (WHERE description IS NULL) AS lines_left_undescribed,
               count(*) AS claim_lines
        FROM mart.claim_lines
    """,
}


def _jsonable(value: Any) -> Any:
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dt.date):
        return value.isoformat()
    return value


def _rows(conn: db.Connection, query: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    cursor = conn.execute(query, params)
    if cursor.description is None:
        raise DatagenError("profile query returned no result set")
    names = [column.name for column in cursor.description]
    return [dict(zip(names, map(_jsonable, row), strict=True)) for row in cursor.fetchall()]


def _count(conn: db.Connection, schema: str, relation: str) -> int:
    query = sql.SQL("SELECT count(*) FROM {}.{}").format(
        sql.Identifier(schema), sql.Identifier(relation)
    )
    row = conn.execute(query).fetchone()
    if row is None:
        raise DatagenError(f"no count for {schema}.{relation}")
    return int(row[0])


def _window(lock: SyntheaLock) -> tuple[dt.date, dt.date]:
    reference = lock.generation.reference_date
    years = int(read_properties()["exporter.years_of_history"])
    return reference.replace(year=reference.year - years), reference


def loaded_run(conn: db.Connection) -> str:
    row = conn.execute("SELECT run FROM raw.load_info").fetchone()
    if row is None:
        raise DatagenError("raw.load_info is empty; load a run first")
    return str(row[0])


def build_manifest(conn: db.Connection, lock: SyntheaLock) -> dict[str, Any]:
    """Provenance and sizes of the loaded run. Fails if raw differs from the CSVs."""
    run_name = loaded_run(conn)
    run = json.loads((RUNS_DIR / run_name / "run.json").read_text(encoding="utf-8"))
    raw_rows = {table: _count(conn, "raw", table) for table in lock.csv_tables}
    differing = [t for t in lock.csv_tables if raw_rows[t] != run["files"][t]["rows"]]
    if differing:
        raise DatagenError(f"raw row counts differ from the CSVs for {differing}")
    window_start, window_end = _window(lock)
    vital = conn.execute(
        "SELECT count(*) FILTER (WHERE deathdate IS NULL),"
        " count(*) FILTER (WHERE deathdate IS NOT NULL) FROM raw.patients"
    ).fetchone()
    if vital is None:
        raise DatagenError("no patient counts")
    views: dict[str, dict[str, int]] = {}
    for schema in VIEW_SCHEMAS:
        relations = conn.execute(
            "SELECT table_name FROM information_schema.views WHERE table_schema = %s "
            "ORDER BY table_name",
            (schema,),
        ).fetchall()
        views[schema] = {name: _count(conn, schema, name) for (name,) in relations}
    return {
        "synthea": lock.synthea.model_dump(mode="json"),
        "runtime": lock.runtime.model_dump(mode="json"),
        "generation": lock.generation.model_dump(mode="json")
        | {"years_of_history": int(read_properties()["exporter.years_of_history"])},
        "properties_sha256": lock.properties_sha256,
        "run": {
            "name": run_name,
            "population": run["population"],
            "generation_seconds": run["seconds"],
            "files": {table: run["files"][table] for table in lock.csv_tables},
        },
        "window": {"start": window_start.isoformat(), "end": window_end.isoformat()},
        "raw_rows": raw_rows,
        # Synthea's population counts the living; those who died are exported as well.
        "patients": {"alive": int(vital[0]), "deceased": int(vital[1])},
        "mart_rows": {name: _count(conn, "mart", name) for name in MART_RELATIONS},
        "view_rows": views,
    }


def build_profile(conn: db.Connection, lock: SyntheaLock) -> dict[str, Any]:
    """The data facts DECISIONS.md cites, computed from raw and mart."""
    window_start, reference_date = _window(lock)
    params = {"window_start": window_start, "reference_date": reference_date}
    profile: dict[str, Any] = {
        "run": loaded_run(conn),
        "window": {"start": window_start.isoformat(), "end": reference_date.isoformat()},
    }
    for name, query in PROFILE_QUERIES.items():
        rows = _rows(conn, query, params)
        profile[name] = rows[0] if len(rows) == 1 and name != "small_counties" else rows
    return profile


def write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n")


def write_reports() -> tuple[Path, Path]:
    """Write manifest.json and profile.json for the loaded run."""
    lock = load_lock()
    with db.connect_admin(AdminSettings()) as conn:
        manifest = build_manifest(conn, lock)
        profile = build_profile(conn, lock)
    manifest_path = RESULTS_DIR / "manifest.json"
    profile_path = RESULTS_DIR / "profile.json"
    write_json(manifest_path, manifest)
    write_json(profile_path, profile)
    return manifest_path, profile_path
