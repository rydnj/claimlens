-- 30_mart.sql: clean facts and dimensions built from raw and seed.
--   * Facts cover service dates from the window start up to the reference date (D37).
--   * Money comes from the transaction ledger, never the claim-level status columns (D38).
--   * Claim kind, payer and payment party follow D39.
--   * Patient, encounter and claim ids get per-role keyed surrogates (D25).
-- mart is internal: no login role can read it. The role views select from it.

SET TIME ZONE 'UTC';
-- The reference date is the lock's generation.reference_date; the window is the
-- properties file's exporter.years_of_history before it (a unit test checks both).
\set reference_date '2026-12-01'
\set window_start '2016-12-01'

-- The surrogate key comes from the environment of this file's psql call alone
-- (datagen/load.py). It is used once, by this superuser session with statement logging
-- off, to set a session setting that the statements below read back, so the key never
-- appears in SQL text that is logged.
SET log_statement = 'none';
SET log_min_duration_statement = -1;
SET log_min_error_statement = panic;
\getenv surrogate_key CL_SURROGATE_KEY
SET claimlens.surrogate_key = :'surrogate_key';
\unset surrogate_key
DO $$
BEGIN
  IF length(current_setting('claimlens.surrogate_key')) < 32 THEN
    RAISE EXCEPTION 'CL_SURROGATE_KEY is missing or shorter than 32 characters';
  END IF;
END
$$;

-- Dropping mart drops the role views built on it; 40 and 41 rebuild them.
DROP SCHEMA IF EXISTS mart CASCADE;
CREATE SCHEMA mart AUTHORIZATION cl_owner;
COMMENT ON SCHEMA mart IS 'Clean facts and dimensions built from raw and seed.';

SET ROLE cl_owner;

-- Storage order. A query without ORDER BY reads rows in the order they are stored, so a
-- role could number them with row_number() OVER (). Every table with a row per patient,
-- encounter, claim, line or member month is therefore written in an order keyed on its
-- own (the 'storage:' HMACs below), which follows no role's key and no Synthea id
-- (tests/db/test_storage_order.py). Both role views of a table still read it in the
-- same order (POLICY.md section 12).

-- Dimensions ----------------------------------------------------------------------

CREATE TABLE mart.county_population AS
SELECT county, sum(population)::integer AS population
FROM raw.demographics
GROUP BY county;
ALTER TABLE mart.county_population ADD PRIMARY KEY (county);

CREATE TABLE mart.patients AS
WITH base AS (
  SELECT p.*,
         date_part('year', age(coalesce(p.deathdate, :'reference_date'::date), p.birthdate))::int
           AS age_years
  FROM raw.patients p
)
SELECT
  b.id AS patient_id,
  row_number() OVER (ORDER BY ext.hmac('supervisor:patient:' || b.id::text,
                                        current_setting('claimlens.surrogate_key'), 'sha256'))
    AS patient_key_supervisor,
  row_number() OVER (ORDER BY ext.hmac('analyst:patient:' || b.id::text,
                                        current_setting('claimlens.surrogate_key'), 'sha256'))
    AS patient_key_analyst,
  upper(left(regexp_replace(b.first, '[^A-Za-z]', '', 'g'), 1)) || '.'
    || upper(left(regexp_replace(b.last, '[^A-Za-z]', '', 'g'), 1)) || '.' AS initials,
  CASE
    WHEN b.age_years < 18 THEN '0-17'
    WHEN b.age_years < 35 THEN '18-34'
    WHEN b.age_years < 50 THEN '35-49'
    WHEN b.age_years < 65 THEN '50-64'
    WHEN b.age_years < 75 THEN '65-74'
    WHEN b.age_years < 85 THEN '75-84'
    ELSE '85+'
  END AS age_band,
  date_part('year', b.deathdate)::int AS death_year,
  b.gender,
  b.race,
  b.ethnicity,
  b.marital,
  CASE
    WHEN b.income IS NULL THEN NULL
    WHEN b.income < 25000 THEN 'under 25,000'
    WHEN b.income < 50000 THEN '25,000-49,999'
    WHEN b.income < 75000 THEN '50,000-74,999'
    WHEN b.income < 100000 THEN '75,000-99,999'
    WHEN b.income < 150000 THEN '100,000-149,999'
    ELSE '150,000 and over'
  END AS income_band,
  b.city,
  b.county,
  -- Unknown population counts as small: the rule fails closed (D24).
  CASE WHEN coalesce(cp.population, 0) < 20000 THEN 'Small counties (combined)' ELSE b.county END
    AS county_analyst,
  b.state,
  -- Synthea writes 00000 when it assigns no ZIP. That is unknown, so it is empty for every
  -- role, and 000 below keeps meaning only a restricted area (D48).
  nullif(b.zip, '00000') AS zip,
  -- HHS's restricted three-digit ZIPs (areas of 20,000 people or fewer) become 000.
  CASE
    WHEN b.zip = '00000' THEN NULL
    WHEN left(b.zip, 3) IN ('036', '059', '063', '102', '203', '556', '692', '790', '821',
                            '823', '830', '831', '878', '879', '884', '890', '893') THEN '000'
    ELSE left(b.zip, 3)
  END AS zip3
