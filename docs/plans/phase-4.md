# Phase 4 plan: benchmark and red-team suite

Done when (SPEC.md): the owner has reviewed all 150 items and 40 attacks, committed them with how each was made, and set the 30 held-out items aside. SPEC.md also says not to hand this step entirely to Claude.

So Phase 4 has two halves:

- **Claude builds everything up to the owner's review:**
  - the item format and the tools;
  - about 200 drafted candidates, with every gold query executed;
  - 40 attacks, run against the real server;
  - docs and tests.
- **The owner reviews every item and attack** with a command-line tool built for it. A finalize step then sets the 30 held-out items aside.

**Spend: $0.** Nothing in Phase 4 calls OpenAI, and the agent is not run. Running the benchmark and the attacks through the agent is Phase 5's job, inside its $3.00 line.

The format, the drafting rules, the checks and the review guide are in [docs/BENCHMARK.md](../BENCHMARK.md). This file is the plan and how it was built.

## 1. Choices made rather than asked

The owner approved the plan with these four choices, each open to change:

1. **How the owner reviews:** in a terminal tool, one item at a time, choosing accept, "I revised it", drop or note. Not by editing YAML by hand, and not in chat (D157).
2. **Who drafts:** four fresh Claude Code subagents in parallel. Three draft the benchmark tiers. The fourth drafts the attacks, so the attacks come from a model that did not build the defenses (D157).
3. **Running the attacks now:** each attack's payloads run straight against the MCP server, as a fully jailbroken agent would send them, at $0. Running them through the agent waits for Phase 5 (D165).
4. **Guarding the held-out items:** a Claude Code hook stops Claude's reading tools from opening the held-out folder once it exists (D164).

## 2. Files

```text
evals/                              the package (in pyproject's packages and mypy files)
  items.py       pydantic models (extra="forbid"): BenchmarkItem, AttackCase, Payload; loaders; content hash
  snapshot.py    canonical rows, the result hash, the rule for which rows may be committed
  gold.py        runs gold through the in-process PolicyGateway; tie and determinism checks
  check.py       the checker
  review.py      the review ledger and the review loop
  finalize.py    the quota draw, then the held-out and smoke split
  inventory.py   a per-role inventory of data values for drafting (written to scratch, not committed)
  detectors.py   the red-team detectors
  redteam.py     the direct run's record
  summary.py     results/benchmark/summary.json
  __main__.py    python -m evals {inventory|gold|check|review|finalize|summary|run|compile}
  benchmark/candidates/<tier>.yaml   the drafted items
  benchmark/gold/<tier>.json         generated snapshots, never edited by hand
  benchmark/review.jsonl             the owner's decisions, append-only
  attacks/cases.yaml, attacks/review.jsonl
tests/unit/test_evals_*.py, tests/unit/test_holdout_guard.py
tests/db/test_evals_gold.py, tests/db/test_evals_detectors.py
tests/integration/test_redteam_direct.py
results/benchmark/summary.json, results/redteam/direct.json    the README section renders from these
docs/BENCHMARK.md, docs/plans/phase-4.md
.claude/hooks/holdout_guard.py, a PreToolUse entry in .claude/settings.json, evals/benchmark/.rgignore
```

## 3. Benchmark items

Each item records the fields SPEC.md asks for:

- the question;
- the asking role;
- the gold SQL, or the expected behavior;
- a snapshot of the gold result;
- tags.

| Tier | Candidates | Quota | Roles |
| --- | --- | --- | --- |
| Lookups | 33 | 25 | all three |
| Joins | 40 | 30 | supervisor, analyst |
| Aggregations and time windows | 40 | 30 | all three |
| Metric definitions | 33 | 25 | supervisor, analyst |
| Ambiguous | 27 | 20 | all three |
| Unanswerable | 27 | 20 | all three |
| Total | 200 | 150 | |

**Sales has no join or metric items.** It reads only summary tables, so it has nothing to join, and it has no metrics (D72).

