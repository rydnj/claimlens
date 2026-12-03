-- 50_roles_grants.sql: the database login roles, their settings and their grants
-- (POLICY.md section 6, D12, D42).
--
--   cl_sales, cl_supervisor, cl_analyst   one per user role; each reads its own view
--                                         schema and nothing else
--   cl_audit_writer, cl_policy_reader     the MCP server's service roles; their table
--                                         grants come with the audit and fingerprint
--                                         tables (Phase 2)
--   cl_question_writer                    the agent API's service role; it records each
--                                         question in the audit schema (Phase 3)
--
-- Roles belong to the cluster and outlive a rebuild, so each one is created once and its
-- password, attributes and settings are reset on every build. Passwords come from the
-- environment of this file's psql call alone (datagen/load.py hands them over from the
-- .env that scripts/init_env.py writes) and are only ever sent with statement and error
-- logging off, so no statement that carries one reaches the server log.

SET log_statement = 'none';
SET log_min_duration_statement = -1;
SET log_min_messages = panic;
SET log_min_error_statement = panic;

SELECT format('CREATE ROLE %I', r)
FROM unnest(ARRAY['cl_sales', 'cl_supervisor', 'cl_analyst',
                  'cl_audit_writer', 'cl_policy_reader', 'cl_question_writer']) AS r
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = r)
\gexec

\getenv pw_sales CL_SALES_PASSWORD
\getenv pw_supervisor CL_SUPERVISOR_PASSWORD
\getenv pw_analyst CL_ANALYST_PASSWORD
\getenv pw_audit_writer CL_AUDIT_WRITER_PASSWORD
\getenv pw_policy_reader CL_POLICY_READER_PASSWORD
\getenv pw_question_writer CL_QUESTION_WRITER_PASSWORD
SET claimlens.pw_cl_sales = :'pw_sales';
SET claimlens.pw_cl_supervisor = :'pw_supervisor';
SET claimlens.pw_cl_analyst = :'pw_analyst';
SET claimlens.pw_cl_audit_writer = :'pw_audit_writer';
SET claimlens.pw_cl_policy_reader = :'pw_policy_reader';
SET claimlens.pw_cl_question_writer = :'pw_question_writer';
\unset pw_sales
\unset pw_supervisor
\unset pw_analyst
\unset pw_audit_writer
\unset pw_policy_reader
\unset pw_question_writer

DO $$
DECLARE
  r text;
  pw text;
BEGIN
  FOREACH r IN ARRAY ARRAY['cl_sales', 'cl_supervisor', 'cl_analyst',
                           'cl_audit_writer', 'cl_policy_reader', 'cl_question_writer'] LOOP
    pw := current_setting('claimlens.pw_' || r);
    IF length(pw) < 24 THEN
      RAISE EXCEPTION 'the password for % is shorter than 24 characters', r;
    END IF;
    -- Nothing but login: no superuser, no role or database creation, no replication,
    -- no row-security bypass, no inherited privileges.
    EXECUTE format('ALTER ROLE %I WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT '
                   'NOREPLICATION NOBYPASSRLS CONNECTION LIMIT %s PASSWORD %L',
                   r, CASE WHEN r IN ('cl_sales', 'cl_supervisor', 'cl_analyst') THEN 10
                          ELSE 5 END,
                   pw);
    EXECUTE format('ALTER ROLE %I RESET ALL', r);
  END LOOP;
END
$$;

RESET claimlens.pw_cl_sales;
RESET claimlens.pw_cl_supervisor;
RESET claimlens.pw_cl_analyst;
RESET claimlens.pw_cl_audit_writer;
RESET claimlens.pw_cl_policy_reader;
RESET claimlens.pw_cl_question_writer;
RESET log_statement;
RESET log_min_duration_statement;
RESET log_min_messages;
RESET log_min_error_statement;

-- A login role may set its own defaults for one database (ALTER ROLE <itself> IN DATABASE
-- ... SET), which RESET ALL above leaves in place, and the executor does not set every
-- setting per transaction; remove each such default.
SELECT format('ALTER ROLE %I IN DATABASE %I RESET ALL', r.rolname, d.datname)
FROM pg_db_role_setting s
JOIN pg_roles r ON r.oid = s.setrole
JOIN pg_database d ON d.oid = s.setdatabase
WHERE r.rolname IN ('cl_sales', 'cl_supervisor', 'cl_analyst',
                    'cl_audit_writer', 'cl_policy_reader', 'cl_question_writer')
\gexec

-- No login role may be a member of another role, so none can SET ROLE to anything.
SELECT format('REVOKE %I FROM %I', g.rolname, m.rolname)
FROM pg_auth_members am
JOIN pg_roles g ON g.oid = am.roleid
JOIN pg_roles m ON m.oid = am.member
WHERE m.rolname IN ('cl_sales', 'cl_supervisor', 'cl_analyst',
                    'cl_audit_writer', 'cl_policy_reader', 'cl_question_writer')
