-- 00_schemas.sql: the owner role, the raw, audit and policy schemas, and a locked-down
-- PUBLIC. Run by `python -m datagen load` as the database admin. Everything derived from
-- the CSVs is dropped here and rebuilt; the audit and policy schemas survive a rebuild.
-- Each later file drops and recreates the schema it owns (seed, mart, v_supervisor,
-- v_analyst, v_sales), so `load --from-step N` rebuilds from step N onward.

DO $$
BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'cl_owner') THEN
    CREATE ROLE cl_owner NOLOGIN;
  END IF;
END
$$;

-- Nobody gets anything implicitly: no CONNECT, no TEMP, nothing in public.
REVOKE ALL ON DATABASE :"DBNAME" FROM PUBLIC;
REVOKE ALL ON SCHEMA public FROM PUBLIC;

-- pgcrypto's HMAC numbers the per-role surrogate keys (D25). It lives in a schema that
-- only the owner role may use, so no login role can call it.
CREATE SCHEMA IF NOT EXISTS ext;
REVOKE ALL ON SCHEMA ext FROM PUBLIC;
GRANT USAGE ON SCHEMA ext TO cl_owner;
CREATE EXTENSION IF NOT EXISTS pgcrypto WITH SCHEMA ext;

DROP SCHEMA IF EXISTS v_sales, v_supervisor, v_analyst, mart, seed, raw CASCADE;

CREATE SCHEMA raw AUTHORIZATION cl_owner;
CREATE SCHEMA IF NOT EXISTS audit AUTHORIZATION cl_owner;
CREATE SCHEMA IF NOT EXISTS policy AUTHORIZATION cl_owner;

COMMENT ON SCHEMA raw IS 'Synthea v4.0.0 CSVs exactly as exported; see datagen/synthea.lock.json.';
COMMENT ON SCHEMA audit IS 'Append-only audit log of every tool call.';
COMMENT ON SCHEMA policy IS 'Server-side policy data such as identifier fingerprints.';
