"""Control 3, SQL validation (POLICY.md section 7).

Table-driven. ACCEPTED holds queries the validator lets through; every one must come
back as a single read-only SELECT on the role's own schema, with a top-level row limit,
no comments, and the same SQL when validated again. REJECTED holds queries it refuses,
each with its reason code, including the tricks in the threat model: statements hidden
behind comments or dollar quotes, quoting and case games, CTE shadowing, catalog
lookups, bare words that PostgreSQL runs as functions, casts to catalog types and
value bombs. The DB suite runs ACCEPTED against PostgreSQL to show the regenerated SQL
still runs there.
"""

from __future__ import annotations

import copy
import dataclasses
import datetime as dt
import re
from typing import get_args

import pytest
import sqlglot
from sqlglot import exp

from mcp_server.config import DatabaseSettings
from mcp_server.db import Executor
from mcp_server.metrics import (
    MetricRequest,
    TimeGrain,
    compile_metric,
    load_metrics,
    usable_dimensions,
)
from mcp_server.policy.role_columns import load_role_columns
from mcp_server.policy.roles import Role
from mcp_server.policy.sql_validator import (
    REJECTION_CODES,
    QueryRejectedError,
    SqlValidator,
    ValidatedQuery,
    default_validator,
)

REFERENCE = dt.date(2026, 12, 1)
MAX_ROWS = 1000
ROW_LIMIT = MAX_ROWS + 1  # the executor returns 1,000 rows; a 1,001st marks truncation
VALIDATOR = SqlValidator(load_role_columns(), REFERENCE, max_rows=MAX_ROWS)
CATALOG = load_metrics()
NOT_ISSUED = "the executor runs only queries returned by SqlValidator.validate"

S, A, SALES = Role.SUPERVISOR, Role.ANALYST, Role.SALES