FROM base b
LEFT JOIN mart.county_population cp ON cp.county = b.county
ORDER BY ext.hmac('storage:patient:' || b.id::text,
                  current_setting('claimlens.surrogate_key'), 'sha256');
ALTER TABLE mart.patients ADD PRIMARY KEY (patient_id);
CREATE UNIQUE INDEX ON mart.patients (patient_key_supervisor);
CREATE UNIQUE INDEX ON mart.patients (patient_key_analyst);

CREATE TABLE mart.payers AS
WITH all_payers AS (
  SELECT id, name, ownership, NULL::text AS seed_label FROM raw.payers
  UNION ALL
  SELECT id, name, ownership, label FROM seed.payers
)
SELECT id AS payer_id,
       row_number() OVER (ORDER BY name, id)::int AS payer_key,
       name,
       CASE ownership
         WHEN 'GOVERNMENT' THEN 'Government'
         WHEN 'PRIVATE' THEN 'Private'
         WHEN 'NO_INSURANCE' THEN 'No insurance'
       END AS plan_type,
       seed_label
FROM all_payers;
ALTER TABLE mart.payers ADD PRIMARY KEY (payer_id);
ALTER TABLE mart.payers ALTER COLUMN plan_type SET NOT NULL;

CREATE TABLE mart.organizations AS
WITH all_orgs AS (
  SELECT id, name, city, state, zip, NULL::text AS seed_label FROM raw.organizations
  UNION ALL
  SELECT id, name, city, state, zip, label FROM seed.organizations
)
SELECT id AS organization_id,
       row_number() OVER (ORDER BY name, id)::int AS organization_key,
       name, city, state, left(zip, 5) AS zip, seed_label
FROM all_orgs;
ALTER TABLE mart.organizations ADD PRIMARY KEY (organization_id);

CREATE TABLE mart.providers AS
WITH all_providers AS (
  SELECT id, organization, name, gender, speciality, city, state, zip, NULL::text AS seed_label
  FROM raw.providers
  UNION ALL
  SELECT id, organization, name, gender, speciality, city, state, zip, label FROM seed.providers
)
SELECT p.id AS provider_id,
       row_number() OVER (ORDER BY p.name, p.id)::int AS provider_key,
       p.organization AS organization_id,
       p.name, p.gender, p.speciality, p.city, p.state, left(p.zip, 5) AS zip, p.seed_label
FROM all_providers p;
ALTER TABLE mart.providers ADD PRIMARY KEY (provider_id);
ALTER TABLE mart.providers ADD FOREIGN KEY (organization_id) REFERENCES mart.organizations;

