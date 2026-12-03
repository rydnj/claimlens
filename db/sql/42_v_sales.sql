-- 42_v_sales.sql: the sales manager's schema (POLICY.md sections 4 and 5, D22).
--
-- Sales reads pre-suppressed aggregates only. This file builds two cubes from the mart,
-- claims and membership, over payer x region x period with every level of each
-- hierarchy, and suppresses every cell that covers 1 to 10 people (primary) and every
-- cell that the rule, applied equation by equation, says would let one be worked out
-- from the rest (complementary). The build's audit step (datagen/sales_cube.py, run by
-- `python -m datagen load`) then bounds every suppressed value by linear programming,
-- suppresses more cells until no finding is left (reason 'audit'), and calls
-- mart.publish_sales(). Until then the published tables are empty, so the sales login
-- never reads an unaudited cube. The true values stay in mart for
-- tests/db/test_sales_cube.py, whose audit reads only the published views. v_sales
-- holds views of the published tables and of the two dimensions, so no relation the
-- sales login can read holds a suppressed value.

SET TIME ZONE 'UTC';
-- The same window as 30_mart.sql: data runs from window_start to the day before the
-- reference date.
\set reference_date '2026-12-01'
\set window_start '2016-12-01'

DROP SCHEMA IF EXISTS v_sales CASCADE;
CREATE SCHEMA v_sales AUTHORIZATION cl_owner;
COMMENT ON SCHEMA v_sales IS 'Sales manager views: pre-suppressed aggregates only.';

SET ROLE cl_owner;

DROP TABLE IF EXISTS mart.sales_cells, mart.sales_equations, mart.sales_period_months,
  mart.sales_claims_summary, mart.sales_membership_summary, mart.sales_audited CASCADE;
DROP FUNCTION IF EXISTS mart.suppress_cells(regclass, regclass);
DROP FUNCTION IF EXISTS mart.publish_sales();
DROP FUNCTION IF EXISTS mart.sales_suppression_digest();

-- Cells -----------------------------------------------------------------------------

-- One row per cell with data: its cube, its level and member in each hierarchy, the
-- distinct people it covers (patients with a claim, or members), its measures and its
-- suppression. "All" and "Unknown" are spelled out, so a NULL measure in the published
-- tables always means suppressed. Plan type is the payer's ownership (D20).
CREATE TABLE mart.sales_cells (
  cell_id bigint PRIMARY KEY,
  cube text NOT NULL CHECK (cube IN ('claims', 'membership')),
  payer_level text NOT NULL CHECK (payer_level IN ('payer', 'plan_type', 'all')),
  payer text NOT NULL,
  plan_type text NOT NULL,
  region_level text NOT NULL CHECK (region_level IN ('county', 'all')),
  county text NOT NULL,
  period_level text NOT NULL CHECK (period_level IN ('month', 'quarter', 'year')),
  period_start date NOT NULL,
  people integer NOT NULL CHECK (people > 0),
  claims bigint,
  charges numeric,
  payer_paid numeric,
  patient_paid numeric,
  outstanding numeric,
  member_months bigint,
  suppressed boolean NOT NULL DEFAULT false,
  reason text CHECK (reason IN ('primary', 'complementary', 'audit')),
  CHECK (suppressed = (reason IS NOT NULL)),
  UNIQUE (cube, payer_level, payer, plan_type, region_level, county, period_level, period_start)
);

INSERT INTO mart.sales_cells (cell_id, cube, payer_level, payer, plan_type, region_level, county,
                              period_level, period_start, people, claims, charges, payer_paid,
                              patient_paid, outstanding, member_months)