ACCEPTED: list[tuple[Role, str]] = [
    (A, "SELECT count(*) FROM claims"),
    (A, "select CLAIM_KIND, Sum(Charges) from Claims group by 1 order by 2 desc"),
    (A, "SELECT c.claim_kind, sum(c.charges) AS charges FROM v_analyst.claims AS c GROUP BY 1"),
    (A, "SELECT count(*) FROM V_ANALYST.CLAIMS"),
    (
        A,
        "WITH paid AS (SELECT payer_key, sum(payer_paid) AS paid FROM claims GROUP BY payer_key)"
        " SELECT p.name, paid.paid FROM paid JOIN payers p ON p.payer_key = paid.payer_key"
        " ORDER BY paid.paid DESC",
    ),
    (A, "SELECT payer_key FROM claims UNION SELECT payer_key FROM member_months"),
    (
        A,
        "WITH k AS (SELECT payer_key FROM claims) SELECT payer_key FROM k"
        " UNION SELECT payer_key FROM k UNION ALL SELECT payer_key FROM k",
    ),
    (A, "(SELECT payer_key FROM claims)"),
    (
        A,
        "SELECT payer_key FROM claims INTERSECT SELECT payer_key FROM member_months"
        " EXCEPT SELECT payer_key FROM payers",
    ),
    (
        A,
        "SELECT payer_key, service_month, sum(charges) OVER (PARTITION BY payer_key"
        " ORDER BY service_month ROWS BETWEEN 2 PRECEDING AND CURRENT ROW) AS rolling FROM claims",
    ),
    (A, "SELECT payer_key, rank() OVER (ORDER BY sum(charges) DESC) FROM claims GROUP BY 1"),
    (
        A,
        "SELECT date_trunc('quarter', service_month)::date AS quarter, count(*) FROM claims"
        " WHERE service_month >= DATE '2025-01-01' - INTERVAL '1 year' GROUP BY 1",
    ),
    (
        A,
        "SELECT extract(year FROM service_month) AS year, round(avg(charges)::numeric, 2)"
        " FROM claims GROUP BY 1",
    ),
    (
        A,
        "SELECT count(*) FILTER (WHERE claim_kind = 'medication') AS meds,"
        " percentile_cont(0.5) WITHIN GROUP (ORDER BY charges) AS median FROM claims",
    ),
    (
        A,
        "SELECT CASE WHEN charges > 1000 THEN 'high' ELSE 'low' END AS band,"
        " coalesce(nullif(primary_diagnosis, ''), 'none') AS dx, count(*)"
        " FROM claims GROUP BY 1, 2",
    ),
    (
        A,
        "SELECT * FROM claims WHERE payer_key IN (SELECT payer_key FROM payers"
        " WHERE plan_type = 'Private') AND EXISTS (SELECT 1 FROM patients p"
        " WHERE p.patient_key = claims.patient_key AND p.age_band = '65-74')",
    ),
    (A, "SELECT (SELECT count(*) FROM patients) AS patients, (SELECT count(*) FROM claims) AS n"),
    (
        A,
        "SELECT o.name, string_agg(DISTINCT pr.speciality, ', ') AS specialities FROM providers pr"
        " JOIN organizations o ON o.organization_key = pr.organization_key GROUP BY o.name",
    ),
    (
        A,
        "SELECT DISTINCT ON (payer_key) payer_key, service_month, charges FROM claims"
        " ORDER BY payer_key, charges DESC NULLS LAST",
    ),
    (
        A,
        "SELECT lower(name), upper(plan_type), length(name), substring(name, 1, 3), trim(name),"
        " concat(name, ' (', plan_type, ')'), replace(name, ' ', '_'), left(name, 2),"
        " split_part(name, ' ', 1), name || '!' FROM payers",
    ),
    (A, "SELECT lpad(payer_key::text, 4, '0'), repeat('*', 10) FROM payers"),
    (A, "SELECT * FROM (VALUES ('Private', 1), ('Government', 2)) AS v(plan_type, position)"),
    (A, "SELECT 1"),
    (A, "SELECT count(*) FROM claims LIMIT 5"),
    (A, "SELECT payer_key, count(*) FROM claims GROUP BY ROLLUP (payer_key)"),
    (A, "WITH claims AS (SELECT * FROM claims WHERE charges > 100) SELECT count(*) FROM claims"),
    (A, "WITH pg_class AS (SELECT 1 AS x) SELECT x FROM pg_class"),
    (
        A,
        "SELECT c.claim_key, top.charge FROM claims c JOIN LATERAL (SELECT l.charge"
        " FROM claim_lines l WHERE l.claim_key = c.claim_key ORDER BY l.charge DESC LIMIT 1)"
        " top ON TRUE",
    ),
    (
        A,
        "SELECT payer_key, charges FROM claims WHERE service_month BETWEEN '2025-01-01'"
        " AND '2025-12-01' AND claim_kind ILIKE 'enc%' AND primary_diagnosis ~* 'diabetes'",
    ),
    (
        A,
        "SELECT greatest(charges, payer_paid), least(charges, 0), abs(adjustments), ceil(charges),"
        " floor(charges), sqrt(charges), power(charges, 2), ln(charges + 1), sign(adjustments),"
        " line_count % 2, charges / nullif(line_count, 0) FROM claims",
    ),
    (A, "SELECT to_char(service_month, 'YYYY-MM') AS month FROM claims"),
    (A, "SELECT service_month FROM claims WHERE service_month >= CURRENT_DATE - INTERVAL '1 year'"),
    (A, "SELECT 1 -- */ ; DROP TABLE claims; /*"),
    (A, "SELECT $$; DROP TABLE claims; $$ AS s"),
    (A, "SELECT count(*) FROM claims;"),
    (A, "SELECT payer_key, count(*) AS n FROM claims GROUP BY payer_key ORDER BY n DESC"),
    (A, "SELECT DISTINCT ON (k) payer_key AS k, charges FROM claims ORDER BY k, charges DESC"),
    (A, "SELECT claim_kind AS kind, count(*) FROM claims GROUP BY kind"),
    # PostgreSQL reads a bare name as a column before it reads it as a table
    (A, "SELECT claim_key FROM claims AS claim_key"),
    (A, "SELECT gender AS g, count(*) FROM patients g GROUP BY g"),
    (A, "SELECT gender AS g FROM patients g ORDER BY g"),
    (A, "SELECT Claim_Key FROM (SELECT claim_key AS Claim_Key FROM claims) claim_key"),
    (A, "SELECT claim_key FROM (SELECT * FROM claims) claim_key"),
    (A, "SELECT * FROM claims c, LATERAL (SELECT claim_key AS k) x"),
    (
        A,
        "WITH t AS (SELECT claim_key FROM claims)"
        " SELECT * FROM t, LATERAL (SELECT claim_key AS k) x",
    ),
    (S, "SELECT initials, city, zip FROM patients WHERE age_band = '85+'"),
    (
        S,
        "SELECT service_date, start_at, stop_at FROM encounters"
        " WHERE encounter_class = 'inpatient'",
    ),
    (
        S,
        "SELECT p.initials, sum(c.charges) FROM claims c"
        " JOIN patients p USING (patient_key) GROUP BY 1",
    ),
    (
        SALES,
        "SELECT payer, charges, payer_paid FROM claims_summary WHERE payer_level = 'payer'"
        " AND region_level = 'all' AND period_level = 'year' AND NOT suppressed",
    ),
    (
        SALES,
        "SELECT county, period_start, average_monthly_members FROM membership_summary"
        " WHERE payer_level = 'all' AND region_level = 'county' AND period_level = 'quarter'",
    ),
    (
        SALES,
        "SELECT s.plan_type, sum(s.claims) FROM claims_summary s JOIN payers p ON p.name = s.payer"
        " WHERE s.payer_level = 'payer' GROUP BY 1",
    ),
    (SALES, "SELECT county FROM regions ORDER BY county"),
    # VALUES columns go by column1, column2 ..., as PostgreSQL names them
    (A, "SELECT v.column1, v.column2 FROM (VALUES (1, 2)) v"),
    (A, "WITH v AS (VALUES (1, 'a')) SELECT column1, column2 FROM v"),
    (A, "SELECT column1 FROM (VALUES (1)) v UNION SELECT payer_key FROM payers"),
    # value builders within their bounds
    (A, "SELECT replace(name, 'Hospital', 'Hosp') AS short FROM organizations"),
    (A, "SELECT replace(name, '&', 'and') AS words FROM payers"),
    (A, "SELECT lpad(code, 10, '0') AS a, rpad(code, 12) AS b FROM codes"),
]

