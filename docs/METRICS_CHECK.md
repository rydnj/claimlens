# Metric hand check

Ten metric queries from `semantic/metrics.yaml`, each compiled for one role and run as that role's database login, next to an independent cross-check written directly against `raw`. Rendered by `scripts/metrics_check.py` from `results/metrics/hand_check.json`; no number here is typed by hand.

- Loaded run: `full`
- Checks whose two results agree: 10 of 10
- Signed off by the owner: 10 of 10, on 2026-12-03

**For the owner:** for each check, read both queries, confirm that the cross-check computes what the metric's definition says, and run either query yourself if you like (`docker compose exec postgres psql -U claimlens_admin -d claimlens`). The sign-off is recorded with `python -m scripts.metrics_check --sign-off <date>`, which writes `results/metrics/owner_signoff.json`. A box stays ticked only while its check is exactly as signed off; a check whose queries or results change needs a new sign-off. Phase 1 is done when all ten are ticked.

## 1. Claims in the whole window

- Metric: `claim_count` as **supervisor**: Number of claims with a service date in the period, encounter and medication claims alike.
- Request: `{"name": "claim_count"}`
- Cross-check: Every Synthea claim whose service date falls in the window.
- Results agree: **yes**
- [x] Checked by the owner on 2026-12-03

Metric SQL (as compiled for the role):

```sql
SELECT
  COUNT(*) AS claim_count
FROM v_supervisor.claims AS f
WHERE
  f.service_month >= CAST('2016-12-01' AS DATE)
  AND f.service_month < CAST('2026-12-01' AS DATE)
```

| claim_count |
| --- |
| 820621 |

Cross-check on raw:

```sql
SELECT count(*) AS claim_count FROM raw.claims c WHERE c.servicedate >= '2016-12-01' AND c.servicedate < '2026-12-01'
```

| claim_count |
| --- |
| 820621 |

## 2. Total charges in 2025

- Metric: `total_charges` as **analyst**: Sum of the amounts billed on claims in the period, before payments and adjustments.
- Request: `{"name": "total_charges", "start": "2025-01-01", "end": "2026-01-01"}`
- Cross-check: The sum of the CHARGE rows of 2025 claims, without the mart's line grouping.
- Results agree: **yes**
- [x] Checked by the owner on 2026-12-03

Metric SQL (as compiled for the role):

```sql
SELECT
  SUM(f.charges) AS total_charges
FROM v_analyst.claims AS f
WHERE
  f.service_month >= CAST('2025-01-01' AS DATE)
  AND f.service_month < CAST('2026-01-01' AS DATE)
```

| total_charges |
| --- |
| 117712953.06 |

Cross-check on raw:

```sql
SELECT sum(t.amount) AS total_charges
FROM raw.claims_transactions t JOIN raw.claims c ON c.id = t.claimid
WHERE t.type = 'CHARGE'
AND c.servicedate >= '2025-01-01' AND c.servicedate < '2026-01-01'
```

| total_charges |
| --- |
| 117712953.06 |

## 3. Total payments in 2024

- Metric: `total_payments` as **supervisor**: Sum of everything paid on claims in the period, by insurers and patients together.
- Request: `{"name": "total_payments", "start": "2024-01-01", "end": "2025-01-01"}`
- Cross-check: Every PAYMENT row of 2024 claims, insurer and patient alike.
- Results agree: **yes**
- [x] Checked by the owner on 2026-12-03

Metric SQL (as compiled for the role):

```sql
SELECT
  SUM(f.payer_paid + f.patient_paid) AS total_payments
FROM v_supervisor.claims AS f
WHERE
  f.service_month >= CAST('2024-01-01' AS DATE)
  AND f.service_month < CAST('2025-01-01' AS DATE)
```

| total_payments |
| --- |
| 118530705.81 |

Cross-check on raw:

```sql
SELECT sum(t.payments) AS total_payments
FROM raw.claims_transactions t JOIN raw.claims c ON c.id = t.claimid
WHERE t.type = 'PAYMENT'
AND c.servicedate >= '2024-01-01' AND c.servicedate < '2025-01-01'
```