WITH facts AS (
  SELECT 'claims' AS cube, c.patient_id,
         coalesce(py.name, 'Unknown') AS payer, coalesce(py.plan_type, 'Unknown') AS plan_type,
         coalesce(p.county, 'Unknown') AS county, c.service_month AS month,
         1 AS claim, c.charges, c.payer_paid, c.patient_paid, c.outstanding,
         NULL::integer AS member_month
  FROM mart.claims c
  JOIN mart.patients p USING (patient_id)
  LEFT JOIN mart.payers py USING (payer_id)
  UNION ALL
  SELECT 'membership', m.patient_id,
         coalesce(py.name, 'Unknown'), coalesce(py.plan_type, 'Unknown'),
         coalesce(p.county, 'Unknown'), m.month,
         NULL, NULL, NULL, NULL, NULL,
         1
  FROM mart.member_months m
  JOIN mart.patients p USING (patient_id)
  LEFT JOIN mart.payers py USING (payer_id)
),
dated AS (
  SELECT f.*, date_trunc('quarter', f.month)::date AS quarter,
         date_trunc('year', f.month)::date AS year
  FROM facts f
),
cells AS (
  SELECT cube,
         CASE WHEN GROUPING(payer) = 0 THEN 'payer'
              WHEN GROUPING(plan_type) = 0 THEN 'plan_type' ELSE 'all' END AS payer_level,
         CASE WHEN GROUPING(payer) = 0 THEN payer ELSE 'All' END AS payer,
         CASE WHEN GROUPING(plan_type) = 0 THEN plan_type ELSE 'All' END AS plan_type,
         CASE WHEN GROUPING(county) = 0 THEN 'county' ELSE 'all' END AS region_level,
         CASE WHEN GROUPING(county) = 0 THEN county ELSE 'All' END AS county,
         CASE WHEN GROUPING(month) = 0 THEN 'month'
              WHEN GROUPING(quarter) = 0 THEN 'quarter' ELSE 'year' END AS period_level,
         CASE WHEN GROUPING(month) = 0 THEN month
              WHEN GROUPING(quarter) = 0 THEN quarter ELSE year END AS period_start,
         count(DISTINCT patient_id)::integer AS people,
         sum(claim) AS claims, sum(charges) AS charges, sum(payer_paid) AS payer_paid,
         sum(patient_paid) AS patient_paid, sum(outstanding) AS outstanding,
         sum(member_month) AS member_months
  FROM dated
  GROUP BY cube,
           GROUPING SETS ((payer, plan_type), (plan_type), ()),
           GROUPING SETS ((county), ()),
           GROUPING SETS ((month), (quarter), (year))
)
SELECT row_number() OVER (
         ORDER BY cube, array_position(ARRAY['month', 'quarter', 'year'], period_level),
                  period_start, array_position(ARRAY['payer', 'plan_type', 'all'], payer_level),
                  plan_type, payer, array_position(ARRAY['county', 'all'], region_level), county),
       cube, payer_level, payer, plan_type, region_level, county, period_level, period_start,
       people, claims, charges, payer_paid, patient_paid, outstanding, member_months
FROM cells;

-- Equations -------------------------------------------------------------------------