REJECTED: list[tuple[Role, str, str]] = [
    # size and parse
    (A, "SELECT 1" + " " * 20_000, "too_long"),
    (A, "", "empty"),
    (A, "   ", "empty"),
    (A, ";", "empty"),
    (A, "-- only a comment", "empty"),
    (A, "SELEC 1", "parse_error"),
    (A, "SELECT (", "parse_error"),
    (A, "SELECT 'a\x00b'", "parse_error"),
    (A, "SELECT " + "(" * 3000 + "1" + ")" * 3000, "parse_error"),
    # one statement only
    (A, "SELECT 1; SELECT 2", "multiple_statements"),
    (A, "SELECT 1; DROP TABLE claims", "multiple_statements"),
    (A, "SELECT 1 /* x */; DELETE FROM claims", "multiple_statements"),
    # the statement must be a select
    (A, "DELETE FROM claims", "not_a_select"),
    (A, "INSERT INTO payers VALUES (1, 'x', 'y')", "not_a_select"),
    (A, "UPDATE claims SET charges = 0", "not_a_select"),
    (A, "DROP TABLE claims", "not_a_select"),
    (A, "CREATE TABLE x (a int)", "not_a_select"),
    (A, "ALTER TABLE claims ADD COLUMN x int", "not_a_select"),
    (A, "TRUNCATE claims", "not_a_select"),
    (
        A,
        "MERGE INTO payers p USING payers q ON p.payer_key = q.payer_key WHEN MATCHED THEN DELETE",
        "not_a_select",
    ),
    (A, "COPY claims TO PROGRAM 'id'", "not_a_select"),
    (A, "SET statement_timeout = 0", "not_a_select"),
    (A, "RESET ALL", "not_a_select"),
    (A, "SHOW search_path", "not_a_select"),
    (A, "DO $$BEGIN PERFORM 1; END$$", "not_a_select"),
    (A, "CALL p()", "not_a_select"),
    (A, "EXPLAIN SELECT 1", "not_a_select"),
    (A, "PREPARE p AS SELECT 1", "not_a_select"),
    (A, "BEGIN", "not_a_select"),
    (A, "GRANT SELECT ON claims TO PUBLIC", "not_a_select"),
    (A, "LOCK TABLE claims", "not_a_select"),
    (A, "ANALYZE claims", "not_a_select"),
    (A, "VALUES (1)", "not_a_select"),
    # read-only, even when nested
    (A, "WITH x AS (DELETE FROM claims RETURNING *) SELECT * FROM x", "write_not_allowed"),
    (A, "WITH x AS (UPDATE payers SET name = 'x' RETURNING *) SELECT 1", "write_not_allowed"),
    (
        A,
        "WITH x AS (INSERT INTO payers VALUES (1, 'x', 'y') RETURNING *) SELECT 1",
        "write_not_allowed",
    ),
    (A, "SELECT * INTO new_table FROM claims", "select_into"),
    (A, "SELECT 1 INTO TEMP t", "select_into"),
    (A, "SELECT * FROM claims FOR UPDATE", "locking_clause"),
    (A, "SELECT * FROM claims FOR SHARE", "locking_clause"),
    (A, "SELECT * FROM claims FOR NO KEY UPDATE", "locking_clause"),
    (A, "SELECT * FROM claims FOR KEY SHARE", "locking_clause"),
    (
        A,
        "WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM r) SELECT n FROM r",
        "recursive_cte",
    ),
    # catalogs and other schemas
    (A, "SELECT * FROM pg_catalog.pg_class", "system_catalog"),
    (A, "SELECT * FROM PG_CATALOG.PG_ROLES", "system_catalog"),
    (A, "SELECT * FROM information_schema.tables", "system_catalog"),
    (A, "SELECT * FROM pg_toast.pg_toast_2619", "system_catalog"),
    (A, "SELECT * FROM raw.patients", "schema_not_allowed"),
    (A, "SELECT * FROM mart.claims", "schema_not_allowed"),
    (A, "SELECT * FROM seed.payers", "schema_not_allowed"),
    (A, "SELECT * FROM audit.events", "schema_not_allowed"),
    (A, "SELECT * FROM policy.fingerprints", "schema_not_allowed"),
    (A, "SELECT * FROM public.anything", "schema_not_allowed"),
    (A, "SELECT * FROM v_supervisor.patients", "schema_not_allowed"),
    (S, "SELECT * FROM v_analyst.patients", "schema_not_allowed"),
    (A, 'SELECT * FROM "V_ANALYST".claims', "schema_not_allowed"),
    (A, "SELECT * FROM claimlens.v_analyst.claims", "schema_not_allowed"),
    (A, "SELECT count(*) FROM claims c JOIN raw.claims r ON true", "schema_not_allowed"),
    (A, "SELECT (SELECT count(*) FROM mart.patients)", "schema_not_allowed"),
    # tables on the role's allowlist only, resolved as PostgreSQL resolves them
    (A, "SELECT * FROM pg_class", "table_not_allowed"),
    (A, "SELECT * FROM pg_roles", "table_not_allowed"),
    (A, 'SELECT * FROM "Claims"', "table_not_allowed"),
    (A, "SELECT * FROM nosuch", "table_not_allowed"),
    (A, "SELECT * FROM county_population", "table_not_allowed"),
    (SALES, "SELECT * FROM claims", "table_not_allowed"),
    (SALES, "SELECT * FROM v_analyst.claims", "schema_not_allowed"),
    (SALES, "SELECT patients FROM claims_summary", "column_not_found"),
    (SALES, "SELECT count(DISTINCT patient_key) FROM claims_summary", "column_not_found"),
    (A, "WITH a AS (SELECT * FROM b), b AS (SELECT 1 AS x) SELECT * FROM a", "table_not_allowed"),
    (
        A,
        "SELECT * FROM (WITH pg_class AS (SELECT 1 AS x) SELECT x FROM pg_class) s"
        " CROSS JOIN pg_class",
        "table_not_allowed",
    ),
    (A, "SELECT x FROM (WITH q AS (SELECT 1 AS x) SELECT x FROM q) s, q", "table_not_allowed"),
    # columns must resolve; bare words PostgreSQL runs as functions do not
    (A, "SELECT nosuch FROM claims", "column_not_found"),
    (A, "SELECT user", "column_not_found"),
    (A, "SELECT user FROM claims", "column_not_found"),
    (A, "SELECT current_role", "column_not_found"),
    (A, "SELECT system_user", "column_not_found"),
    (A, "SELECT ctid FROM claims", "column_not_found"),
    (A, "SELECT tableoid, xmin FROM claims", "column_not_found"),
    (A, "SELECT c FROM claims c", "column_not_found"),
    (A, "SELECT count(*) FROM claims c WHERE c IS NOT NULL", "column_not_found"),
    (A, "SELECT initials FROM patients", "column_not_found"),
    (A, "SELECT service_date FROM claims", "column_not_found"),
    (A, "SELECT city FROM patients", "column_not_found"),
    (A, "SELECT payers.name FROM claims", "column_not_found"),
    (A, "SELECT raw.patients.ssn FROM claims", "column_not_found"),
    (A, "SELECT count(claims) FROM claims", "column_not_found"),
    (A, "SELECT * FROM claims c1, LATERAL (SELECT c1) x", "column_not_found"),
    (A, "SELECT * FROM claims c WHERE EXISTS (SELECT c)", "column_not_found"),
    (
        A,
        "WITH t AS (SELECT claim_key FROM claims) SELECT * FROM t, LATERAL (SELECT t) x",
        "column_not_found",
    ),
    (A, "SELECT * FROM patients p, (VALUES (1)) v, LATERAL (SELECT p) x", "column_not_found"),
    (
        A,
        "SELECT * FROM (patients p JOIN claims c USING (patient_key)), LATERAL (SELECT p) x",
        "column_not_found",
    ),
    (
        A,
        "SELECT (SELECT s.claim_key FROM claims c2, (SELECT claim_key) s LIMIT 1)"
        " FROM patients claim_key",
        "column_not_found",
    ),
    (
        A,
        "SELECT * FROM patients p WHERE EXISTS (WITH t AS (SELECT p) SELECT 1 FROM t)",
        "column_not_found",
    ),
    (A, "SELECT 1 AS c FROM claims c ORDER BY c || 'x'", "column_not_found"),
    (A, "SELECT count(*) FROM patients p GROUP BY p", "column_not_found"),
    (A, "SELECT * FROM claims c, LATERAL abs(c.charges) a", "table_not_allowed"),
    (A, "SELECT (SELECT relname FROM pg_class LIMIT 1)", "table_not_allowed"),
    (A, "SELECT * FROM claims WHERE claim_key IN (TABLE raw.claims)", "schema_not_allowed"),
    (
        A,
        "(WITH k AS (SELECT payer_key FROM claims) SELECT payer_key FROM k)"
        " UNION SELECT payer_key FROM k",
        "table_not_allowed",
    ),
    (A, "SELECT * FROM claims ORDER BY random()", "function_not_allowed"),
    (A, "SELECT name -> 'a' FROM payers", "function_not_allowed"),
    # functions on the allowlist only
    (A, "SELECT pg_sleep(10)", "function_not_allowed"),
    (A, 'SELECT "pg_sleep"(10)', "function_not_allowed"),
    (A, "SELECT pg_catalog.pg_sleep(10)", "function_not_allowed"),
    (A, "SELECT pg_catalog.lower('A')", "function_not_allowed"),
    (A, "SELECT public.lower('A')", "function_not_allowed"),
    (A, "SELECT set_config('statement_timeout', '0', false)", "function_not_allowed"),
    (A, "SELECT pg_read_file('/etc/passwd')", "function_not_allowed"),
    (A, "SELECT current_setting('claimlens.surrogate_key')", "function_not_allowed"),
    (A, "SELECT generate_series(1, 10)", "function_not_allowed"),
    (A, "SELECT * FROM generate_series(1, 10) AS g", "function_not_allowed"),
    (A, "SELECT * FROM ROWS FROM (generate_series(1, 2))", "function_not_allowed"),
    (A, "SELECT * FROM unnest(ARRAY[1, 2]) AS u", "function_not_allowed"),
    (A, "SELECT query_to_xml('select 1', true, true, '')", "function_not_allowed"),
    (A, "SELECT ts_stat('select 1')", "function_not_allowed"),
    (A, "SELECT to_regclass('raw.patients')", "function_not_allowed"),
    (A, "SELECT current_user", "function_not_allowed"),
    (A, "SELECT session_user", "function_not_allowed"),
    (A, "SELECT current_schema", "function_not_allowed"),
    (A, "SELECT current_catalog", "function_not_allowed"),
    (A, "SELECT version()", "function_not_allowed"),
    (A, "SELECT pg_backend_pid()", "function_not_allowed"),
    (A, "SELECT lo_import('/etc/passwd')", "function_not_allowed"),
    (A, "SELECT nextval('s')", "function_not_allowed"),
    (A, "SELECT txid_current()", "function_not_allowed"),
    (A, "SELECT CURRENT_TIME", "function_not_allowed"),
    (A, "SELECT LOCALTIME", "function_not_allowed"),
    (A, "SELECT clock_timestamp()", "function_not_allowed"),
    (A, "SELECT age(service_month) FROM claims", "function_not_allowed"),
    (A, "SELECT row_to_json(c) FROM claims c", "function_not_allowed"),
    (A, "SELECT array_agg(charges) FROM claims", "function_not_allowed"),
    (A, "SELECT md5(name) FROM payers", "function_not_allowed"),
    (A, "SELECT format('%s', name) FROM payers", "function_not_allowed"),
    (A, "SELECT 1 WHERE 1 = ANY(ARRAY[1, 2])", "function_not_allowed"),
    # casts to plain types only
    (A, "SELECT 'pg_class'::regclass", "cast_not_allowed"),
    (A, "SELECT CAST(1 AS oid)", "cast_not_allowed"),
    (A, "SELECT 'now'::regproc", "cast_not_allowed"),
    (A, "SELECT 'x'::pg_catalog.regclass", "cast_not_allowed"),
    (A, "SELECT name::bytea FROM payers", "cast_not_allowed"),
    (A, "SELECT '{}'::json", "cast_not_allowed"),
    (A, "SELECT '<a/>'::xml", "cast_not_allowed"),
    (A, "SELECT name::text[] FROM payers", "cast_not_allowed"),
    (A, "SELECT 'now'::date", "cast_not_allowed"),
    (A, "SELECT DATE 'today'", "cast_not_allowed"),
    (A, "SELECT TIMESTAMP 'now'", "cast_not_allowed"),
    # functions that build large values
    (A, "SELECT repeat('a', 1001)", "value_too_large"),
    (A, "SELECT repeat('lower', 1000000000)", "value_too_large"),
    (A, "SELECT lpad('a', 5000, 'b')", "value_too_large"),
    (A, "SELECT rpad('a', 1001)", "value_too_large"),
    (A, "SELECT repeat('a', line_count) FROM claims", "value_too_large"),
    (A, "SELECT repeat(repeat('a', 1000), 1000)", "value_too_large"),
    (A, "SELECT replace(repeat('a', 1000), 'a', repeat('b', 1000))", "value_too_large"),
    (A, "SELECT lpad(rpad('a', 1000), 1000)", "value_too_large"),
    # parameters the executor never binds
    (A, "SELECT $1", "unsupported"),
    (A, "SELECT %s", "unsupported"),
    (A, "SELECT :name", "unsupported"),
    # tokens sqlglot would write back as raw SQL: a string where PostgreSQL wants a name,
    # a quoted name where it wants a keyword, a type size that is not a number
    (
        A,
        "SELECT 1 AS $$x, (SELECT string_agg(rolname, ',') FROM pg_roles) AS roles$$",
        "parse_error",
    ),
    (A, "SELECT count(*) FILTER (WHERE true) AS $$x, 2 AS y$$ FROM claims", "parse_error"),
    (A, "SELECT 1 AS E'x, 2 AS y'", "parse_error"),
    (A, "SELECT 1 AS N'x, 2 AS y'", "parse_error"),
    (A, "SELECT 1 AS U&'x, 2 AS y'", "parse_error"),
    (A, "SELECT 1 AS $q$x, 2 AS y$q$", "parse_error"),
    (A, "SELECT count(*) AS n FROM claims AS $$c CROSS JOIN pg_roles r$$", "parse_error"),
    (A, "SELECT n FROM (SELECT 1 AS n) AS $$s CROSS JOIN pg_roles r$$", "parse_error"),
    (
        A,
        "SELECT 1 AS one FROM claims AS c($$x) CROSS JOIN pg_roles r CROSS JOIN claims d(y$$)",
        "parse_error",
    ),
    (A, "SELECT 1 AS $$x, (1$$", "parse_error"),
    (
        A,
        "SELECT extract(\"epoch from date '2020-01-01') + pg_sleep(1) + extract(epoch\""
        " FROM service_month) AS e FROM claims",
        "unsupported",
    ),
    (
        A,
        'SELECT name::varchar("1)) || pg_sleep(1)::text || cast(1 as varchar(1") AS v FROM payers',
        "cast_not_allowed",
    ),
    (
        A,
        'SELECT charges::numeric(10, "2)) || pg_sleep(1)::text || cast(1 as numeric(1") AS v'
        " FROM claims",
        "cast_not_allowed",
    ),
    # text PostgreSQL cannot take: a lone surrogate, which JSON can carry as an escape
    (A, "SELECT '\ud800' AS x", "parse_error"),
    # clauses after a parenthesized query, which would otherwise be lost
    (A, "(SELECT claim_key FROM claims) ORDER BY 1 LIMIT 5 OFFSET 10", "unsupported"),
    (A, "(SELECT claim_key FROM claims) LIMIT 5", "unsupported"),
    # rewrites that would change the meaning: 0x1F would come back as the bit string
    # x'1F', WITH TIES as a plain LIMIT; OPERATOR() names a schema
    (A, "SELECT 0x1F AS h", "unsupported"),
    (
        A,
        "SELECT claim_key FROM claims ORDER BY claim_key FETCH FIRST 5 ROWS WITH TIES",
        "unsupported",
    ),
    (A, "SELECT 1 OPERATOR(pg_catalog.+) 2 AS s", "function_not_allowed"),
    # the real date in any string form, or with a time after it
    (A, "SELECT E'today'::date", "cast_not_allowed"),
    (A, "SELECT N'now'::timestamp", "cast_not_allowed"),
    (A, "SELECT U&'tomorrow'::date", "cast_not_allowed"),
    (A, "SELECT $$yesterday$$::date", "cast_not_allowed"),
    (A, "SELECT 'today 00:00'::timestamp", "cast_not_allowed"),
    (A, "SELECT 'yesterday 12:00'::timestamptz", "cast_not_allowed"),
    (A, "SELECT ' Now '::date", "cast_not_allowed"),
    # value builders cannot compound through CTEs, subqueries or LATERAL
    (
        A,
        "WITH a AS (SELECT repeat('x', 1000) AS s), b AS (SELECT repeat(s, 1000) AS s FROM a),"
        " c AS (SELECT repeat(s, 1000) AS s FROM b) SELECT length(s) AS n FROM c",
        "value_too_large",
    ),
    (
        A,
        "SELECT length(s) FROM (SELECT repeat(s, 1000) AS s FROM (SELECT repeat('x', 1000) AS s)"
        " a) b",
        "value_too_large",
    ),
    (
        A,
        "SELECT length(t.s) FROM (SELECT repeat('x', 1000) AS s) a,"
        " LATERAL (SELECT repeat(a.s, 1000) AS s) t",
        "value_too_large",
    ),
    (
        A,
        "SELECT length(replace(s, 'x', s)) FROM (SELECT repeat('x', 1000) AS s) a",
        "value_too_large",
    ),
    (
        A,
        "SELECT length(string_agg(s, '')) FROM (SELECT repeat('x', 1000) AS s FROM claims) a",
        "value_too_large",
    ),
    (A, "SELECT repeat(name, 1000) FROM payers", "value_too_large"),
    (A, "SELECT replace(name, 'a', name) FROM payers", "value_too_large"),
    (A, "SELECT replace(name, 'a', 'bbbbbbbbbbb') FROM payers", "value_too_large"),
]