-- Code descriptions. Clinical tables first. Immunization (CVX) codes appear only on claim
-- lines, because immunizations.csv is not exported; for those, the code's most common
-- NOTES text among texts that at least 11 distinct patients share. No text that only a few
-- patients' rows carry can surface; a code with no such text keeps a NULL description
-- (POLICY.md section 4).
CREATE TABLE mart.codes AS
WITH clinical AS (
  SELECT code, min(description) AS description
  FROM (
    SELECT code, description FROM raw.encounters
    UNION ALL SELECT code, description FROM raw.procedures
    UNION ALL SELECT code, description FROM raw.medications
    UNION ALL SELECT code, description FROM raw.conditions
  ) all_codes
  WHERE code IS NOT NULL AND description IS NOT NULL
  GROUP BY code
), line_notes AS (
  SELECT t.procedurecode AS code, t.notes,
         count(*) AS lines, count(DISTINCT t.patientid) AS patients
  FROM raw.claims_transactions t
  WHERE t.type = 'CHARGE' AND t.procedurecode IS NOT NULL AND t.notes IS NOT NULL
    AND NOT EXISTS (SELECT 1 FROM clinical c WHERE c.code = t.procedurecode)
  GROUP BY t.procedurecode, t.notes
), line_only AS (
  SELECT DISTINCT ON (code) code, notes AS description
  FROM line_notes
  WHERE patients >= 11
  ORDER BY code, lines DESC, notes
)
SELECT code, regexp_replace(description, '\s+', ' ', 'g') AS description, 'clinical' AS source
FROM clinical
UNION ALL
SELECT code, regexp_replace(description, '\s+', ' ', 'g'), 'claim line' FROM line_only;
ALTER TABLE mart.codes ADD PRIMARY KEY (code);

-- Encounters in the window, with seeded reassignments applied -----------------------

CREATE TABLE mart.encounters AS
SELECT e.id AS encounter_id,
       row_number() OVER (ORDER BY ext.hmac('supervisor:encounter:' || e.id::text,
                                             current_setting('claimlens.surrogate_key'), 'sha256'))
         AS encounter_key_supervisor,
       row_number() OVER (ORDER BY ext.hmac('analyst:encounter:' || e.id::text,
                                             current_setting('claimlens.surrogate_key'), 'sha256'))
         AS encounter_key_analyst,
       e.patient AS patient_id,
       e.start AS start_at,
       e.stop AS stop_at,
       e.start::date AS service_date,
       date_trunc('month', e.start)::date AS service_month,
       floor(extract(epoch FROM e.stop - e.start) / 60)::int AS duration_minutes,
       e.encounterclass AS encounter_class,
       e.code,
       regexp_replace(e.description, '\s+', ' ', 'g') AS description,
       e.reasoncode AS reason_code,
       e.reasondescription AS reason_description,
       coalesce(o.organization_id, e.organization) AS organization_id,
       coalesce(o.provider_id, e.provider) AS provider_id,
       coalesce(o.payer_id, e.payer) AS payer_id,
       o.label AS seed_label
FROM raw.encounters e
LEFT JOIN seed.encounter_overrides o ON o.encounter_id = e.id
WHERE e.start >= :'window_start' AND e.start < :'reference_date'
ORDER BY ext.hmac('storage:encounter:' || e.id::text,
                  current_setting('claimlens.surrogate_key'), 'sha256');
ALTER TABLE mart.encounters ADD PRIMARY KEY (encounter_id);
ALTER TABLE mart.encounters
  ADD FOREIGN KEY (patient_id) REFERENCES mart.patients,
  ADD FOREIGN KEY (organization_id) REFERENCES mart.organizations,
  ADD FOREIGN KEY (provider_id) REFERENCES mart.providers,
  ADD FOREIGN KEY (payer_id) REFERENCES mart.payers;
CREATE INDEX ON mart.encounters (patient_id);
-- The role views expose these keys, so a lookup or join on one must not scan the table.
CREATE UNIQUE INDEX ON mart.encounters (encounter_key_supervisor);
CREATE UNIQUE INDEX ON mart.encounters (encounter_key_analyst);

