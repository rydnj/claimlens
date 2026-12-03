-- 13_raw_reference.sql: Synthea's own town populations for the generated state, taken
-- from geography/demographics.csv in the pinned jar by `python -m datagen load`.
-- The analyst view's small-county rule uses them (POLICY.md section 4, D24).

SET ROLE cl_owner;
CREATE TABLE raw.demographics (
  county text NOT NULL,
  town text NOT NULL,
  population integer NOT NULL CHECK (population >= 0)
);
COMMENT ON TABLE raw.demographics IS
  'Town populations (2015 estimates) for the generated state, from the pinned Synthea jar.';
RESET ROLE;

\set f '/import/runs/' :run '/reference/demographics.csv'
COPY raw.demographics FROM :'f' WITH (FORMAT csv, HEADER true, ENCODING 'UTF8');
ANALYZE raw.demographics;