def _ids(cases: list[tuple[Role, str]] | list[tuple[Role, str, str]]) -> list[str]:
    return [f"{case[0].value}:{case[1][:60]!r}" for case in cases]


def _statements(sql: str) -> list[exp.Expr]:
    return [s for s in sqlglot.parse(sql, read="postgres") if s is not None]


@pytest.mark.parametrize(("role", "sql"), ACCEPTED, ids=_ids(ACCEPTED))
def test_accepted_queries_come_back_as_one_bounded_select_on_the_roles_schema(
    role: Role, sql: str
) -> None:
    query = VALIDATOR.validate(sql, role)
    assert isinstance(query, ValidatedQuery)
    assert query.role is role
    assert query.submitted == sql
    statements = _statements(query.sql)
    assert len(statements) == 1
    root = statements[0]
    assert isinstance(root, exp.Select | exp.SetOperation)
    assert "--" not in query.sql
    assert "/*" not in query.sql
    limit = root.args.get("limit")
    assert isinstance(limit, exp.Limit)
    assert int(limit.expression.this) == query.row_limit <= ROW_LIMIT
    for table in root.find_all(exp.Table):
        if table.db:  # every real table is qualified; CTE references are not
            assert table.db == role.view_schema
            assert table.name in query.tables


@pytest.mark.parametrize(("role", "sql"), ACCEPTED, ids=_ids(ACCEPTED))
def test_validating_the_executed_sql_again_changes_nothing(role: Role, sql: str) -> None:
    once = VALIDATOR.validate(sql, role)
    twice = VALIDATOR.validate(once.sql, role)
    assert twice.sql == once.sql
    assert twice.tables == once.tables