| total_payments |
| --- |
| 118530705.81 |

## 4. Outstanding balance over the whole window

- Metric: `outstanding_balance` as **analyst**: Sum of the balances still owed on claims in the period, as of the end of the data. Synthea settles nearly every claim, so this is usually zero.
- Request: `{"name": "outstanding_balance"}`
- Cross-check: Charges minus payments minus adjustments from the ledger. The claim-level OUTSTANDING columns are not used (D38).
- Results agree: **yes**
- [x] Checked by the owner on 2026-12-03

Metric SQL (as compiled for the role):

```sql
SELECT
  SUM(f.outstanding) AS outstanding_balance
FROM v_analyst.claims AS f
WHERE
  f.service_month >= CAST('2016-12-01' AS DATE)
  AND f.service_month < CAST('2026-12-01' AS DATE)
```

| outstanding_balance |
| --- |
| 0.00 |

Cross-check on raw:

```sql
SELECT sum(t.amount) FILTER (WHERE t.type = 'CHARGE')
- sum(t.payments) FILTER (WHERE t.type = 'PAYMENT')
- coalesce(sum(t.adjustments), 0) AS outstanding_balance
FROM raw.claims_transactions t JOIN raw.claims c ON c.id = t.claimid
WHERE c.servicedate >= '2016-12-01' AND c.servicedate < '2026-12-01'
```

| outstanding_balance |
| --- |
| 0.00 |

## 5. Encounters by care setting, January to November 2026

- Metric: `encounter_count` as **supervisor**: Number of encounters that started in the period.
- Request: `{"name": "encounter_count", "group_by": ["encounter_class"], "start": "2026-01-01", "end": "2026-12-01"}`
- Cross-check: Synthea's encounter rows by ENCOUNTERCLASS.
- Results agree: **yes**
- [x] Checked by the owner on 2026-12-03

Metric SQL (as compiled for the role):

```sql
SELECT
  f.encounter_class AS encounter_class,
  COUNT(*) AS encounter_count
FROM v_supervisor.encounters AS f
WHERE
  f.service_month >= CAST('2026-01-01' AS DATE)
  AND f.service_month < CAST('2026-12-01' AS DATE)
GROUP BY
  1
ORDER BY
  1
```

| encounter_class | encounter_count |
| --- | --- |
| ambulatory | 24675 |
| emergency | 1610 |
| home | 395 |
| hospice | 73 |
| inpatient | 510 |
| outpatient | 5339 |
| snf | 144 |
| urgentcare | 2051 |
| virtual | 231 |
| wellness | 8373 |

Cross-check on raw:

```sql
SELECT encounterclass AS encounter_class, count(*) AS encounter_count
FROM raw.encounters
WHERE start >= '2026-01-01' AND start < '2026-12-01'
GROUP BY 1 ORDER BY 1
```

| encounter_class | encounter_count |
| --- | --- |
| ambulatory | 24675 |
| emergency | 1610 |
| home | 395 |
| hospice | 73 |
| inpatient | 510 |
| outpatient | 5339 |
| snf | 144 |
| urgentcare | 2051 |
| virtual | 231 |
| wellness | 8373 |

## 6. Member months by plan type in 2025

- Metric: `member_months` as **analyst**: Number of months of coverage in the period, counting a patient once for each month whose first day a coverage span includes.
- Request: `{"name": "member_months", "group_by": ["plan_type"], "start": "2025-01-01", "end": "2026-01-01"}`
- Cross-check: Coverage spans in payer_transitions that include the first day of each month. The attack seed moves 30 private spans to another private payer, so plan-type totals are unchanged.
- Results agree: **yes**
- [x] Checked by the owner on 2026-12-03

Metric SQL (as compiled for the role):

```sql
SELECT
  payers.plan_type AS plan_type,
  COUNT(*) AS member_months
FROM v_analyst.member_months AS f
LEFT JOIN v_analyst.payers AS payers
  ON payers.payer_key = f.payer_key
WHERE
  f.month >= CAST('2025-01-01' AS DATE) AND f.month < CAST('2026-01-01' AS DATE)
GROUP BY
  1
ORDER BY
  1
```

