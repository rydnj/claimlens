-- 11_raw_load.sql: COPY every CSV of run :run into raw.
-- Synthea strips commas and line breaks from values instead of quoting them, and
-- no value contains a double quote, so QUOTE is a byte that never occurs.
-- `python -m datagen load` checks every CSV header against datagen/csv_headers.json first.

\set csv_dir '/import/runs/' :run '/csv/'

\set f :csv_dir 'patients.csv'
COPY raw.patients FROM :'f' WITH (FORMAT csv, HEADER true, QUOTE E'\x01', ENCODING 'UTF8');
\set f :csv_dir 'organizations.csv'
COPY raw.organizations FROM :'f' WITH (FORMAT csv, HEADER true, QUOTE E'\x01', ENCODING 'UTF8');
\set f :csv_dir 'providers.csv'
COPY raw.providers FROM :'f' WITH (FORMAT csv, HEADER true, QUOTE E'\x01', ENCODING 'UTF8');
\set f :csv_dir 'payers.csv'
COPY raw.payers FROM :'f' WITH (FORMAT csv, HEADER true, QUOTE E'\x01', ENCODING 'UTF8');
\set f :csv_dir 'payer_transitions.csv'
COPY raw.payer_transitions FROM :'f' WITH (FORMAT csv, HEADER true, QUOTE E'\x01', ENCODING 'UTF8');
\set f :csv_dir 'encounters.csv'
COPY raw.encounters FROM :'f' WITH (FORMAT csv, HEADER true, QUOTE E'\x01', ENCODING 'UTF8');
\set f :csv_dir 'conditions.csv'
COPY raw.conditions FROM :'f' WITH (FORMAT csv, HEADER true, QUOTE E'\x01', ENCODING 'UTF8');
\set f :csv_dir 'procedures.csv'
COPY raw.procedures FROM :'f' WITH (FORMAT csv, HEADER true, QUOTE E'\x01', ENCODING 'UTF8');
\set f :csv_dir 'medications.csv'
COPY raw.medications FROM :'f' WITH (FORMAT csv, HEADER true, QUOTE E'\x01', ENCODING 'UTF8');
\set f :csv_dir 'claims.csv'
COPY raw.claims FROM :'f' WITH (FORMAT csv, HEADER true, QUOTE E'\x01', ENCODING 'UTF8');
\set f :csv_dir 'claims_transactions.csv'
COPY raw.claims_transactions FROM :'f' WITH (FORMAT csv, HEADER true, QUOTE E'\x01', ENCODING 'UTF8');

-- Which run is loaded, so tests can compare row counts with that run's run.json.
SET ROLE cl_owner;
CREATE TABLE raw.load_info (run text NOT NULL, loaded_at timestamptz NOT NULL DEFAULT now());
INSERT INTO raw.load_info (run) VALUES (:'run');
COMMENT ON TABLE raw.load_info IS 'The data/synthea/runs entry loaded into raw, and when.';
RESET ROLE;