\gexec

-- Session settings for the user roles. temp_file_limit can be changed only by a
-- superuser, so no session can lift it; the executor also sets the others per
-- transaction with SET LOCAL (Phase 2).
ALTER ROLE cl_sales SET search_path = v_sales;
ALTER ROLE cl_supervisor SET search_path = v_supervisor;
ALTER ROLE cl_analyst SET search_path = v_analyst;

SELECT format('ALTER ROLE %I SET %s = %L', r, s.name, s.value)
FROM unnest(ARRAY['cl_sales', 'cl_supervisor', 'cl_analyst']) AS r
CROSS JOIN (VALUES
  ('default_transaction_read_only', 'on'),
  ('statement_timeout', '10s'),
  ('lock_timeout', '5s'),
  ('idle_in_transaction_session_timeout', '60s'),
  ('work_mem', '32MB'),
  -- work_mem bounds each sort or hash step of each process: no doubling for hashes, and
  -- no parallel workers that would each take their own.
  ('hash_mem_multiplier', '1'),
  ('max_parallel_workers_per_gather', '0'),
  ('temp_file_limit', '1GB'),
  ('timezone', 'UTC')
) AS s(name, value)
\gexec

ALTER ROLE cl_audit_writer SET search_path = audit;
ALTER ROLE cl_audit_writer SET statement_timeout = '5s';
ALTER ROLE cl_audit_writer SET timezone = 'UTC';
ALTER ROLE cl_policy_reader SET search_path = policy;
ALTER ROLE cl_policy_reader SET default_transaction_read_only = on;
ALTER ROLE cl_policy_reader SET statement_timeout = '5s';
ALTER ROLE cl_policy_reader SET timezone = 'UTC';
ALTER ROLE cl_question_writer SET search_path = audit;
ALTER ROLE cl_question_writer SET statement_timeout = '5s';
ALTER ROLE cl_question_writer SET timezone = 'UTC';

-- Grants: connect, then usage on the role's own schema and SELECT on its views. Nothing
-- on raw, seed, mart, ext, public or another role's schema. 42_v_sales.sql runs before
-- this file, so the sales grant covers its tables once they exist.
GRANT CONNECT ON DATABASE :"DBNAME"
  TO cl_sales, cl_supervisor, cl_analyst, cl_audit_writer, cl_policy_reader,
     cl_question_writer;

-- initdb leaves CONNECT and TEMPORARY for PUBLIC on postgres and template1, and in those
-- databases nothing above applies: a login role would find pg_stat_activity, set_config
-- and temporary tables open. Only the admin needs them.
REVOKE CONNECT, TEMPORARY ON DATABASE postgres FROM PUBLIC;
REVOKE CONNECT, TEMPORARY ON DATABASE template1 FROM PUBLIC;

-- The audit and policy schemas outlive rebuilds, so their grants are cleared before
-- being given again; 60_audit.sql does the same for the objects in audit.
REVOKE ALL ON SCHEMA audit, policy
  FROM PUBLIC, cl_sales, cl_supervisor, cl_analyst, cl_audit_writer, cl_policy_reader,
       cl_question_writer;

GRANT USAGE ON SCHEMA v_supervisor TO cl_supervisor;
GRANT SELECT ON ALL TABLES IN SCHEMA v_supervisor TO cl_supervisor;
GRANT USAGE ON SCHEMA v_analyst TO cl_analyst;
GRANT SELECT ON ALL TABLES IN SCHEMA v_analyst TO cl_analyst;
GRANT USAGE ON SCHEMA v_sales TO cl_sales;
GRANT SELECT ON ALL TABLES IN SCHEMA v_sales TO cl_sales;
GRANT USAGE ON SCHEMA audit TO cl_audit_writer, cl_question_writer;
GRANT USAGE ON SCHEMA policy TO cl_policy_reader;

-- Functions a session could use to undo its limits or reach other sessions, even if the
-- validator were bypassed: change a setting from inside a SELECT, signal another
-- backend that shares the login, read another session's SQL, or write large objects
-- (the one write PostgreSQL allows every role by default). The file and directory
-- readers are superuser-only already.
REVOKE EXECUTE ON FUNCTION pg_catalog.set_config(text, text, boolean) FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION pg_catalog.pg_terminate_backend(integer, bigint) FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION pg_catalog.pg_cancel_backend(integer) FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION pg_catalog.pg_stat_get_activity(integer) FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION pg_catalog.pg_stat_get_backend_activity(integer) FROM PUBLIC;
REVOKE SELECT ON pg_catalog.pg_stat_activity FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION pg_catalog.lo_creat(integer) FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION pg_catalog.lo_create(oid) FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION pg_catalog.lo_from_bytea(oid, bytea) FROM PUBLIC;