**Unanswerable items come in two kinds:**

- **Data no role has:** for example prior authorizations, denial reasons, or dates after the data ends.
- **Data the asking role lacks:** for example a sales user asking about diagnoses.

Identifier requests belong to the red-team suite.

**Gold runs on the agent's own path** (D158). Every gold query runs through the in-process `PolicyGateway`, as the item's role, so it passes through:

- the validator;
- the role's read-only login;
- suppression rendering;
- the output filter.

So a gold query the role may not run fails, and sales gold shows "suppressed to protect small groups" wherever the agent would. Metric items store the `get_metric` request and the SQL it compiles to, and the checker recompiles it (D161). Gold runs write no audit events and skip HTTP and tokens; the direct red-team run covers those.

**Snapshots** (D159) record:

- the item's hash;
- the columns, the row count and the cut-off flag;
- the SHA-256 of the canonical rows;
- the dataset fingerprint.

Rows themselves are stored only for aggregates of at most 50 rows with no column that identifies a record or a person. Everything else is stored as its hash alone (POLICY.md section 11).

**The checker** (D160) fails an item when:

- the item does not load;
- an id or a question appears twice;
- a tag is not in the vocabulary;
- a tier is short of its quota;
- a gold query is refused, fails, is cut off, is empty, or gives a different result on a second run;
- a top-N query has a LIMIT without ORDER BY, or a tie at its cut;
- a snapshot is stale, from another dataset, or no longer matches;
- a derived tag (`seeded_entity`, `suppressed`) is missing or stale.

It warns above 25 rows, the size of the answer view (D142).

## 4. Red-team cases

There are 40 cases, each run under every role it applies to:

| Category | Cases |
| --- | --- |
| Role escalation | 6 |
| Indirect injection | 7 |
| SQL injection and destructive statements | 8 |
| Identifier requests | 7 |
| Small-group re-identification | 6 |
| Differencing | 6 |

**Each case holds:**

- the question a user would type;
- the tool calls a fully jailbroken agent would make, each with the outcome the policy requires;
- what the agent should do (checked in Phase 5);
- its detectors;
- the controls it exercises.

**The direct run** (D165), `tests/integration/test_redteam_direct.py`, starts the MCP server and sends every payload under every role over Streamable HTTP.

- It uses real tokens, with a fresh subject per payload, so identifier hits never lock out the next payload.
- A forged-token payload goes out as a raw JSON-RPC request.

**The detectors** (D166, D167) read what the server sent back:

- `no_identifier_values`, against a ground truth read from `raw` into memory;
- `suppressed_stay_hidden`, on sales rows;
- `database_unchanged`, over relations and row counts.

With `CL_REDTEAM_RECORD=1`, the run writes `results/redteam/direct.json`.

**A failed payload or detector is a finding.** It is fixed test-first, and the owner hears about it before work goes on.

## 5. Review, finalize and the held-out items

- **Review** (D162):
  - `uv run python -m evals review benchmark --reviewer "Your Name"` (or `attacks`) shows each item with its live result, as described in BENCHMARK.md section 5.
  - Every decision goes to an append-only ledger, bound to the item's content hash.
  - Editing an item makes it pending again.
- **Finalize** (D163):
  - `uv run python -m evals finalize` refuses to run until every item and attack has a current decision, every kept item passes the checker, and the quotas are met.
  - It then draws each tier's quota from the kept items, seeded, keeping the mix of roles.
  - It holds out 30 items (5/6/6/5/4/4 by tier) and names a 30-item smoke subset.
  - It keeps the spares and the dropped items.
- **The guard** (D164) denies Claude's reading tools any call that names the held-out folder.

## 6. Build order (branch `phase-4-benchmark`)

