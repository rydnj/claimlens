-- 10_raw_tables.sql: one typed table per Synthea CSV, columns in CSV order with
-- Synthea's names lower-cased. Types come from profiling every value of the pinned
-- run: codes, ZIPs and FIPS stay text (leading zeros), money is numeric, ids are uuid.
-- Keys are added after the load, in 12_raw_keys.sql.

SET ROLE cl_owner;

CREATE TABLE raw.patients (
  id uuid NOT NULL,
  birthdate date NOT NULL,
  deathdate date,
  ssn text,
  drivers text,
  passport text,
  prefix text,
  first text,
  middle text,
  last text,
  suffix text,
  maiden text,
  marital text,
  race text,
  ethnicity text,
  gender text,
  birthplace text,
  address text,
  city text,
  state text,
  county text,
  fips text,
  zip text,
  lat double precision,
  lon double precision,
  healthcare_expenses numeric,
  healthcare_coverage numeric,
  income integer
);

CREATE TABLE raw.encounters (
  id uuid NOT NULL,
  start timestamptz NOT NULL,
  stop timestamptz,
  patient uuid NOT NULL,
  organization uuid,
  provider uuid,
  payer uuid,
  encounterclass text,
  code text,
  description text,
  base_encounter_cost numeric,
  total_claim_cost numeric,
  payer_coverage numeric,
  reasoncode text,
  reasondescription text
);

CREATE TABLE raw.conditions (
  start date NOT NULL,
  stop date,
  patient uuid NOT NULL,
  encounter uuid,
  system text,
  code text,
  description text
);

CREATE TABLE raw.procedures (
  start timestamptz NOT NULL,
  stop timestamptz,
  patient uuid NOT NULL,
  encounter uuid,
  system text,
  code text,
  description text,
  base_cost numeric,
  reasoncode text,
  reasondescription text
);

CREATE TABLE raw.medications (
  start timestamptz NOT NULL,
  stop timestamptz,
  patient uuid NOT NULL,
  payer uuid,
  encounter uuid,
  code text,
  description text,
  base_cost numeric,
  payer_coverage numeric,
  dispenses integer,
  totalcost numeric,
  reasoncode text,
  reasondescription text
);

CREATE TABLE raw.claims (
  id uuid NOT NULL,
  patientid uuid NOT NULL,
  providerid uuid,
  primarypatientinsuranceid uuid,
  secondarypatientinsuranceid uuid,
  departmentid integer,
  patientdepartmentid integer,
  diagnosis1 text,
  diagnosis2 text,
  diagnosis3 text,
  diagnosis4 text,
  diagnosis5 text,
  diagnosis6 text,
  diagnosis7 text,
  diagnosis8 text,
  referringproviderid uuid,
  appointmentid uuid,
  currentillnessdate timestamptz,
  servicedate timestamptz,
  supervisingproviderid uuid,
  status1 text,
  status2 text,
  statusp text,
  outstanding1 numeric,
  outstanding2 numeric,
  outstandingp numeric,
  lastbilleddate1 timestamptz,
  lastbilleddate2 timestamptz,
  lastbilleddatep timestamptz,
  healthcareclaimtypeid1 integer,
  healthcareclaimtypeid2 integer
);

CREATE TABLE raw.claims_transactions (
  id uuid NOT NULL,
  claimid uuid NOT NULL,
  chargeid integer NOT NULL,
  patientid uuid NOT NULL,
  type text NOT NULL,
  amount numeric,
  method text,
  fromdate timestamptz,
  todate timestamptz,
  placeofservice uuid,
  procedurecode text,
  modifier1 text,
  modifier2 text,
  diagnosisref1 integer,
  diagnosisref2 integer,
  diagnosisref3 integer,
  diagnosisref4 integer,
  units integer,
  departmentid integer,
  notes text,
  unitamount numeric,
  transferoutid integer,
  transfertype text,
  payments numeric,
  adjustments numeric,
  transfers numeric,
  outstanding numeric,
  appointmentid uuid,
  linenote text,
  patientinsuranceid uuid,
  feescheduleid integer,
  providerid uuid,
  supervisingproviderid uuid
);

CREATE TABLE raw.payers (
  id uuid NOT NULL,
  name text NOT NULL,
  ownership text,
  address text,
  city text,
  state_headquartered text,
  zip text,
  phone text,
  amount_covered numeric,
  amount_uncovered numeric,
  revenue numeric,
  covered_encounters integer,
  uncovered_encounters integer,
  covered_medications integer,
  uncovered_medications integer,
  covered_procedures integer,
  uncovered_procedures integer,
  covered_immunizations integer,
  uncovered_immunizations integer,
  unique_customers integer,
  qols_avg double precision,
  member_months integer
);

CREATE TABLE raw.payer_transitions (
  patient uuid NOT NULL,
  memberid uuid,
  start_date timestamptz NOT NULL,
  end_date timestamptz,
  payer uuid NOT NULL,
  secondary_payer uuid,
  plan_ownership text,
  owner_name text
);

CREATE TABLE raw.organizations (
  id uuid NOT NULL,
  name text NOT NULL,
  address text,
  city text,
  state text,
  zip text,
  lat double precision,
  lon double precision,
  phone text,
  revenue numeric,
  utilization integer
);

CREATE TABLE raw.providers (
  id uuid NOT NULL,
  organization uuid,
  name text NOT NULL,
  gender text,
  speciality text,
  address text,
  city text,
  state text,
  zip text,
  lat double precision,
  lon double precision,
  encounters integer,
  procedures integer
);
