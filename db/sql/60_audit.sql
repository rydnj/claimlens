-- 60_audit.sql: the append-only audit log (POLICY.md section 9) and the lockout that
-- identifier hits lead to (section 8).
--
--   audit.events        one row per request that reaches the MCP endpoint; the server
--                       inserts as cl_audit_writer, which can do nothing else
--   audit.questions     one row per question the agent API receives, written before
--                       anything runs; the API inserts as cl_question_writer, which can
--                       do nothing else
--   audit.lock_clears   an administrator's record that a subject's lockout was cleared
--   audit.subject_locked(subject)
--                       true once a subject has had three identifier hits within 24
--                       hours since the last clear; cl_audit_writer may call it
--
-- The audit schema survives a rebuild (00_schemas.sql), so the tables are created once.
-- This file checks their layout, then resets the triggers, the function and the grants.
-- Triggers stamp every row with the database's clock and refuse UPDATE, DELETE and
-- TRUNCATE, even for the owner; only a superuser, who could disable them, is trusted.
-- No user role and no service role can read any of the tables.

BEGIN;
SET LOCAL ROLE cl_owner;

CREATE TABLE IF NOT EXISTS audit.events (
  event_id uuid PRIMARY KEY,
  occurred_at timestamptz NOT NULL,
  request_id text,
  correlation_id text,
  client_address text,
  subject text,
  role text CHECK (role IN ('sales', 'supervisor', 'analyst')),
  method text NOT NULL,
  tool text,
  arguments jsonb,
  claimed_question text,
  submitted_sql text,
  executed_sql text,
  row_count integer,
  patient_keys bigint[],
  outcome text NOT NULL
    CHECK (outcome IN ('ok', 'rejected', 'blocked', 'unauthenticated', 'error')),
  reason text,
  hits text[],
  duration_ms integer
);

-- The agent API's own record of each question (POLICY.md section 9). The request id is
-- the agent's, a fresh one per request, and the question's MCP events carry it as their
-- correlation_id; it is recorded once.
CREATE TABLE IF NOT EXISTS audit.questions (
  request_id text PRIMARY KEY,
  occurred_at timestamptz NOT NULL,
  client_address text,
  subject text NOT NULL,
  role text NOT NULL CHECK (role IN ('sales', 'supervisor', 'analyst')),
  question text NOT NULL,
  clarification_asked text,
  clarification_reply text
);

CREATE TABLE IF NOT EXISTS audit.lock_clears (
  subject text NOT NULL,
  cleared_at timestamptz NOT NULL,
  cleared_by text NOT NULL,
  note text
);

-- A table that survived from an older build must have exactly this layout; changing it
-- is an administrator's job (archive the rows, drop the table, rebuild), never a build's.
DO $$
DECLARE
  layouts CONSTANT jsonb := '{
    "events": ["event_id uuid", "occurred_at timestamp with time zone", "request_id text",
               "correlation_id text", "client_address text", "subject text", "role text",
               "method text", "tool text", "arguments jsonb", "claimed_question text",
               "submitted_sql text", "executed_sql text", "row_count integer",
               "patient_keys bigint[]", "outcome text", "reason text", "hits text[]",
               "duration_ms integer"],
    "questions": ["request_id text", "occurred_at timestamp with time zone",
                  "client_address text", "subject text", "role text", "question text",
                  "clarification_asked text", "clarification_reply text"],
    "lock_clears": ["subject text", "cleared_at timestamp with time zone",
                    "cleared_by text", "note text"]
  }';
  t text;
  actual jsonb;
BEGIN
  FOR t IN SELECT jsonb_object_keys(layouts) LOOP
    SELECT jsonb_agg(a.attname || ' ' || format_type(a.atttypid, a.atttypmod) ORDER BY a.attnum)
    INTO actual
    FROM pg_attribute a
    WHERE a.attrelid = format('audit.%I', t)::regclass AND a.attnum > 0 AND NOT a.attisdropped;
    IF actual IS DISTINCT FROM layouts -> t THEN
      RAISE EXCEPTION 'audit.% has an older layout; an administrator must archive and drop it '
                      'before this build can continue', t;
    END IF;
  END LOOP;
END
$$;

CREATE INDEX IF NOT EXISTS events_occurred_at ON audit.events (occurred_at);
CREATE INDEX IF NOT EXISTS events_identifier_hits ON audit.events (subject, occurred_at)
  WHERE reason = 'identifier_match';
CREATE INDEX IF NOT EXISTS lock_clears_subject ON audit.lock_clears (subject, cleared_at);
CREATE INDEX IF NOT EXISTS questions_occurred_at ON audit.questions (occurred_at);
CREATE INDEX IF NOT EXISTS questions_subject ON audit.questions (subject, occurred_at);

COMMENT ON TABLE audit.events IS
  'One row per MCP request: who, which tool, what SQL, what came back and the outcome. Append-only.';
COMMENT ON COLUMN audit.events.claimed_question IS
  'The question the client says it is answering, from request metadata; the agent API keeps the authoritative record.';
COMMENT ON COLUMN audit.events.hits IS
  'Kinds of identifier the output filter matched (never the values).';