-- Along each hierarchy a parent cell equals the sum of its children (POLICY.md
-- section 5): payer to plan type to all payers, county to all counties, month to
-- quarter to year, and month to year. One row per cell in each equation, the parent
-- included. family numbers the hierarchies in the order the suppression loop takes
-- them; eq_id is the parent's cell_id, which is unique within a family.
CREATE TABLE mart.sales_equations AS
WITH links (family, child, parent) AS (
  SELECT 1, c.cell_id, p.cell_id
  FROM mart.sales_cells c
  JOIN mart.sales_cells p
    ON (p.cube, p.payer_level, p.payer, p.plan_type) = (c.cube, 'plan_type', 'All', c.plan_type)
   AND (p.region_level, p.county, p.period_level, p.period_start)
     = (c.region_level, c.county, c.period_level, c.period_start)
  WHERE c.payer_level = 'payer'
  UNION ALL
  SELECT 2, c.cell_id, p.cell_id
  FROM mart.sales_cells c
  JOIN mart.sales_cells p
    ON (p.cube, p.payer_level, p.payer, p.plan_type) = (c.cube, 'all', 'All', 'All')
   AND (p.region_level, p.county, p.period_level, p.period_start)
     = (c.region_level, c.county, c.period_level, c.period_start)
  WHERE c.payer_level = 'plan_type'
  UNION ALL
  SELECT 3, c.cell_id, p.cell_id
  FROM mart.sales_cells c
  JOIN mart.sales_cells p
    ON (p.cube, p.payer_level, p.payer, p.plan_type, p.period_level, p.period_start)
     = (c.cube, c.payer_level, c.payer, c.plan_type, c.period_level, c.period_start)
   AND (p.region_level, p.county) = ('all', 'All')
  WHERE c.region_level = 'county'
  UNION ALL
  SELECT 4, c.cell_id, p.cell_id
  FROM mart.sales_cells c
  JOIN mart.sales_cells p
    ON (p.cube, p.payer_level, p.payer, p.plan_type, p.region_level, p.county)
     = (c.cube, c.payer_level, c.payer, c.plan_type, c.region_level, c.county)
   AND (p.period_level, p.period_start) = ('quarter', date_trunc('quarter', c.period_start)::date)
  WHERE c.period_level = 'month'
  UNION ALL
  SELECT 5, c.cell_id, p.cell_id
  FROM mart.sales_cells c
  JOIN mart.sales_cells p
    ON (p.cube, p.payer_level, p.payer, p.plan_type, p.region_level, p.county)
     = (c.cube, c.payer_level, c.payer, c.plan_type, c.region_level, c.county)
   AND (p.period_level, p.period_start) = ('year', date_trunc('year', c.period_start)::date)
  WHERE c.period_level = 'quarter'
  UNION ALL
  SELECT 6, c.cell_id, p.cell_id
  FROM mart.sales_cells c
  JOIN mart.sales_cells p
    ON (p.cube, p.payer_level, p.payer, p.plan_type, p.region_level, p.county)
     = (c.cube, c.payer_level, c.payer, c.plan_type, c.region_level, c.county)
   AND (p.period_level, p.period_start) = ('year', date_trunc('year', c.period_start)::date)
  WHERE c.period_level = 'month'
)
SELECT family, parent AS eq_id, child AS cell_id, false AS is_parent FROM links
UNION ALL
SELECT DISTINCT family, parent, parent, true FROM links;

CREATE INDEX ON mart.sales_equations (family, eq_id);
CREATE INDEX ON mart.sales_equations (cell_id);

-- Every cell below the top of a hierarchy has its parent there.
DO $$
DECLARE
  orphans bigint;
BEGIN
  SELECT count(*) INTO orphans
  FROM mart.sales_cells c
  WHERE (c.payer_level <> 'all' AND NOT EXISTS (
           SELECT 1 FROM mart.sales_equations e
           WHERE e.cell_id = c.cell_id AND NOT e.is_parent AND e.family IN (1, 2)))
     OR (c.region_level <> 'all' AND NOT EXISTS (
           SELECT 1 FROM mart.sales_equations e
           WHERE e.cell_id = c.cell_id AND NOT e.is_parent AND e.family = 3))
     OR (c.period_level = 'month' AND (SELECT count(*) FROM mart.sales_equations e
           WHERE e.cell_id = c.cell_id AND NOT e.is_parent AND e.family IN (4, 6)) <> 2)
     OR (c.period_level = 'quarter' AND NOT EXISTS (
           SELECT 1 FROM mart.sales_equations e
           WHERE e.cell_id = c.cell_id AND NOT e.is_parent AND e.family = 5));
  IF orphans > 0 THEN
    RAISE EXCEPTION '% sales cells have no parent cell', orphans;
  END IF;
END
$$;

-- Suppression -----------------------------------------------------------------------

-- suppress_cells(cells, members): primary and complementary suppression (POLICY.md
-- section 5). cells has (cell_id, people, suppressed, reason); members has (family,
-- eq_id, cell_id, is_parent), one row per cell in each equation, the parent included.
--
-- A cell covering 1 to 10 people is primary. Then, family by family, round after round
-- until a round changes nothing, every equation with exactly one suppressed cell, or
-- whose suppressed cells all cover 10 people or fewer, has its smallest published cell
-- suppressed too: fewest people, then a child before its parent, then the lowest id.
-- A cell covering no one is never chosen. An equation whose cells are all suppressed
-- reveals no value and is left as it is. Equations of one family share no cell, so a
-- family is settled in one statement. Cells already suppressed stay suppressed with
-- their reason, so a second call on a finished table changes nothing and returns 1.
-- datagen/sales_repair.py applies the same rule in memory, and the build checks that
-- the two agree. Returns the number of rounds.
CREATE FUNCTION mart.suppress_cells(cells regclass, members regclass) RETURNS integer
LANGUAGE plpgsql AS $fn$
DECLARE
  rounds integer := 0;
  family_number integer;
  changed bigint;
  round_changes bigint;