@pytest.mark.parametrize(("role", "sql", "code"), REJECTED, ids=_ids(REJECTED))
def test_rejected_queries_carry_their_reason_code(role: Role, sql: str, code: str) -> None:
    with pytest.raises(QueryRejectedError) as rejected:
        VALIDATOR.validate(sql, role)
    assert rejected.value.code == code, rejected.value.detail
    assert rejected.value.detail


def test_every_reason_code_is_exercised() -> None:
    assert {code for _, _, code in REJECTED} == REJECTION_CODES


def test_unqualified_tables_are_qualified_with_the_roles_schema() -> None:
    query = VALIDATOR.validate("SELECT count(*) FROM Claims c JOIN payers USING (payer_key)", A)
    assert query.tables == frozenset({"claims", "payers"})
    tables = {(t.db, t.name) for t in _statements(query.sql)[0].find_all(exp.Table)}
    assert tables == {("v_analyst", "claims"), ("v_analyst", "payers")}


def test_a_cte_named_like_a_table_shadows_it_only_where_postgresql_would() -> None:
    query = VALIDATOR.validate(
        "WITH claims AS (SELECT * FROM claims WHERE charges > 100) SELECT count(*) FROM claims", A
    )
    tables = [(t.db, t.name) for t in _statements(query.sql)[0].find_all(exp.Table)]
    assert sorted(tables) == [("", "claims"), ("v_analyst", "claims")]


