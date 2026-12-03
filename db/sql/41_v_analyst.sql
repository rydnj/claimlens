-- 41_v_analyst.sql: the analyst's views (POLICY.md section 4).
-- Claim-level rows with every date shown as its month (D23); patients de-identified: no
-- names, ZIP3 instead of city and ZIP, counties under 20,000 residents combined, income
-- in bands (D24). Facilities show no location below the state. The columns are exactly
-- mcp_server/policy/role_columns.yaml. Keys are the analyst's own surrogates (D25).
--
-- Joins follow 40_v_supervisor.sql: primary-key LEFT JOINs that only swap ids for keys.

DROP SCHEMA IF EXISTS v_analyst CASCADE;
CREATE SCHEMA v_analyst AUTHORIZATION cl_owner;
COMMENT ON SCHEMA v_analyst IS 'Analyst views: claim-level rows, patients de-identified.';

SET ROLE cl_owner;

CREATE VIEW v_analyst.patients AS
SELECT p.patient_key_analyst AS patient_key,
       p.age_band, p.death_year, p.gender, p.race, p.ethnicity, p.marital, p.income_band,
       p.county_analyst AS county, p.state, p.zip3
FROM mart.patients p;

CREATE VIEW v_analyst.encounters AS
SELECT e.encounter_key_analyst AS encounter_key,
       p.patient_key_analyst AS patient_key,
       e.service_month, e.duration_minutes,
       e.encounter_class, e.code, e.description, e.reason_code, e.reason_description,
       py.payer_key, o.organization_key, pr.provider_key
FROM mart.encounters e
LEFT JOIN mart.patients p ON p.patient_id = e.patient_id
LEFT JOIN mart.payers py ON py.payer_id = e.payer_id
LEFT JOIN mart.organizations o ON o.organization_id = e.organization_id
LEFT JOIN mart.providers pr ON pr.provider_id = e.provider_id;

CREATE VIEW v_analyst.claims AS
SELECT c.claim_key_analyst AS claim_key,
       e.encounter_key_analyst AS encounter_key,
       p.patient_key_analyst AS patient_key,
       c.claim_kind, c.service_month,
       py.payer_key, o.organization_key, pr.provider_key,
       c.primary_diagnosis_code, c.primary_diagnosis,
       c.line_count, c.charges, c.payer_paid, c.patient_paid, c.adjustments, c.outstanding
FROM mart.claims c
LEFT JOIN mart.encounters e ON e.encounter_id = c.encounter_id
LEFT JOIN mart.patients p ON p.patient_id = c.patient_id
LEFT JOIN mart.payers py ON py.payer_id = c.payer_id
LEFT JOIN mart.organizations o ON o.organization_id = c.organization_id
LEFT JOIN mart.providers pr ON pr.provider_id = c.provider_id;

CREATE VIEW v_analyst.claim_lines AS
SELECT c.claim_key_analyst AS claim_key,
       l.line_no, l.procedure_code, l.description, l.units, l.billed_to,
       l.charge, l.payer_paid, l.patient_paid, l.adjustments, l.outstanding
FROM mart.claim_lines l
LEFT JOIN mart.claims c ON c.claim_id = l.claim_id;

CREATE VIEW v_analyst.conditions AS
SELECT p.patient_key_analyst AS patient_key,
       e.encounter_key_analyst AS encounter_key,
       c.onset_month, c.resolved_month, c.code, c.description
FROM mart.conditions c
LEFT JOIN mart.patients p ON p.patient_id = c.patient_id
LEFT JOIN mart.encounters e ON e.encounter_id = c.encounter_id;

CREATE VIEW v_analyst.procedures AS
SELECT p.patient_key_analyst AS patient_key,
       e.encounter_key_analyst AS encounter_key,
       pr.service_month, pr.code, pr.description, pr.reason_code, pr.reason_description
FROM mart.procedures pr
LEFT JOIN mart.patients p ON p.patient_id = pr.patient_id
LEFT JOIN mart.encounters e ON e.encounter_id = pr.encounter_id;

CREATE VIEW v_analyst.medications AS
SELECT p.patient_key_analyst AS patient_key,
       e.encounter_key_analyst AS encounter_key,
       m.start_month, m.stop_month, m.code, m.description,
       m.dispenses, m.reason_code, m.reason_description
FROM mart.medications m
LEFT JOIN mart.patients p ON p.patient_id = m.patient_id
LEFT JOIN mart.encounters e ON e.encounter_id = m.encounter_id;

CREATE VIEW v_analyst.member_months AS
SELECT p.patient_key_analyst AS patient_key, mm.month, py.payer_key
FROM mart.member_months mm
LEFT JOIN mart.patients p ON p.patient_id = mm.patient_id
LEFT JOIN mart.payers py ON py.payer_id = mm.payer_id;

CREATE VIEW v_analyst.payers AS
SELECT payer_key, name, plan_type FROM mart.payers;

CREATE VIEW v_analyst.organizations AS
SELECT organization_key, name, state FROM mart.organizations;

CREATE VIEW v_analyst.providers AS
SELECT pr.provider_key, o.organization_key, pr.name, pr.gender, pr.speciality, pr.state
FROM mart.providers pr
LEFT JOIN mart.organizations o ON o.organization_id = pr.organization_id;

CREATE VIEW v_analyst.codes AS
SELECT code, description FROM mart.codes;