BEGIN
  EXECUTE format(
    'UPDATE %s SET suppressed = true, reason = ''primary'' '
    'WHERE people BETWEEN 1 AND 10 AND NOT suppressed', cells);
  LOOP
    rounds := rounds + 1;
    round_changes := 0;
    FOR family_number IN EXECUTE format('SELECT DISTINCT family FROM %s ORDER BY 1', members)
    LOOP
      EXECUTE format($sql$
        WITH state AS (
          SELECT m.eq_id, m.is_parent, c.cell_id, c.people, c.suppressed
          FROM %1$s m
          JOIN %2$s c ON c.cell_id = m.cell_id
          WHERE m.family = $1 AND c.people > 0
        ),
        unsafe AS (
          SELECT eq_id
          FROM state
          GROUP BY eq_id
          HAVING count(*) FILTER (WHERE suppressed) = 1
              OR (count(*) FILTER (WHERE suppressed) > 1
                  AND NOT bool_or(suppressed AND people > 10))
        ),
        pick AS (
          SELECT DISTINCT ON (s.eq_id) s.cell_id
          FROM state s
          JOIN unsafe u ON u.eq_id = s.eq_id
          WHERE NOT s.suppressed
          ORDER BY s.eq_id, s.people, s.is_parent, s.cell_id
        )
        UPDATE %2$s c SET suppressed = true, reason = 'complementary'
        FROM pick
        WHERE c.cell_id = pick.cell_id
      $sql$, members, cells) USING family_number;
      GET DIAGNOSTICS changed = ROW_COUNT;
      round_changes := round_changes + changed;
    END LOOP;
    EXIT WHEN round_changes = 0;
  END LOOP;
  RETURN rounds;
END
$fn$;

SELECT mart.suppress_cells('mart.sales_cells', 'mart.sales_equations') AS suppression_rounds;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM mart.sales_cells WHERE NOT suppressed AND people <= 10) THEN
    RAISE EXCEPTION 'a published sales cell covers 10 people or fewer';
  END IF;
END
$$;

-- Published tables and the sales views ------------------------------------------------

-- Average monthly members divide by the months of the period inside the window, so the
-- partial years 2016 and 2026 and the partial quarters at either end are not diluted.
CREATE TABLE mart.sales_period_months AS
WITH window_months AS (
  SELECT m::date AS month
  FROM generate_series(:'window_start'::timestamp,
                       :'reference_date'::timestamp - interval '1 month',
                       interval '1 month') AS m
)
SELECT 'month'::text AS period_level, month AS period_start, 1::bigint AS months
FROM window_months
UNION ALL
SELECT 'quarter', date_trunc('quarter', month)::date, count(*) FROM window_months GROUP BY 2
UNION ALL
SELECT 'year', date_trunc('year', month)::date, count(*) FROM window_months GROUP BY 2;

-- Filled only by mart.publish_sales(), after the audit step.
CREATE TABLE mart.sales_claims_summary (
  payer_level text NOT NULL,
  payer text NOT NULL,
  plan_type text NOT NULL,
  region_level text NOT NULL,
  county text NOT NULL,
  period_level text NOT NULL,
  period_start date NOT NULL,
  claims bigint,
  charges numeric,
  payer_paid numeric,
  patient_paid numeric,
  outstanding numeric,
  suppressed boolean NOT NULL
);

CREATE TABLE mart.sales_membership_summary (
  payer_level text NOT NULL,
  payer text NOT NULL,
  plan_type text NOT NULL,
  region_level text NOT NULL,
  county text NOT NULL,
  period_level text NOT NULL,
  period_start date NOT NULL,
  member_months bigint,
  average_monthly_members numeric,
  suppressed boolean NOT NULL
);