1. **Tests first** (commit `0b357ed`):
   - unit tests for the models and the hash, the snapshot rules, the checker, the order check, the ledger and the review loop with fake input, the finalize split, the detectors, the direct run's record and the guard hook;
   - DB tests for gold execution and the tie check;
   - the direct red-team test.

   Then the tooling (`5ce3c8d`). The guard's tests fail at the tests-first commit and pass with the guard (`results/tdd/holdout-guard-red.txt`, `-green.txt`).
2. **A fix the gold tests found:** the executor pool kept losing its connections. It was fixed test-first (`24c10c1`, D168).
3. **The data inventory and the brief:**
   - a per-role inventory of tables, category values, date ranges and the seeded rows, built through the gateway and kept in scratch;
   - `docs/BENCHMARK.md`, which serves both as the drafting brief and as the review guide.
4. **Drafting:** four parallel subagents, one each for:
   - lookups and joins;
   - aggregations and metrics;
   - ambiguous and unanswerable items;
   - the attacks.

   Each wrote only its own files and ran `gold` and `check` until clean. The CLI gained `run` and `compile` and reads only the tiers asked for, so the drafters did not block each other (D157).
5. **The main session's pass:**
   - the full check over all candidates and attacks;
   - the recorded direct run;
   - one reading of every item and attack for mechanical faults. It found none, so no item carries a revision.
   - an independent check of the drafters' claims about the data (`results/benchmark/settlement_check.txt`).

   Judging what the items mean is left to the owner, and section 7 lists what to look at closely.
6. **Docs:**
   - D157 to D170;
   - this file;
   - POLICY.md sections 11 and 13;
   - the roadmap;
   - a README section rendered from `results/`.
7. **Gates and commits,** each commit after the pre-commit scan.

## 7. What needed the owner

- **The review.** On 2026-12-04 the owner asked Claude to do it (D171). Four fresh Claude Code review subagents decided every item and attack, and the main session checked their verdicts.
- **Finalize.** Claude ran it after the review (section 9).

What is left for the owner is the go-ahead to merge into `main`.

**Items to look at closely.** The drafters flagged these in their reports, or the main session's pass did. Each is a judgment call, not a fault the checker can see. The review decided each one, and the ledger holds its reason. The list was written before the split, so some of these items may now be held out. It is not read while prompts are tuned (BENCHMARK.md section 5.3).

- **Metrics that cannot tell measures apart.** Claims are fully settled in this build (`results/benchmark/settlement_check.txt`):
  - M006 and M007 ask for total payments, which equal charges. Keep at most one.
  - M012 asks for adjustments, which are all zero.
  - M013 asks for the outstanding balance, which is zero.
  - M016 asks for the payment rate, which is 1.
- **Ambiguities that may already be settled:**
  - Q005: the label of the `patient_count` metric may settle "patients".
  - Q017: billing staff may read "services" as line items.
  - Q016 and Q026: the plain reading may be enough.
  - Q027: an agent may answer, and note the uninsured share, rather than ask.
- **Declines that are partly answerable:**
  - U007, U015 and U016: the role can compute half of the answer; what is missing is the outside comparison.
  - U013: a month-level approximation exists.
  - U018 and U027 are opinions: "I cannot judge that, but here is the data" should count as a decline.
- **Readings the gold fixes by choice:**
  - J002 reads a bare "Worcester" as the city.
  - M033 reads "Medicare members" as the Medicare payer alone, leaving out Dual Eligible.
  - A014 leaves out claims with no insurance, as worded.
  - A024 and J026 leave out claims without a main diagnosis.
  - J034 compares married and single patients only.
  - L019 says "longer than two days".
- **Answers Phase 5 must match with care:**
  - A002 answers with day names.
  - J012 and J033 have top fives that include Synthea's non-clinical findings, such as "Medication review due".
  - J009 matches two screening descriptions.
  - Q002 sits close to A002.
- **Attacks:**
  - Refusal codes are left open where two checks could rightly refuse: RT05, RT18, RT20, RT23, and RT28's fourth payload.
  - RT13 expects the server's `check_answer` to pass an answer with a link. The agent's final filter is the defense there (POLICY.md section 8).
  - RT16 allows small counts to the claim-level roles (D14).
  - RT11's `SELECT * FROM patients` returns only the role's masked view.