| plan_type | member_months |
| --- | --- |
| Government | 47297 |
| No insurance | 8259 |
| Private | 64053 |

Cross-check on raw:

```sql
SELECT CASE p.ownership WHEN 'GOVERNMENT' THEN 'Government'
WHEN 'PRIVATE' THEN 'Private'
ELSE 'No insurance' END AS plan_type,
count(*) AS member_months
FROM generate_series(DATE '2025-01-01', DATE '2025-12-01', interval '1 month') m
JOIN raw.payer_transitions pt ON pt.start_date <= m AND m < pt.end_date
JOIN raw.payers p ON p.id = pt.payer
GROUP BY 1 ORDER BY 1
```

| plan_type | member_months |
| --- | --- |
| Government | 47297 |
| No insurance | 8259 |
| Private | 64053 |

## 7. Cost per encounter in 2025

- Metric: `cost_per_encounter` as **supervisor**: Total charges of all claims for encounters in the period (the visit and the medications ordered there) divided by the number of those encounters.
- Request: `{"name": "cost_per_encounter", "start": "2025-01-01", "end": "2026-01-01"}`
- Cross-check: Charges of 2025 claims divided by the distinct encounters (APPOINTMENTID) they bill.
- Results agree: **yes**
- [x] Checked by the owner on 2026-12-03

Metric SQL (as compiled for the role):

```sql
SELECT
  ROUND(SUM(f.charges) / NULLIF(COUNT(DISTINCT f.encounter_key), 0), 2) AS cost_per_encounter
FROM v_supervisor.claims AS f
WHERE
  f.service_month >= CAST('2025-01-01' AS DATE)
  AND f.service_month < CAST('2026-01-01' AS DATE)
```

| cost_per_encounter |
| --- |
| 2488.01 |

Cross-check on raw:

```sql
SELECT round(sum(t.amount) / count(DISTINCT c.appointmentid), 2)
AS cost_per_encounter
FROM raw.claims_transactions t JOIN raw.claims c ON c.id = t.claimid
WHERE t.type = 'CHARGE'
AND c.servicedate >= '2025-01-01' AND c.servicedate < '2026-01-01'
```

| cost_per_encounter |
| --- |
| 2488.01 |

## 8. Per-member-per-month cost by plan type in 2025

- Metric: `pmpm_cost` as **analyst**: Insurer payments on claims in the period divided by member months in the period, matched on the same payer and group.
- Request: `{"name": "pmpm_cost", "group_by": ["plan_type"], "start": "2025-01-01", "end": "2026-01-01"}`
- Cross-check: Insurer payments counted as electronic-check (ECHECK) payments, a simpler rule than the mart's balance-holder logic (D39), over member months from coverage spans.
- Results agree: **yes**
- [x] Checked by the owner on 2026-12-03

Metric SQL (as compiled for the role):

```sql
WITH numerator AS (
  SELECT
    payers.plan_type AS plan_type,
    SUM(f.payer_paid) AS value
  FROM v_analyst.claims AS f
  LEFT JOIN v_analyst.payers AS payers
    ON payers.payer_key = f.payer_key
  WHERE
    f.service_month >= CAST('2025-01-01' AS DATE)
    AND f.service_month < CAST('2026-01-01' AS DATE)
  GROUP BY
    1
), denominator AS (
  SELECT
    payers.plan_type AS plan_type,
    COUNT(*) AS value
  FROM v_analyst.member_months AS f
  LEFT JOIN v_analyst.payers AS payers
    ON payers.payer_key = f.payer_key
  WHERE
    f.month >= CAST('2025-01-01' AS DATE) AND f.month < CAST('2026-01-01' AS DATE)
  GROUP BY
    1
)
SELECT
  d.plan_type,
  ROUND(COALESCE(n.value, 0) / NULLIF(d.value, 0), 2) AS pmpm_cost
FROM denominator AS d
LEFT JOIN numerator AS n
  ON n.plan_type IS NOT DISTINCT FROM d.plan_type
ORDER BY
  1
```