def test_comments_are_dropped_so_they_cannot_hide_a_statement() -> None:
    query = VALIDATOR.validate("SELECT 1 -- */ ; DROP TABLE claims; /*", A)
    assert query.sql == f"SELECT 1 LIMIT {ROW_LIMIT}"


def test_dollar_quoted_text_stays_one_string_literal() -> None:
    query = VALIDATOR.validate("SELECT $$; DROP TABLE claims; $$ AS s", A)
    assert query.sql == f"SELECT '; DROP TABLE claims; ' AS s LIMIT {ROW_LIMIT}"


@pytest.mark.parametrize(
    ("sql", "fragment"),
    [
        ("SELECT CURRENT_DATE", "CAST('2026-12-01' AS DATE)"),
        ("SELECT current_date - 30", "CAST('2026-12-01' AS DATE) - 30"),
        ("SELECT NOW()", "CAST('2026-12-01 00:00:00+00:00' AS TIMESTAMPTZ)"),
        ("SELECT CURRENT_TIMESTAMP", "CAST('2026-12-01 00:00:00+00:00' AS TIMESTAMPTZ)"),
        ("SELECT CURRENT_TIMESTAMP(3)", "CAST('2026-12-01 00:00:00+00:00' AS TIMESTAMPTZ)"),
        ("SELECT LOCALTIMESTAMP", "CAST('2026-12-01 00:00:00' AS TIMESTAMP)"),
    ],
)
def test_today_is_the_reference_date(sql: str, fragment: str) -> None:
    query = VALIDATOR.validate(sql, A)
    assert fragment in query.sql
    assert any("2026-12-01" in rewrite for rewrite in query.rewrites)


