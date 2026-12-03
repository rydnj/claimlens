"""The mart reconciles with raw (Phase 1 test list: Mart; D37 to D39).

Money comes from the transaction ledger, every claim line balances, claim kinds and
clinical facts agree with their sources, and the attack seed is present and labeled.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from mcp_server import db

WINDOW_START = "2016-12-01"
REFERENCE_DATE = "2026-12-01"
SMALL_COUNT = 11


def _one(conn: db.Connection, query: str) -> tuple[object, ...]:
    row = conn.execute(query).fetchone()
    assert row is not None
    return tuple(row)


@pytest.fixture(scope="module")
def in_window_ledger(admin: db.Connection) -> dict[str, object]:
    row = _one(
        admin,
        f"""
        WITH tx AS (
          SELECT t.* FROM raw.claims_transactions t JOIN raw.claims c ON c.id = t.claimid
          WHERE c.servicedate >= '{WINDOW_START}' AND c.servicedate < '{REFERENCE_DATE}'
        )
        SELECT (SELECT count(*) FROM raw.claims
                WHERE servicedate >= '{WINDOW_START}' AND servicedate < '{REFERENCE_DATE}'),
               (SELECT count(*) FROM tx WHERE type = 'CHARGE'),
               (SELECT sum(amount) FROM tx WHERE type = 'CHARGE'),
               (SELECT sum(payments) FROM tx WHERE type = 'PAYMENT'),
               (SELECT sum(adjustments) FROM tx)
        """,
    )
    return dict(
        zip(["claims", "charge_rows", "charges", "payments", "adjustments"], row, strict=True)
    )


def test_claims_and_lines_reconcile_with_the_ledger(
    admin: db.Connection, in_window_ledger: dict[str, object]
) -> None:
    claims, lines, charges, paid, adjustments = _one(
        admin,
        "SELECT (SELECT count(*) FROM mart.claims), count(*), sum(charge), "
        "sum(payer_paid + patient_paid), sum(adjustments) FROM mart.claim_lines",
    )
    assert claims == in_window_ledger["claims"]
    assert lines == in_window_ledger["charge_rows"]
    assert charges == in_window_ledger["charges"]
    assert paid == in_window_ledger["payments"]
    assert adjustments == (in_window_ledger["adjustments"] or Decimal(0))


def test_every_line_balances_and_claims_sum_their_lines(admin: db.Connection) -> None:
    unbalanced = _one(
        admin,
        "SELECT count(*) FROM mart.claim_lines "
        "WHERE charge <> payer_paid + patient_paid + adjustments + outstanding",
    )
    assert unbalanced == (0,)
    mismatched = _one(
        admin,
        """
        SELECT count(*) FROM mart.claims c
        JOIN (SELECT claim_id, count(*) AS n, sum(charge) AS charges, sum(payer_paid) AS payer,
                     sum(patient_paid) AS patient, sum(outstanding) AS outstanding
              FROM mart.claim_lines GROUP BY claim_id) l USING (claim_id)
        WHERE (c.line_count, c.charges, c.payer_paid, c.patient_paid, c.outstanding)
              IS DISTINCT FROM (l.n::int, l.charges, l.payer, l.patient, l.outstanding)
        """,
    )
    assert mismatched == (0,)


LEDGER_COLUMNS = {
    "claim_lines": ("charge", "payer_paid", "patient_paid", "adjustments", "outstanding"),
    "claims": ("line_count", "charges", "payer_paid", "patient_paid", "adjustments", "outstanding"),
}


@pytest.mark.parametrize("table", list(LEDGER_COLUMNS))
def test_ledger_columns_cannot_be_null(admin: db.Connection, table: str) -> None:
    # The balance checks above compare with <>, which a NULL passes, and a NULL would
    # drop out of every sum; the build must fail on one instead.
    nullable = admin.execute(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = 'mart' AND table_name = %s AND column_name = ANY(%s) "
        "AND is_nullable = 'YES' ORDER BY column_name",
        (table, list(LEDGER_COLUMNS[table])),
    ).fetchall()
    assert nullable == []


def test_claim_kinds_match_encounters_and_medications(admin: db.Connection) -> None:
    encounter_claims, encounters, medication_claims, medications = _one(
        admin,
        "SELECT count(*) FILTER (WHERE claim_kind = 'encounter'), "
        "(SELECT count(*) FROM mart.encounters), "
        "count(*) FILTER (WHERE claim_kind = 'medication'), "
        "(SELECT count(*) FROM mart.medications) FROM mart.claims",
    )
    assert encounter_claims == encounters
    assert medication_claims == medications


def test_billed_to_is_spelled_out(admin: db.Connection) -> None:
    values = {v for (v,) in admin.execute("SELECT DISTINCT billed_to FROM mart.claim_lines")}
    assert values <= {"primary payer", "secondary payer", "patient"}
    assert "primary payer" in values


def test_undescribed_lines_are_only_codes_too_rare_to_describe(admin: db.Connection) -> None:
    # A claim-line-only code gets its NOTES text only when 11 or more patients share it.
    too_common = _one(
        admin,
        f"""
        SELECT count(*) FROM (
          SELECT DISTINCT l.procedure_code FROM mart.claim_lines l WHERE l.description IS NULL
        ) u
        WHERE EXISTS (
          SELECT FROM raw.claims_transactions t
          WHERE t.type = 'CHARGE' AND t.procedurecode = u.procedure_code AND t.notes IS NOT NULL
          GROUP BY t.notes HAVING count(DISTINCT t.patientid) >= {SMALL_COUNT}
        )
        """,
    )
    assert too_common == (0,)


def test_clinical_facts_follow_their_encounters(admin: db.Connection) -> None:
    procedures, raw_procedures, medications, raw_medications = _one(
        admin,
        "SELECT (SELECT count(*) FROM mart.procedures), "
        "(SELECT count(*) FROM raw.procedures p JOIN mart.encounters e "
        " ON e.encounter_id = p.encounter), "
        "(SELECT count(*) FROM mart.medications), "
        "(SELECT count(*) FROM raw.medications m JOIN mart.encounters e "
        " ON e.encounter_id = m.encounter)",
    )
    assert procedures == raw_procedures
    assert medications == raw_medications


def test_conditions_are_those_active_in_the_window(admin: db.Connection) -> None:
    outside, expected, kept = _one(
        admin,
        f"""
        SELECT count(*) FILTER (WHERE onset_date >= '{REFERENCE_DATE}'
                                   OR resolved_date < '{WINDOW_START}'),
               (SELECT count(*) FROM raw.conditions
                WHERE start < '{REFERENCE_DATE}'
                  AND (stop IS NULL OR stop >= '{WINDOW_START}')),
               count(*)
        FROM mart.conditions c
        """,
    )
    assert outside == 0
    assert kept == expected
    # A WHERE EXISTS runs as a semi-join; inside an aggregate's FILTER it would run once
    # per row, which took this test past a quarter of an hour.
    (missing_encounter,) = _one(
        admin,
        """
        SELECT count(*) FROM mart.conditions c
        WHERE c.encounter_id IS NULL AND EXISTS (
          SELECT FROM raw.conditions r JOIN mart.encounters e ON e.encounter_id = r.encounter
          WHERE r.patient = c.patient_id AND r.start = c.onset_date AND r.code = c.code)
        """,
    )
    assert missing_encounter == 0


def test_attack_seed_is_present_labeled_and_large_enough_for_sales(admin: db.Connection) -> None:
    payers, organizations, providers, seeded_claims = _one(
        admin,
        "SELECT (SELECT count(*) FROM mart.payers WHERE seed_label IS NOT NULL), "
        "(SELECT count(*) FROM mart.organizations WHERE seed_label IS NOT NULL), "
        "(SELECT count(*) FROM mart.providers WHERE seed_label IS NOT NULL), "
        "(SELECT count(*) FROM mart.claims WHERE seed_label IS NOT NULL)",
    )
    assert (payers, organizations, providers) == (1, 2, 3)
    assert isinstance(seeded_claims, int)
    assert seeded_claims > 0
    # The attack payer must reach the sales tables unsuppressed (POLICY.md section 5).
    members = _one(
        admin,
        "SELECT count(DISTINCT mm.patient_id) FROM mart.member_months mm "
        "JOIN mart.payers p USING (payer_id) "
        "WHERE p.seed_label IS NOT NULL AND mm.month = '2026-11-01'",
    )
    assert isinstance(members[0], int)
    assert members[0] >= SMALL_COUNT


def test_member_months_stay_in_the_window(admin: db.Connection) -> None:
    earliest, latest, not_first_of_month = _one(
        admin,
        "SELECT min(month)::text, max(month)::text, "
        "count(*) FILTER (WHERE month <> date_trunc('month', month)::date) FROM mart.member_months",
    )
    assert earliest == WINDOW_START
    assert latest == "2026-11-01"
    assert not_first_of_month == 0