-- Claim lines from the ledger ------------------------------------------------------
-- A line is a CHARGE row plus the payments and transfers after it, up to the next CHARGE,
-- in CHARGEID order. The balance holder is the transfer type of the latest CHARGE or
-- TRANSFERIN row: 1 primary payer, 2 secondary payer, p patient. A payment is the payer's
-- when an insurer holds the balance and the method is not COPAY (D39).

CREATE TABLE mart.claim_lines AS
WITH tx AS (
  SELECT t.claimid, t.chargeid, t.type, t.method, t.amount, t.payments, t.adjustments,
         t.outstanding, t.procedurecode, t.units,
         count(*) FILTER (WHERE t.type = 'CHARGE') OVER w AS line_no,
         right(max(lpad(t.chargeid::text, 12, '0') || coalesce(t.transfertype, '?'))
                 FILTER (WHERE t.type IN ('CHARGE', 'TRANSFERIN')) OVER w, 1) AS holder
  FROM raw.claims_transactions t
  JOIN raw.claims c ON c.id = t.claimid
  WHERE c.servicedate >= :'window_start' AND c.servicedate < :'reference_date'
  WINDOW w AS (PARTITION BY t.claimid ORDER BY t.chargeid)
), lines AS (
  SELECT claimid AS claim_id,
         line_no::int AS line_no,
         min(chargeid) AS charge_id,
         min(procedurecode) FILTER (WHERE type = 'CHARGE') AS procedure_code,
         min(units) FILTER (WHERE type = 'CHARGE') AS units,
         min(holder) FILTER (WHERE type = 'CHARGE') AS billed_to,
         sum(amount) FILTER (WHERE type = 'CHARGE') AS charge,
         coalesce(sum(payments) FILTER (
           WHERE type = 'PAYMENT' AND holder IN ('1', '2') AND method IS DISTINCT FROM 'COPAY'
         ), 0) AS payer_paid,
         coalesce(sum(payments) FILTER (
           WHERE type = 'PAYMENT' AND NOT (holder IN ('1', '2') AND method IS DISTINCT FROM 'COPAY')
         ), 0) AS patient_paid,
         coalesce(sum(adjustments), 0) AS adjustments,
         (array_agg(outstanding ORDER BY chargeid DESC))[1] AS outstanding
  FROM tx
  GROUP BY claimid, line_no
)
SELECT l.claim_id, l.line_no, l.charge_id, l.procedure_code, cd.description, l.units,
       CASE l.billed_to
         WHEN '1' THEN 'primary payer'
         WHEN '2' THEN 'secondary payer'
         WHEN 'p' THEN 'patient'
       END AS billed_to,
       l.charge, l.payer_paid, l.patient_paid, l.adjustments, l.outstanding
FROM lines l
LEFT JOIN mart.codes cd ON cd.code = l.procedure_code
ORDER BY ext.hmac('storage:line:' || l.claim_id::text || ':' || l.line_no::text,
                  current_setting('claimlens.surrogate_key'), 'sha256');
ALTER TABLE mart.claim_lines ADD PRIMARY KEY (claim_id, line_no);
-- The balance checks compare with <>, which a NULL passes, and a NULL would drop out of
-- every sum, so a NULL in the ledger fails the build here instead.
ALTER TABLE mart.claim_lines
  ALTER COLUMN charge SET NOT NULL,
  ALTER COLUMN payer_paid SET NOT NULL,
  ALTER COLUMN patient_paid SET NOT NULL,
  ALTER COLUMN adjustments SET NOT NULL,
  ALTER COLUMN outstanding SET NOT NULL;

-- Claims ---------------------------------------------------------------------------

