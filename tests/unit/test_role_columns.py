"""The reviewed column manifest is well formed and names no direct identifier.

The database tests prove the views match the manifest; these tests prove the manifest
itself follows POLICY.md section 4, so a reviewer only has to read one file.
"""

from __future__ import annotations

import re

import pytest

from mcp_server.policy.role_columns import load_role_columns
from mcp_server.policy.roles import Role

MANIFEST = load_role_columns()

# Words that, anywhere in a column name, would mean a direct identifier or a raw id
# reached a role view: `first_name` and `ssn_number` as much as `ssn`.
IDENTIFIER_NAMES = re.compile(
    r"(^|_)(id|uuid|ssn|drivers?|passport|prefix|first|middle|last|suffix|maiden|address"
    r"|lat|lon|birthdate|birthplace|memberid|member_id|owner_name|plan_ownership"
    r"|insurance_id|patientinsuranceid|healthcare_expenses|healthcare_coverage|income"
    r"|deathdate|seed_label|label|notes?|linenote|charge_id|chargeid|phone|email)(_|$)"
)
# Coarsened forms that POLICY.md section 4 allows in place of the raw value.
COARSENED = frozenset({"income_band"})
ALLOWED_TYPES = {
    "bigint",
    "boolean",
    "integer",
    "numeric",
    "text",
    "date",
    "timestamp with time zone",
}
NAME = re.compile(r"^[a-z][a-z0-9_]*$")


@pytest.mark.parametrize("role", list(Role))
def test_each_role_reads_its_own_view_schema(role: Role) -> None:
    assert MANIFEST[role].schema_name == role.view_schema


@pytest.mark.parametrize("role", list(Role))
def test_names_are_plain_lower_case_identifiers(role: Role) -> None:
    for relation, columns in MANIFEST[role].column_types().items():
        assert NAME.match(relation), relation
        for column in columns:
            assert NAME.match(column), f"{relation}.{column}"


@pytest.mark.parametrize(
    "column",
    [
        "ssn",
        "first_name",
        "last_name",
        "ssn_number",
        "passport_no",
        "birthdate_month",
        "member_id_hash",
        "patient_id",
    ],
)
def test_the_identifier_pattern_finds_the_word_anywhere_in_a_name(column: str) -> None:
    assert IDENTIFIER_NAMES.search(column)


@pytest.mark.parametrize("role", list(Role))
def test_no_column_names_a_direct_identifier(role: Role) -> None:
    for relation, columns in MANIFEST[role].column_types().items():
        for column in columns:
            if column not in COARSENED:
                assert not IDENTIFIER_NAMES.search(column), f"{role}: {relation}.{column}"


@pytest.mark.parametrize("role", list(Role))
def test_no_relation_with_a_row_per_patient_has_a_name_column(role: Role) -> None:
    # Providers, organizations and payers have names, which roles see by design; a
    # relation with patient keys, or the patients relation itself, must not.
    for relation, columns in MANIFEST[role].column_types().items():
        if relation == "patients" or "patient_key" in columns:
            assert "name" not in columns, f"{role}: {relation}.name"


@pytest.mark.parametrize("role", list(Role))
def test_only_plain_types(role: Role) -> None:
    for relation, columns in MANIFEST[role].column_types().items():
        for column, column_type in columns.items():
            assert column_type in ALLOWED_TYPES, f"{relation}.{column}: {column_type}"


def test_supervisor_sees_initials_but_no_demographics_beyond_claims_work() -> None:
    patients = MANIFEST[Role.SUPERVISOR].relations["patients"].columns
    assert "initials" in patients
    assert not {"race", "ethnicity", "marital", "income_band", "zip3"} & patients.keys()


def test_analyst_sees_no_initials_city_full_zip_or_timestamps() -> None:
    analyst = MANIFEST[Role.ANALYST]
    patients = analyst.relations["patients"].columns
    assert not {"initials", "city", "zip"} & patients.keys()
    assert {"zip3", "income_band", "county"} <= patients.keys()
    for relation, columns in analyst.column_types().items():
        assert "timestamp with time zone" not in columns.values(), relation
        for column, column_type in columns.items():
            if column_type == "date":
                assert column.endswith("month"), f"{relation}.{column} must be a month"


def test_analyst_facilities_have_no_location_below_state() -> None:
    analyst = MANIFEST[Role.ANALYST].relations
    for relation in ("organizations", "providers"):
        assert not {"city", "zip", "address", "lat", "lon"} & analyst[relation].columns.keys()


def test_keys_shared_across_roles_are_only_the_non_patient_ones() -> None:
    supervisor = MANIFEST[Role.SUPERVISOR].column_types()
    analyst = MANIFEST[Role.ANALYST].column_types()
    assert supervisor.keys() == analyst.keys()
    # The per-role keys must be the role's own surrogates, never a shared id.
    for columns in (*supervisor.values(), *analyst.values()):
        for column in columns:
            if column.endswith("_key"):
                assert column in {
                    "patient_key",
                    "encounter_key",
                    "claim_key",
                    "payer_key",
                    "organization_key",
                    "provider_key",
                }, column
