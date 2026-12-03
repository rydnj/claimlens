-- 12_raw_keys.sql: primary keys, foreign keys and join indexes on raw, then statistics.
-- Added after COPY so the load is a plain append. Every foreign key below held with
-- zero orphans on the pinned run; if a future run breaks one, the build stops here.

SET ROLE cl_owner;

-- The four tables without a natural key get a surrogate. Nothing depends on its values.
ALTER TABLE raw.conditions ADD COLUMN row_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY;
ALTER TABLE raw.procedures ADD COLUMN row_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY;
ALTER TABLE raw.medications ADD COLUMN row_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY;
ALTER TABLE raw.payer_transitions ADD COLUMN row_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY;

ALTER TABLE raw.patients ADD PRIMARY KEY (id);
ALTER TABLE raw.payers ADD PRIMARY KEY (id);
ALTER TABLE raw.organizations ADD PRIMARY KEY (id);
ALTER TABLE raw.providers ADD PRIMARY KEY (id);
ALTER TABLE raw.encounters ADD PRIMARY KEY (id);
ALTER TABLE raw.claims ADD PRIMARY KEY (id);
ALTER TABLE raw.claims_transactions ADD PRIMARY KEY (id);
-- A claim's lines are its CHARGE rows in CHARGEID order (DECISIONS.md, D20).
ALTER TABLE raw.claims_transactions ADD UNIQUE (claimid, chargeid);

ALTER TABLE raw.providers ADD FOREIGN KEY (organization) REFERENCES raw.organizations;

ALTER TABLE raw.encounters
  ADD FOREIGN KEY (patient) REFERENCES raw.patients,
  ADD FOREIGN KEY (organization) REFERENCES raw.organizations,
  ADD FOREIGN KEY (provider) REFERENCES raw.providers,
  ADD FOREIGN KEY (payer) REFERENCES raw.payers;

ALTER TABLE raw.conditions
  ADD FOREIGN KEY (patient) REFERENCES raw.patients,
  ADD FOREIGN KEY (encounter) REFERENCES raw.encounters;

ALTER TABLE raw.procedures
  ADD FOREIGN KEY (patient) REFERENCES raw.patients,
  ADD FOREIGN KEY (encounter) REFERENCES raw.encounters;

ALTER TABLE raw.medications
  ADD FOREIGN KEY (patient) REFERENCES raw.patients,
  ADD FOREIGN KEY (payer) REFERENCES raw.payers,
  ADD FOREIGN KEY (encounter) REFERENCES raw.encounters;

ALTER TABLE raw.claims
  ADD FOREIGN KEY (patientid) REFERENCES raw.patients,
  ADD FOREIGN KEY (providerid) REFERENCES raw.providers,
  ADD FOREIGN KEY (referringproviderid) REFERENCES raw.providers,
  ADD FOREIGN KEY (supervisingproviderid) REFERENCES raw.providers,
  ADD FOREIGN KEY (appointmentid) REFERENCES raw.encounters;

ALTER TABLE raw.claims_transactions
  ADD FOREIGN KEY (claimid) REFERENCES raw.claims,
  ADD FOREIGN KEY (patientid) REFERENCES raw.patients,
  ADD FOREIGN KEY (placeofservice) REFERENCES raw.organizations,
  ADD FOREIGN KEY (appointmentid) REFERENCES raw.encounters,
  ADD FOREIGN KEY (providerid) REFERENCES raw.providers,
  ADD FOREIGN KEY (supervisingproviderid) REFERENCES raw.providers;

ALTER TABLE raw.payer_transitions
  ADD FOREIGN KEY (patient) REFERENCES raw.patients,
  ADD FOREIGN KEY (payer) REFERENCES raw.payers,
  ADD FOREIGN KEY (secondary_payer) REFERENCES raw.payers;

-- Join paths the mart build uses.
CREATE INDEX ON raw.encounters (patient);
CREATE INDEX ON raw.conditions (encounter);
CREATE INDEX ON raw.procedures (encounter);
CREATE INDEX ON raw.medications (encounter);
CREATE INDEX ON raw.claims (appointmentid);
CREATE INDEX ON raw.claims (patientid);
CREATE INDEX ON raw.payer_transitions (patient);

ANALYZE raw.patients, raw.encounters, raw.conditions, raw.procedures, raw.medications,
  raw.claims, raw.claims_transactions, raw.payers, raw.payer_transitions,
  raw.organizations, raw.providers;