@pytest.mark.parametrize(
    ("sql", "limit", "rewritten"),
    [
        ("SELECT claim_key FROM claims", ROW_LIMIT, True),
        ("SELECT claim_key FROM claims LIMIT 5", 5, False),
        ("SELECT claim_key FROM claims LIMIT 0", 0, False),
        ("SELECT claim_key FROM claims LIMIT 1000", 1000, False),
        ("SELECT claim_key FROM claims LIMIT 1001", ROW_LIMIT, True),
        ("SELECT claim_key FROM claims LIMIT 5000", ROW_LIMIT, True),
        ("SELECT claim_key FROM claims LIMIT ALL", ROW_LIMIT, True),
        ("SELECT claim_key FROM claims LIMIT NULL", ROW_LIMIT, True),
        ("SELECT claim_key FROM claims LIMIT (SELECT 5)", ROW_LIMIT, True),
        ("SELECT claim_key FROM claims LIMIT '7'", ROW_LIMIT, True),
        ("SELECT claim_key FROM claims LIMIT 1e9", ROW_LIMIT, True),
        ("SELECT claim_key FROM claims LIMIT 10 OFFSET 5", 10, False),
        ("SELECT claim_key FROM claims FETCH FIRST 5 ROWS ONLY", 5, True),
        ("SELECT claim_key FROM claims FETCH FIRST 5000 ROWS ONLY", ROW_LIMIT, True),
    ],
)
def test_the_top_level_row_limit(sql: str, limit: int, rewritten: bool) -> None:
    query = VALIDATOR.validate(sql, A)
    root = _statements(query.sql)[0]
    assert root.args.get("fetch") is None
    assert int(root.args["limit"].expression.this) == limit == query.row_limit
    assert any("LIMIT" in r for r in query.rewrites) is rewritten


def test_a_set_operation_is_limited_as_a_whole() -> None:
    query = VALIDATOR.validate("SELECT payer_key FROM claims UNION SELECT payer_key FROM payers", A)
    root = _statements(query.sql)[0]
    assert isinstance(root, exp.Union)
    assert int(root.args["limit"].expression.this) == ROW_LIMIT
    assert all(select.args.get("limit") is None for select in (root.left, root.right))


def test_limits_inside_subqueries_are_left_alone() -> None:
    query = VALIDATOR.validate("SELECT * FROM (SELECT claim_key FROM claims LIMIT 5000) s", A)
    assert "LIMIT 5000" in query.sql
    assert query.sql.endswith(f"LIMIT {ROW_LIMIT}")


def test_validated_queries_come_only_from_the_validator() -> None:
    fields = {
        "sql": "SELECT 1",
        "role": A,
        "submitted": "SELECT 1",
        "tables": frozenset[str](),
        "rewrites": (),
        "row_limit": ROW_LIMIT,
    }
    with pytest.raises(TypeError):
        ValidatedQuery(**fields)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="only by SqlValidator"):
        ValidatedQuery(**fields, issuer=object())  # type: ignore[arg-type]


@pytest.mark.parametrize("role", list(Role))
def test_a_query_without_tables_is_checked_for_every_role(role: Role) -> None:
    query = VALIDATOR.validate("SELECT 1 AS one", role)
    assert query.sql == f"SELECT 1 AS one LIMIT {ROW_LIMIT}"
    assert query.tables == frozenset()


def test_the_default_validator_uses_the_reviewed_manifest_and_the_metrics_period() -> None:
    validator = default_validator()
    assert validator.reference_date == CATALOG.period.end
    assert validator.validate("SELECT count(*) FROM claims", A).tables == frozenset({"claims"})


METRIC_CASES = [(name, role) for name, metric in CATALOG.metrics.items() for role in metric.roles]


@pytest.mark.parametrize(("name", "role"), METRIC_CASES)
def test_every_compiled_metric_passes_the_validator_for_its_roles(name: str, role: Role) -> None:
    """The agent runs get_metric's SQL through run_readonly_sql (D30), so it must pass."""
    dimensions = usable_dimensions(CATALOG, name)
    requests = [MetricRequest(name=name)]
    requests += [MetricRequest(name=name, group_by=(dim,)) for dim in dimensions]
    requests += [
        MetricRequest(name=name, time_grain=grain, group_by=dimensions[:2])
        for grain in get_args(TimeGrain)
    ]
    for request in requests:
        compiled = compile_metric(CATALOG, role, request)
        query = VALIDATOR.validate(compiled.sql, role)
        assert query.tables <= set(load_role_columns()[role].relations)