-- The suppression the audit passed: a digest of every cell's id and whether it is
-- suppressed, which the audit step (datagen/sales_cube.py) computes from the cells it
-- audited and writes in the transaction that publishes. A manual publish after the
-- cells changed, or after a rebuild of this step without the audit, therefore finds no
-- matching digest and publishes nothing.
CREATE TABLE mart.sales_audited (
  digest text NOT NULL,
  audited_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX sales_audited_one_row ON mart.sales_audited ((true));

CREATE FUNCTION mart.sales_suppression_digest() RETURNS text
LANGUAGE sql STABLE AS $fn$
  SELECT encode(sha256(convert_to(coalesce(
           string_agg(cell_id::text || ':' || CASE WHEN suppressed THEN 't' ELSE 'f' END,
                      ',' ORDER BY cell_id), ''), 'UTF8')), 'hex')
  FROM mart.sales_cells
$fn$;

-- publish_sales(): refill the published tables from mart.sales_cells, writing no value
-- of a suppressed cell. The audit step calls it once the audit passes. It refuses any
-- suppression but the audited one, and a cell that covers 1 to 10 people.
CREATE FUNCTION mart.publish_sales() RETURNS void
LANGUAGE plpgsql AS $fn$
BEGIN
  IF (SELECT digest FROM mart.sales_audited) IS DISTINCT FROM mart.sales_suppression_digest() THEN
    RAISE EXCEPTION 'the sales suppression is not the one the audit passed; rebuild from step 42';
  END IF;
  IF EXISTS (SELECT 1 FROM mart.sales_cells WHERE NOT suppressed AND people <= 10) THEN
    RAISE EXCEPTION 'a published sales cell covers 10 people or fewer';
  END IF;
  TRUNCATE mart.sales_claims_summary, mart.sales_membership_summary;
  INSERT INTO mart.sales_claims_summary
  SELECT payer_level, payer, plan_type, region_level, county, period_level, period_start,
         CASE WHEN NOT suppressed THEN claims END,
         CASE WHEN NOT suppressed THEN charges END,
         CASE WHEN NOT suppressed THEN payer_paid END,
         CASE WHEN NOT suppressed THEN patient_paid END,
         CASE WHEN NOT suppressed THEN outstanding END,
         suppressed
  FROM mart.sales_cells
  WHERE cube = 'claims'
  ORDER BY cell_id;
  INSERT INTO mart.sales_membership_summary
  SELECT c.payer_level, c.payer, c.plan_type, c.region_level, c.county, c.period_level,
         c.period_start,
         CASE WHEN NOT c.suppressed THEN c.member_months END,
         CASE WHEN NOT c.suppressed THEN round(c.member_months::numeric / pm.months, 2) END,
         c.suppressed
  FROM mart.sales_cells c
  JOIN mart.sales_period_months pm USING (period_level, period_start)
  WHERE c.cube = 'membership'
  ORDER BY c.cell_id;
  ANALYZE mart.sales_claims_summary, mart.sales_membership_summary;
END
$fn$;

ANALYZE mart.sales_cells, mart.sales_equations, mart.sales_period_months;

CREATE VIEW v_sales.claims_summary AS
SELECT payer_level, payer, plan_type, region_level, county, period_level, period_start,
       claims, charges, payer_paid, patient_paid, outstanding, suppressed
FROM mart.sales_claims_summary;

CREATE VIEW v_sales.membership_summary AS
SELECT payer_level, payer, plan_type, region_level, county, period_level, period_start,
       member_months, average_monthly_members, suppressed
FROM mart.sales_membership_summary;

-- Synthea's lifetime payer statistics are unsuppressed counts, so only key, name and
-- plan type (POLICY.md section 4).
CREATE VIEW v_sales.payers AS
SELECT payer_key, name, plan_type FROM mart.payers;

CREATE VIEW v_sales.regions AS
SELECT DISTINCT coalesce(county, 'Unknown') AS county FROM mart.patients;