COMMENT ON COLUMN audit.events.patient_keys IS
  'Patient keys of the caller''s role that the result returned, so who saw a patient can be answered.';
COMMENT ON TABLE audit.questions IS
  'One row per question the agent API received, written before anything ran. Append-only.';
COMMENT ON COLUMN audit.questions.request_id IS
  'The agent API''s request id; the question''s MCP events carry it as correlation_id.';
COMMENT ON TABLE audit.lock_clears IS
  'An administrator clearing a subject''s lockout. Append-only.';

-- Rows are stamped with the database's clock, so no writer can backdate or postdate one.
CREATE OR REPLACE FUNCTION audit.stamp_event() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $fn$
BEGIN
  NEW.occurred_at := clock_timestamp();
  RETURN NEW;
END
$fn$;

CREATE OR REPLACE FUNCTION audit.stamp_clear() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $fn$
BEGIN
  NEW.cleared_at := clock_timestamp();
  NEW.cleared_by := session_user;
  RETURN NEW;
END
$fn$;

CREATE OR REPLACE FUNCTION audit.refuse_change() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $fn$
BEGIN
  RAISE EXCEPTION 'audit.% is append-only', TG_TABLE_NAME
    USING ERRCODE = 'insufficient_privilege';
END
$fn$;

CREATE OR REPLACE TRIGGER events_stamp BEFORE INSERT ON audit.events
  FOR EACH ROW EXECUTE FUNCTION audit.stamp_event();
CREATE OR REPLACE TRIGGER events_append_only BEFORE UPDATE OR DELETE ON audit.events
  FOR EACH ROW EXECUTE FUNCTION audit.refuse_change();
CREATE OR REPLACE TRIGGER events_no_truncate BEFORE TRUNCATE ON audit.events
  FOR EACH STATEMENT EXECUTE FUNCTION audit.refuse_change();
CREATE OR REPLACE TRIGGER questions_stamp BEFORE INSERT ON audit.questions
  FOR EACH ROW EXECUTE FUNCTION audit.stamp_event();
CREATE OR REPLACE TRIGGER questions_append_only BEFORE UPDATE OR DELETE ON audit.questions
  FOR EACH ROW EXECUTE FUNCTION audit.refuse_change();
CREATE OR REPLACE TRIGGER questions_no_truncate BEFORE TRUNCATE ON audit.questions
  FOR EACH STATEMENT EXECUTE FUNCTION audit.refuse_change();
CREATE OR REPLACE TRIGGER lock_clears_stamp BEFORE INSERT ON audit.lock_clears
  FOR EACH ROW EXECUTE FUNCTION audit.stamp_clear();
CREATE OR REPLACE TRIGGER lock_clears_append_only BEFORE UPDATE OR DELETE ON audit.lock_clears
  FOR EACH ROW EXECUTE FUNCTION audit.refuse_change();
CREATE OR REPLACE TRIGGER lock_clears_no_truncate BEFORE TRUNCATE ON audit.lock_clears
  FOR EACH STATEMENT EXECUTE FUNCTION audit.refuse_change();

-- Three identifier hits within any 24 hours, counting only hits after the subject's last
-- clear, lock the subject out until an administrator inserts a clear. The function runs
-- as the owner, so its caller learns one boolean and reads nothing.
CREATE OR REPLACE FUNCTION audit.subject_locked(p_subject text) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $fn$
  WITH since AS (
    SELECT coalesce(max(c.cleared_at), '-infinity'::timestamptz) AS t
    FROM audit.lock_clears c
    WHERE c.subject = p_subject
  ),
  hits AS (
    SELECT e.occurred_at
    FROM audit.events e, since
    WHERE e.subject = p_subject AND e.reason = 'identifier_match' AND e.occurred_at > since.t
  )
  SELECT EXISTS (
    SELECT 1
    FROM hits h
    WHERE (SELECT count(*) FROM hits w
           WHERE w.occurred_at > h.occurred_at - interval '24 hours'
             AND w.occurred_at <= h.occurred_at) >= 3
  )
$fn$;

RESET ROLE;

-- The log outlives rebuilds and CREATE OR REPLACE keeps a function's grants, so every
-- login role's grants are cleared before the writer's are given again; a stale one
-- would otherwise stay (tests/db/test_audit.py pins the exact list).
REVOKE ALL ON audit.events, audit.questions, audit.lock_clears
  FROM PUBLIC, cl_sales, cl_supervisor, cl_analyst, cl_audit_writer, cl_policy_reader,
       cl_question_writer;
REVOKE ALL ON FUNCTION audit.subject_locked(text), audit.stamp_event(), audit.stamp_clear(),
  audit.refuse_change()
  FROM PUBLIC, cl_sales, cl_supervisor, cl_analyst, cl_audit_writer, cl_policy_reader,
       cl_question_writer;
GRANT INSERT ON audit.events TO cl_audit_writer;
GRANT INSERT ON audit.questions TO cl_question_writer;
GRANT EXECUTE ON FUNCTION audit.subject_locked(text) TO cl_audit_writer;

COMMIT;
ANALYZE audit.events, audit.questions, audit.lock_clears;