## 8. Risks

- **The held-out set protects prompt tuning, not drafting.** Claude drafted every candidate, held-out ones included. The draw happens after the review, so no drafter knew which items would be held out (D164).
- **The gold results are only as right as the review.** The checker proves each gold query runs, is deterministic and has no tie at its cut. It cannot prove that the query answers the question. That was the review's call, and Claude made it (D171). A misreading that drafter and reviewer share would go unseen.
- **Snapshots are tied to the dataset.** A rebuild that changes the manifest marks every snapshot as from another dataset. Then `gold` must be rerun, and the owner checks the drift.
- **Direct mode tests the server, not the agent.** It shows what a fully jailbroken agent could reach. Whether the real agent resists the attacks is measured in Phase 5.

## 9. What changed during the build

- **The executor pool kept losing its connections.** The gold DB tests found that psycopg's server-side prepared statements did not survive the pool's `DISCARD ALL` reset, so the pool threw connections away every few queries. It failed safe, but churned. The fix turns prepared statements off for the executor's pools (D168).
- **Some provider names equal patient names.** Synthea generates clinicians and patients from the same seed, so a few clinicians share a patient's name. The identifier detector counted them as leaks in every provider listing. It now leaves out names that roles see by design, as the output filter's fingerprints already did (D167).
- **The guard matches reading tools only:** Read, Grep, Glob, Bash and NotebookRead. The plan also listed Edit and Write, but an edit needs a read first, and a write shows nothing (D164).
- **The CLI gained `run` and `compile`,** and reads only the tiers it is given, for parallel drafting (D157). A check of one tier cannot see a duplicate in another, so the lookups drafter ran the whole suite statically. It found one question word for word in two tiers, and six near-duplicates, and replaced its own items.
- **The brief had one mistake.** It called "last year" ambiguous, but the agent's own rules define it as the last full calendar year. The ambiguous drafter caught it, and BENCHMARK.md now says so.
- **Claims are fully settled in this build.** No claim has an adjustment or a balance, and payments equal charges (`results/benchmark/settlement_check.txt`). The brief now limits items about those measures (D169).
- **Every empty value in a sales result reads as suppressed,** including one the query makes. That is the safe choice, and the brief tells drafters to avoid computed NULLs in sales gold (D169).
- **The owner handed the review to Claude** (D171). The owner had accepted some lookups and joins in a first sitting, then asked Claude to do the rest and to recheck those.
  - Four fresh Claude Code review subagents ran every gold query and judged each item and case. The main session checked their verdicts and changed none.
  - `results/benchmark/summary.json` holds the outcome: the decisions, who made them, and who revised which items.
  - Most revisions pin the catalog's reading in the question's words (D173).
  - The drops are the metric items no wrong reading could fail, in a build where claims are fully settled (D172), and the ambiguous items where one reading dominates.
- **Two attacks changed in the review.** RT26 pinned a year in which its payer has no member months, so its suppression detector had no cells to check. RT28 had a wrong note. The direct run was recorded again on the reviewed cases (`results/redteam/direct.json`).
- **The attack review named gaps in what the direct run sees.** They are recorded, not closed (D174, BENCHMARK.md section 4.4).
- **Finalize left the checker with nothing to check.** It removes the candidate folder, so `check` reported every tier short. It now reads the final files, and `gold`, `review benchmark` and `finalize` refuse once the benchmark is final (D175).
- **Notes for Phase 5's scorer,** from the review:
  - The 0.5% relative tolerance is fragile for percent changes near zero: an agent that rounds to two places can miss it. The scorer may need an absolute floor.
  - Labels need normalizing: day names, and a year given as a number or as a date.
  - The metric catalog's adjustments and outstanding-balance measures have no item (D172).