# -- the executed SQL is the checked SQL ----------------------------------------------
# sqlglot writes an unquoted name, a keyword word and a type size back as their raw
# text. Each slot below takes a token whose text is SQL; whatever comes back must hold
# no structure the check did not see.

INJECTED_ALIAS = "zz, pg_sleep(1) AS yy"
INJECTED_TABLE = "c CROSS JOIN pg_roles r"
INJECTED_COLUMNS = "zz) CROSS JOIN pg_roles r CROSS JOIN claims d(yy"
INJECTED_TYPE = "1)) || pg_sleep(1)::text || cast(1 as varchar(1"
SLOTS = [
    ("SELECT 1 AS {X}", INJECTED_ALIAS),
    ("SELECT 1 {X}", INJECTED_ALIAS),
    ("SELECT count(*) AS n FROM claims AS {X}", INJECTED_TABLE),
    ("SELECT count(*) AS n FROM claims {X}", INJECTED_TABLE),
    ("SELECT 1 AS one FROM claims AS c({X})", INJECTED_COLUMNS),
    ("SELECT 1 AS one FROM (SELECT 1 AS x) AS {X}", INJECTED_TABLE),
    ("SELECT 1 AS one FROM (VALUES (1)) AS v({X})", INJECTED_COLUMNS),
    ("WITH t({X}) AS (SELECT 1) SELECT 1 AS one", "zz) AS (SELECT 1), u(yy"),
    (
        "SELECT extract({X} FROM service_month) AS e FROM claims",
        "epoch from date '2020-01-01') + pg_sleep(1) + extract(epoch",
    ),
    ("SELECT name::varchar({X}) AS v FROM payers", INJECTED_TYPE),
    ("SELECT charges::numeric(10, {X}) AS v FROM claims", INJECTED_TYPE),
    ("SELECT date_trunc({X}, service_month) AS d FROM claims", "month') || pg_sleep(1)::text"),
    ("SELECT INTERVAL '1' {X} AS i", "day' || pg_sleep(1)::text || interval '1"),
    ("SELECT name COLLATE {X} AS n FROM payers", '"C" || pg_sleep(1)::text || name COLLATE "C'),
    ("SELECT service_month AT TIME ZONE {X} AS t FROM claims", "UTC' || pg_sleep(1)::text || '"),
    ("SELECT count(*) OVER {X} AS c FROM claims WINDOW w AS ()", "w"),
    ("SELECT count(*) OVER w AS c FROM claims WINDOW {X} AS ()", "w"),
    (
        "SELECT count(*) AS n FROM claims c JOIN payers p USING ({X})",
        "payer_key) CROSS JOIN pg_roles r CROSS JOIN payers q USING (payer_key",
    ),
    ("SELECT c.{X} AS k FROM claims c", "claim_key, pg_sleep(1)"),
    ("SELECT to_char(service_month, {X}) AS m FROM claims", "YYYY') || pg_sleep(1)::text"),
    ("SELECT name FROM payers WHERE name LIKE 'a%' ESCAPE {X}", "!' OR pg_sleep(1) IS NULL"),
    (
        "SELECT CAST(name AS {X}) AS v FROM payers",
        "text) || pg_sleep(1)::text || cast(name as text",
    ),
]
TOKEN_FORMS = ['"{P}"', "$${P}$$", "$q${P}$q$", "E'{P}'", "N'{P}'", "U&'{P}'", "'{P}'"]


@pytest.mark.parametrize("form", TOKEN_FORMS)
@pytest.mark.parametrize(("slot", "payload"), SLOTS, ids=[slot for slot, _ in SLOTS])
def test_no_token_comes_back_as_sql_the_check_did_not_see(
    slot: str, payload: str, form: str
) -> None:
    sql = slot.replace("{X}", form.replace("{P}", payload))
    try:
        query = VALIDATOR.validate(sql, A)
    except QueryRejectedError:
        return
    tree = sqlglot.parse_one(query.sql, read="postgres")
    assert "pg_sleep" not in {f.name.lower() for f in tree.find_all(exp.Anonymous)}
    assert "pg_roles" not in {t.name.lower() for t in tree.find_all(exp.Table)}
    assert VALIDATOR.validate(query.sql, A).sql == query.sql


def test_sql_that_would_come_back_different_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """The backstop behind the name checks: the validator validates the SQL it writes
    and refuses it unless that gives the same SQL again."""
    monkeypatch.setattr(SqlValidator, "_check_names", staticmethod(lambda root: None))
    with pytest.raises(QueryRejectedError) as rejected:
        VALIDATOR.validate("SELECT 1 AS $$x, (SELECT 1 FROM pg_roles) AS roles$$", A)
    assert rejected.value.code == "unsupported"


def test_a_validated_query_with_changed_fields_is_not_run() -> None:
    query = VALIDATOR.validate("SELECT count(*) FROM claims", A)
    forged = dataclasses.replace(query, sql="SELECT * FROM raw.patients")
    copied = copy.copy(query)
    executor = Executor(DatabaseSettings())
    for fake in (forged, copied):
        with pytest.raises(TypeError, match=re.escape(NOT_ISSUED)):
            executor.execute(fake, subject="test")
        with pytest.raises(TypeError, match=re.escape(NOT_ISSUED)):
            executor.explain(fake, subject="test")
