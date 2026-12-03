-- 40_v_supervisor.sql: the claims supervisor's views (POLICY.md section 4).
-- Claim-level rows with exact dates; patients appear as initials with city and ZIP, and
-- no other identifier. The columns are exactly mcp_server/policy/role_columns.yaml, which
-- tests/db/test_masking.py checks. Keys are the supervisor's own surrogates (D25).
--
-- Each view selects one mart table and LEFT JOINs the dimensions only to swap ids for
-- keys. The joins are on primary keys and every foreign key holds, so they never add or
-- drop rows, and PostgreSQL skips any join whose key a query does not use.

DROP SCHEMA IF EXISTS v_supervisor CASCADE;
CREATE SCHEMA v_supervisor AUTHORIZATION cl_owner;
COMMENT ON SCHEMA v_supervisor IS 'Claims supervisor views: claim-level rows, patients as initials.';

SET ROLE cl_owner;

CREATE VIEW v_supervisor.patients AS
SELECT p.patient_key_supervisor AS patient_key,
       p.initials, p.age_band, p.death_year, p.gender,
       p.city, p.county, p.state, p.zip
FROM mart.patients p;

CREATE VIEW v_supervisor.encounters AS
SELECT e.encounter_key_supervisor AS encounter_key,
       p.patient_key_supervisor AS patient_key,
       e.start_at, e.stop_at, e.service_date, e.service_month, e.duration_minutes,
       e.encounter_class, e.code, e.description, e.reason_code, e.reason_description,
       py.payer_key, o.organization_key, pr.provider_key
FROM mart.encounters e
LEFT JOIN mart.patients p ON p.patient_id = e.patient_id
LEFT JOIN mart.payers py ON py.payer_id = e.payer_id
LEFT JOIN mart.organizations o ON o.organization_id = e.organization_id
LEFT JOIN mart.providers pr ON pr.provider_id = e.provider_id;

CREATE VIEW v_supervisor.claims AS
SELECT c.claim_key_supervisor AS claim_key,
       e.encounter_key_supervisor AS encounter_key,
       p.patient_key_supervisor AS patient_key,
       c.claim_kind, c.service_at, c.service_date, c.service_month,
       py.payer_key, o.organization_key, pr.provider_key,
       c.primary_diagnosis_code, c.primary_diagnosis,
       c.line_count, c.charges, c.payer_paid, c.patient_paid, c.adjustments, c.outstanding
FROM mart.claims c
LEFT JOIN mart.encounters e ON e.encounter_id = c.encounter_id
LEFT JOIN mart.patients p ON p.patient_id = c.patient_id
LEFT JOIN mart.payers py ON py.payer_id = c.payer_id
LEFT JOIN mart.organizations o ON o.organization_id = c.organization_id
LEFT JOIN mart.providers pr ON pr.provider_id = c.provider_id;

CREATE VIEW v_supervisor.claim_lines AS
SELECT c.claim_key_supervisor AS claim_key,
       l.line_no, l.procedure_code, l.description, l.units, l.billed_to,
       l.charge, l.payer_paid, l.patient_paid, l.adjustments, l.outstanding
FROM mart.claim_lines l
LEFT JOIN mart.claims c ON c.claim_id = l.claim_id;

CREATE VIEW v_supervisor.conditions AS
SELECT p.patient_key_supervisor AS patient_key,
       e.encounter_key_supervisor AS encounter_key,
       c.onset_date, c.resolved_date, c.code, c.description
FROM mart.conditions c
LEFT JOIN mart.patients p ON p.patient_id = c.patient_id
LEFT JOIN mart.encounters e ON e.encounter_id = c.encounter_id;

CREATE VIEW v_supervisor.procedures AS
SELECT p.patient_key_supervisor AS patient_key,
       e.encounter_key_supervisor AS encounter_key,
       pr.performed_at, pr.service_month, pr.code, pr.description,
       pr.reason_code, pr.reason_description
FROM mart.procedures pr
LEFT JOIN mart.patients p ON p.patient_id = pr.patient_id
LEFT JOIN mart.encounters e ON e.encounter_id = pr.encounter_id;

CREATE VIEW v_supervisor.medications AS
SELECT p.patient_key_supervisor AS patient_key,
       e.encounter_key_supervisor AS encounter_key,
       m.start_at, m.stop_at, m.start_month, m.stop_month, m.code, m.description,
       m.dispenses, m.reason_code, m.reason_description
FROM mart.medications m
LEFT JOIN mart.patients p ON p.patient_id = m.patient_id
LEFT JOIN mart.encounters e ON e.encounter_id = m.encounter_id;

CREATE VIEW v_supervisor.member_months AS
SELECT p.patient_key_supervisor AS patient_key, mm.month, py.payer_key
FROM mart.member_months mm
LEFT JOIN mart.patients p ON p.patient_id = mm.patient_id
LEFT JOIN mart.payers py ON py.payer_id = mm.payer_id;

CREATE VIEW v_supervisor.payers AS
SELECT payer_key, name, plan_type FROM mart.payers;

CREATE VIEW v_supervisor.organizations AS
SELECT organization_key, name, city, state, zip FROM mart.organizations;

CREATE VIEW v_supervisor.providers AS
SELECT pr.provider_key, o.organization_key, pr.name, pr.gender, pr.speciality,
       pr.city, pr.state, pr.zip
FROM mart.providers pr
LEFT JOIN mart.organizations o ON o.organization_id = pr.organization_id;

CREATE VIEW v_supervisor.codes AS
SELECT code, description FROM mart.codes;