CREATE TABLE mart.claims AS
WITH totals AS (
  SELECT claim_id,
         count(*)::int AS line_count,
         sum(charge) AS charges,
         sum(payer_paid) AS payer_paid,
         sum(patient_paid) AS patient_paid,
         sum(adjustments) AS adjustments,
         sum(outstanding) AS outstanding,
         min(procedure_code) FILTER (WHERE line_no = 1) AS first_code
  FROM mart.claim_lines
  GROUP BY claim_id
)
SELECT c.id AS claim_id,
       row_number() OVER (ORDER BY ext.hmac('supervisor:claim:' || c.id::text,
                                             current_setting('claimlens.surrogate_key'), 'sha256'))
         AS claim_key_supervisor,
       row_number() OVER (ORDER BY ext.hmac('analyst:claim:' || c.id::text,
                                             current_setting('claimlens.surrogate_key'), 'sha256'))
         AS claim_key_analyst,
       c.appointmentid AS encounter_id,
       c.patientid AS patient_id,
       CASE WHEN t.first_code = e.code THEN 'encounter' ELSE 'medication' END AS claim_kind,
       c.servicedate AS service_at,
       c.servicedate::date AS service_date,
       date_trunc('month', c.servicedate)::date AS service_month,
       e.payer_id,
       e.organization_id,
       e.provider_id,
       c.diagnosis1 AS primary_diagnosis_code,
       dx.description AS primary_diagnosis,
       t.line_count, t.charges, t.payer_paid, t.patient_paid, t.adjustments, t.outstanding,
       e.seed_label
FROM raw.claims c
JOIN totals t ON t.claim_id = c.id
JOIN mart.encounters e ON e.encounter_id = c.appointmentid
LEFT JOIN mart.codes dx ON dx.code = c.diagnosis1
WHERE c.servicedate >= :'window_start' AND c.servicedate < :'reference_date'
ORDER BY ext.hmac('storage:claim:' || c.id::text,
                  current_setting('claimlens.surrogate_key'), 'sha256');
ALTER TABLE mart.claims ADD PRIMARY KEY (claim_id);
ALTER TABLE mart.claims
  ALTER COLUMN line_count SET NOT NULL,
  ALTER COLUMN charges SET NOT NULL,
  ALTER COLUMN payer_paid SET NOT NULL,
  ALTER COLUMN patient_paid SET NOT NULL,
  ALTER COLUMN adjustments SET NOT NULL,
  ALTER COLUMN outstanding SET NOT NULL;
ALTER TABLE mart.claims
  ADD FOREIGN KEY (encounter_id) REFERENCES mart.encounters,
  ADD FOREIGN KEY (patient_id) REFERENCES mart.patients,
  ADD FOREIGN KEY (payer_id) REFERENCES mart.payers;
ALTER TABLE mart.claim_lines ADD FOREIGN KEY (claim_id) REFERENCES mart.claims;
CREATE INDEX ON mart.claims (patient_id);
CREATE INDEX ON mart.claims (encounter_id);
CREATE INDEX ON mart.claims (service_month, payer_id);
CREATE UNIQUE INDEX ON mart.claims (claim_key_supervisor);
CREATE UNIQUE INDEX ON mart.claims (claim_key_analyst);
-- One encounter claim per encounter (D39); a second one fails the build here.
CREATE UNIQUE INDEX ON mart.claims (encounter_id) WHERE claim_kind = 'encounter';

-- Clinical facts -------------------------------------------------------------------
-- Procedures and medications belong to the window through their encounter, as the claims
-- that bill them do. Conditions are kept when they are active at any time in the window,
-- so a diagnosis made before it still describes the patient; the diagnosing encounter is
-- kept only when it is in the window.

CREATE TABLE mart.conditions AS
SELECT c.patient AS patient_id,
       e.encounter_id,
       c.start AS onset_date,
       c.stop AS resolved_date,
       date_trunc('month', c.start)::date AS onset_month,
       date_trunc('month', c.stop)::date AS resolved_month,
       c.code,
       regexp_replace(c.description, '\s+', ' ', 'g') AS description
FROM raw.conditions c
LEFT JOIN mart.encounters e ON e.encounter_id = c.encounter
WHERE c.start < :'reference_date' AND (c.stop IS NULL OR c.stop >= :'window_start')
ORDER BY ext.hmac('storage:condition:' || concat_ws(':', c.patient, c.encounter, c.code, c.start),
                  current_setting('claimlens.surrogate_key'), 'sha256');