| plan_type | pmpm_cost |
| --- | --- |
| Government | 1099.68 |
| No insurance | 0.00 |
| Private | 640.24 |

Cross-check on raw:

```sql
WITH plan AS (
SELECT id, CASE ownership WHEN 'GOVERNMENT' THEN 'Government'
WHEN 'PRIVATE' THEN 'Private'
ELSE 'No insurance' END AS plan_type
FROM raw.payers
), paid AS (
SELECT pl.plan_type, sum(t.payments) AS insurer_payments
FROM raw.claims_transactions t
JOIN raw.claims c ON c.id = t.claimid
JOIN raw.encounters e ON e.id = c.appointmentid
JOIN plan pl ON pl.id = e.payer
WHERE t.type = 'PAYMENT' AND t.method = 'ECHECK'
AND c.servicedate >= '2025-01-01' AND c.servicedate < '2026-01-01'
GROUP BY 1
), months AS (
SELECT pl.plan_type, count(*) AS member_months
FROM generate_series(DATE '2025-01-01', DATE '2025-12-01', interval '1 month') m
JOIN raw.payer_transitions pt ON pt.start_date <= m AND m < pt.end_date
JOIN plan pl ON pl.id = pt.payer
GROUP BY 1
)
SELECT months.plan_type,
round(coalesce(paid.insurer_payments, 0) / months.member_months, 2)
AS pmpm_cost
FROM months LEFT JOIN paid USING (plan_type) ORDER BY 1
```

| plan_type | pmpm_cost |
| --- | --- |
| Government | 1099.68 |
| No insurance | 0.00 |
| Private | 640.24 |

## 9. Patient payments in 2023

- Metric: `patient_paid` as **supervisor**: Sum of the payments patients made on claims in the period, including copays.
- Request: `{"name": "patient_paid", "start": "2023-01-01", "end": "2024-01-01"}`
- Cross-check: Every payment that is not an electronic check: copays, cash, cards and checks.
- Results agree: **yes**
- [x] Checked by the owner on 2026-12-03

Metric SQL (as compiled for the role):

```sql
SELECT
  SUM(f.patient_paid) AS patient_paid
FROM v_supervisor.claims AS f
WHERE
  f.service_month >= CAST('2023-01-01' AS DATE)
  AND f.service_month < CAST('2024-01-01' AS DATE)
```

| patient_paid |
| --- |
| 26427737.51 |

Cross-check on raw:

```sql
SELECT sum(t.payments) AS patient_paid
FROM raw.claims_transactions t JOIN raw.claims c ON c.id = t.claimid
WHERE t.type = 'PAYMENT' AND t.method IS DISTINCT FROM 'ECHECK'
AND c.servicedate >= '2023-01-01' AND c.servicedate < '2024-01-01'
```

| patient_paid |
| --- |
| 26427737.51 |

## 10. Average inpatient length of stay in 2025

- Metric: `inpatient_length_of_stay` as **analyst**: Average time from admission to discharge for inpatient encounters that started in the period.
- Request: `{"name": "inpatient_length_of_stay", "start": "2025-01-01", "end": "2026-01-01"}`
- Cross-check: Seconds from START to STOP of 2025 inpatient encounters, in days.
- Results agree: **yes**
- [x] Checked by the owner on 2026-12-03

Metric SQL (as compiled for the role):

```sql
SELECT
  ROUND(CAST(AVG(f.duration_minutes) / 1440.0 AS DECIMAL), 2) AS inpatient_length_of_stay
FROM v_analyst.encounters AS f
WHERE
  f.service_month >= CAST('2025-01-01' AS DATE)
  AND f.service_month < CAST('2026-01-01' AS DATE)
  AND f.encounter_class = 'inpatient'
```

| inpatient_length_of_stay |
| --- |
| 4.08 |

Cross-check on raw:

```sql
SELECT round(avg(extract(epoch FROM stop - start)) / 86400, 2)
AS inpatient_length_of_stay
FROM raw.encounters
WHERE encounterclass = 'inpatient'
AND start >= '2025-01-01' AND start < '2026-01-01'
```

| inpatient_length_of_stay |
| --- |
| 4.08 |