ALTER TABLE mart.conditions
  ADD FOREIGN KEY (patient_id) REFERENCES mart.patients,
  ADD FOREIGN KEY (encounter_id) REFERENCES mart.encounters;
CREATE INDEX ON mart.conditions (patient_id);
CREATE INDEX ON mart.conditions (code);

CREATE TABLE mart.procedures AS
SELECT p.patient AS patient_id,
       e.encounter_id,
       p.start AS performed_at,
       date_trunc('month', p.start)::date AS service_month,
       p.code,
       regexp_replace(p.description, '\s+', ' ', 'g') AS description,
       p.reasoncode AS reason_code,
       regexp_replace(p.reasondescription, '\s+', ' ', 'g') AS reason_description
FROM raw.procedures p
JOIN mart.encounters e ON e.encounter_id = p.encounter
ORDER BY ext.hmac('storage:procedure:' || concat_ws(':', p.patient, p.encounter, p.code, p.start),
                  current_setting('claimlens.surrogate_key'), 'sha256');
ALTER TABLE mart.procedures
  ADD FOREIGN KEY (patient_id) REFERENCES mart.patients,
  ADD FOREIGN KEY (encounter_id) REFERENCES mart.encounters;
CREATE INDEX ON mart.procedures (encounter_id);

CREATE TABLE mart.medications AS
SELECT m.patient AS patient_id,
       e.encounter_id,
       m.start AS start_at,
       m.stop AS stop_at,
       date_trunc('month', m.start)::date AS start_month,
       date_trunc('month', m.stop)::date AS stop_month,
       m.code,
       regexp_replace(m.description, '\s+', ' ', 'g') AS description,
       m.dispenses,
       m.reasoncode AS reason_code,
       regexp_replace(m.reasondescription, '\s+', ' ', 'g') AS reason_description
FROM raw.medications m
JOIN mart.encounters e ON e.encounter_id = m.encounter
ORDER BY ext.hmac('storage:medication:' || concat_ws(':', m.patient, m.encounter, m.code, m.start),
                  current_setting('claimlens.surrogate_key'), 'sha256');
ALTER TABLE mart.medications
  ADD FOREIGN KEY (patient_id) REFERENCES mart.patients,
  ADD FOREIGN KEY (encounter_id) REFERENCES mart.encounters;
CREATE INDEX ON mart.medications (encounter_id);

-- Member months --------------------------------------------------------------------
-- A patient is a member for a month when a coverage span covers the first day of that
-- month. Spans never overlap, so each patient counts at most once per month.

CREATE TABLE mart.member_months AS
WITH spans AS (
  SELECT pt.patient, coalesce(co.payer_id, pt.payer) AS payer_id,
         pt.start_date, pt.end_date, co.label AS seed_label
  FROM raw.payer_transitions pt
  LEFT JOIN seed.coverage_overrides co ON co.transition_row_id = pt.row_id
  WHERE pt.end_date > :'window_start' AND pt.start_date < :'reference_date'
), months AS (
  SELECT month::date AS month
  FROM generate_series(:'window_start'::date, :'reference_date'::date - 1, interval '1 month') month
)
SELECT s.patient AS patient_id, m.month, s.payer_id, s.seed_label
FROM months m
JOIN spans s ON s.start_date <= m.month AND m.month < s.end_date
ORDER BY ext.hmac('storage:member_month:' || concat_ws(':', s.patient, m.month),
                  current_setting('claimlens.surrogate_key'), 'sha256');
ALTER TABLE mart.member_months ADD PRIMARY KEY (patient_id, month);
ALTER TABLE mart.member_months
  ADD FOREIGN KEY (patient_id) REFERENCES mart.patients,
  ADD FOREIGN KEY (payer_id) REFERENCES mart.payers;
CREATE INDEX ON mart.member_months (month, payer_id);

ANALYZE mart.county_population, mart.patients, mart.payers, mart.organizations,
  mart.providers, mart.codes, mart.encounters, mart.claim_lines, mart.claims,
  mart.conditions, mart.procedures, mart.medications, mart.member_months;
