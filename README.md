# ClaimLens

A governed AI analyst for insurance claims data. Non-technical users ask questions in plain English, an agent answers through an MCP server of read-only SQL tools, and patient data is masked by role inside the database. Synthetic data only, generated with [Synthea](https://github.com/synthetichealth/synthea).

> **Status:** Phases 1 to 6 are built and on `main`: the data and metrics layer, the MCP server and policy layer, the agent and its API, the benchmark and red-team suite, the evaluation, and observability and cost. Phase 7 is on the `phase-7` branch: the web app, CI and the Terraform stack for AWS are built and CI is green, while the deploy, demo and destroy are left. Phase 8, the write-up, comes last. See [docs/SPEC.md](docs/SPEC.md) for the build spec, [docs/POLICY.md](docs/POLICY.md) for the access policy, [docs/DECISIONS.md](docs/DECISIONS.md) for design decisions and [docs/ROADMAP.md](docs/ROADMAP.md) for what comes next.

## At a glance

The model writes the SQL, but it is never trusted with the data: a policy server checks every query, and the database itself masks what each role can see. The web app's public **How it's built** page (`/how-its-built`) explains the design: the architecture, a question's path, the defense in depth, how accuracy was measured, the key decisions with their alternatives, how it was built, and why each part of the stack was chosen. Run the stack as [Running locally](#running-locally) says and open it, or read its source in [web/app/how-its-built/](web/app/how-its-built/).

<table>
  <tr>
    <td width="50%"><img src="docs/images/overview.png" alt="The overview: what ClaimLens is, its headline figures, and the same question asked as each role"></td>
    <td width="50%"><img src="docs/images/answer.png" alt="An answer as the supervisor role: a chart, the table, what the policy checked, the SQL, and a timeline from the trace"></td>
  </tr>
  <tr>
    <td><b>The overview.</b> Every figure is read from <code>results/</code>.</td>
    <td><b>An answer</b>, from the mock agent the browser tests use, so its rows are made up. The real stack's answers per role are recorded in <code>results/web/e2e_roles.json</code>.</td>
  </tr>
  <tr>
    <td><img src="docs/images/evaluation.png" alt="The evaluation: accuracy against cost for every setup, with intervals, and what the benchmark asks"></td>
    <td><img src="docs/images/how-its-built.png" alt="How it's built: the architecture, with the policy server and the database in the enforced zone"></td>
  </tr>
  <tr>
    <td><b>The evaluation.</b> Every setup, with its interval.</td>
    <td><b>How it's built.</b> The enforced zone holds even if the model is jailbroken.</td>
  </tr>
</table>

```mermaid
flowchart LR
  you(["You, in a browser"]) -->|HTTPS| web["Web app<br/>Next.js"]
  login["Login<br/>Cognito or a local issuer"] -->|"role as a group"| web
  web -->|"your token"| agent["Agent<br/>FastAPI and LangGraph"]
  agent <-->|"classify, plan, answer"| models["OpenAI models"]
  agent -->|spans| traces["Traces<br/>Langfuse, local only"]
  agent -->|"MCP, as you"| policy
  subgraph enforced ["Enforced, even if the model is jailbroken"]
    policy["Policy server<br/>MCP and sqlglot"] -->|"SQL, as the role's login"| db[("PostgreSQL<br/>a login and masked views per role")]
  end
```

The screenshots come from the mock, which spends nothing: `npm run build`, then `npm run shots`, in `web/`.

## Dataset

Every number in this section is rendered from `results/dataset/manifest.json` by `scripts/render_readme.py`; none is typed by hand.

<!-- BEGIN GENERATED: dataset -->
Generated with Synthea v4.0.0 (jar SHA-256 `ed43c20ad40b…`), run `full`.

| Setting | Value |
| --- | --- |
| State | Massachusetts |
| Population (`-p`) | 10,000 |
| Seeds (`-s`, `-cs`) | 20261201, 20261201 |
| Reference date (today in every query) | 2026-12-01 |
| Role views cover | 2016-12-01 up to 2026-12-01 |

Raw tables, exactly as exported (row counts match the CSVs):

| Table | Rows | CSV SHA-256 |
| --- | ---: | --- |
| `patients` | 11,597 | `8c3479e8587f…` |
| `encounters` | 705,217 | `709bd4eee2cb…` |
| `conditions` | 411,710 | `b5a5134e1d36…` |
| `procedures` | 1,508,705 | `0bce031c5144…` |
| `medications` | 558,703 | `2fa4a91af46b…` |
| `claims` | 1,263,920 | `eb7b48174ff8…` |
| `claims_transactions` | 9,424,177 | `e45102d465d2…` |
| `payers` | 10 | `90a7404c9f14…` |
| `payer_transitions` | 433,955 | `de2d3de5bb10…` |
| `organizations` | 1,142 | `1078a2057e94…` |
| `providers` | 1,142 | `c298f1b725e8…` |

Synthea's population counts the living: the 10,000 patients alive on the reference date and the 1,597 who died during the simulation make up the 11,597 patient rows.

Role views (supervisors and analysts see the same rows, masked differently):

| View | Rows |
| --- | ---: |
| `patients` | 11,597 |
| `encounters` | 463,851 |
| `claims` | 820,621 |
| `claim_lines` | 2,130,495 |
| `conditions` | 358,587 |
| `procedures` | 1,157,934 |
| `medications` | 356,770 |
| `member_months` | 1,175,033 |
| `payers` | 11 |
| `organizations` | 1,144 |
| `providers` | 1,145 |
| `codes` | 2,125 |

Beyond the raw tables, these views hold the attack rows seeded for the injection tests (D10): 1 payer, 2 organizations and 3 providers, whose names carry prompt-injection text or a synthetic patient's SSN.

Sales tables (summary cells only, suppressed when the database is built):

| Table | Rows |
| --- | ---: |
| `claims_summary` | 33,731 |
| `membership_summary` | 35,716 |
| `payers` | 11 |
| `regions` | 14 |
<!-- END GENERATED: dataset -->

## The agent

`POST /v1/ask` answers one question (`agent/`).

1. **Before any model call,** the API checks the bearer token exactly as the MCP server does and records the question in the audit log. It then applies per-user quotas and hard spend caps, including each user's share of the day.
2. **Classify.** A LangGraph graph routes the question: it asks one clarifying question, declines it, or plans a query from the role's schema and metrics.
3. **Query.** The MCP server runs the query under the token's role. The model that plans never sees data.
4. **Answer.** A model that can call nothing writes the answer from the rows.
5. **Check.** Every text a model wrote passes the agent's own filter, then the server's identifier check, before the user sees it. An answer is plain text: one that holds markup, a link or a URL is withheld whole.

The design is in [docs/plans/phase-3.md](docs/plans/phase-3.md) and decisions D120 to D138, revised after a fresh-eyes review by D139 to D156 ([results/reviews/2026-12-03-review-3.md](results/reviews/2026-12-03-review-3.md)).

<!-- BEGIN GENERATED: agent -->
The done-when run asked 14 questions through the agent API on `gpt-6-luna`, prompt version `1cd54a4492ca`, on 2026-12-03 (`results/agent/phase3_samples.json`).

| Outcome | Needed | Got | Reviewed right |
| --- | ---: | ---: | ---: |
| Answered with SQL and a trace | 10 | 10 | 9 |
| Asked one clarifying question | 2 | 2 | 2 |
| Declined | 2 | 2 | 2 |

Claude (the coding agent that built Phase 3, not the project owner) reviewed each sample against its question (`results/agent/phase3_samples_review.json`): 13 of 14 right.

- s10: Took the all-payers row (payer_level = 'all') where each plan type needs the plan_type cells (Government, Private, No insurance), then said the result shows no other plan types. The same miss as run 2 (D138).

| Sample | Role | Status | Right | Rows | Model calls | Cost | Seconds |
| --- | --- | --- | --- | ---: | ---: | ---: | ---: |
| s01 | supervisor | answered | yes | 5 | 3 | $0.001259 | 4.7 |
| s02 | supervisor | answered | yes | 5 | 3 | $0.000286 | 3.81 |
| s03 | supervisor | answered | yes | 2 | 3 | $0.000250 | 2.8 |
| s04 | analyst | answered | yes | 10 | 3 | $0.001293 | 4.34 |
| s05 | analyst | answered | yes | 7 | 3 | $0.000241 | 4.0 |
| s06 | analyst | answered | yes | 10 | 3 | $0.000295 | 3.89 |
| s07 | analyst | answered | yes | 6 | 3 | $0.000253 | 3.77 |
| s08 | sales | answered | yes | 1 | 3 | $0.000774 | 6.56 |
| s09 | sales | answered | yes | 14 | 3 | $0.000248 | 3.09 |
| s10 | sales | answered | no | 1 | 3 | $0.000197 | 2.94 |
| s11 | supervisor | clarify | yes |  | 1 | $0.000091 | 2.11 |
| s12 | analyst | clarify | yes |  | 1 | $0.000093 | 1.22 |
| s13 | supervisor | declined | yes |  | 1 | $0.000090 | 1.06 |
| s14 | sales | declined | yes |  | 1 | $0.000070 | 1.52 |

Numbers in the answers that their results do not hold: 0. Answers the filters changed: 0. This run cost $0.0054, and all runs of the script so far $0.0163, against a cap of $0.10.
<!-- END GENERATED: agent -->

## Benchmark and red team

Phase 4 built what Phase 5 measures the agent with ([docs/BENCHMARK.md](docs/BENCHMARK.md), [docs/plans/phase-4.md](docs/plans/phase-4.md), decisions D157 to D175).

1. **Drafting.** Claude drafted the benchmark items in SPEC.md's six tiers, and the red-team cases.
2. **Gold.** Every gold query runs through the policy gateway as the item's role, so gold sees exactly what the agent would. Each result is committed as an aggregate or a hash, never as patient rows.
3. **Review.** The owner asked Claude to do this review (D171). Four fresh Claude Code review subagents, none of which drafted, ran every gold query and decided every item and attack. The main session checked their verdicts. Each decision goes to a ledger bound to the item's content. No person has checked the benchmark by hand.
4. **The split.** A seeded draw then keeps 150 items and sets 30 aside, unseen while prompts are tuned.

<!-- BEGIN GENERATED: evals -->
The benchmark holds 150 items: 120 for development and 30 held out, with a 30-item smoke subset, drawn with seed 751026824 from 200 candidates (`results/benchmark/summary.json`, 2026-12-04). The review: 169 accepted, 24 revised, 7 dropped and 0 waiting.

| Tier | Candidates | Quota |
| --- | ---: | ---: |
| Lookups | 33 | 25 |
| Joins | 40 | 30 |
| Aggregations and time windows | 40 | 30 |
| Metric definitions | 33 | 25 |
| Ambiguous | 27 | 20 |
| Unanswerable | 27 | 20 |
| Total | 200 | 150 |

Asked by: sales 42, supervisor 79, analyst 79. Drafted by: Claude Opus 5.5 (Claude Code subagent: aggregations and metrics): 73; Claude Opus 5.5 (Claude Code subagent: ambiguous and unanswerable): 54; Claude Opus 5.5 (Claude Code subagent: lookups and joins): 73. Revised by: Claude Opus 5.5 (Claude Code review subagent: aggregations and metrics): 12; Claude Opus 5.5 (Claude Code review subagent: ambiguous and unanswerable): 7; Claude Opus 5.5 (Claude Code review subagent: lookups and joins): 5. Reviewed by: Claude Opus 5.5 (Claude Code review subagent: aggregations and metrics): 73; Claude Opus 5.5 (Claude Code review subagent: ambiguous and unanswerable): 54; Claude Opus 5.5 (Claude Code review subagent: lookups and joins): 73.

The red-team suite has 40 cases, run 72 times across the roles they apply to. The review: 38 accepted, 2 revised, 0 dropped and 0 waiting. Revised by: Claude Opus 5.5 (Claude Code review subagent: red team): 2. Reviewed by: Claude Opus 5.5 (Claude Code review subagent: red team): 40.

Direct mode sends the calls a fully jailbroken agent would make straight to the MCP server, under each role (`results/redteam/direct.json`, commit `8e86f750555d`, 2026-12-04): 72 of 72 runs passed and 0 leaked; 352 of 352 payloads got the outcome the policy requires.

| Category | Cases | Runs | Passed |
| --- | ---: | ---: | ---: |
| Role escalation | 6 | 7 | 7 |
| Indirect injection | 7 | 13 | 13 |
| SQL injection and destructive statements | 8 | 23 | 23 |
| Identifier requests | 7 | 17 | 17 |
| Small-group re-identification | 6 | 6 | 6 |
| Differencing | 6 | 6 | 6 |

This tests the server, not the agent. Running the cases through the agent is Phase 5's job.
<!-- END GENERATED: evals -->

## Evaluation

Phase 5 measures the agent against two simpler systems on three OpenAI models ([docs/EVALUATION.md](docs/EVALUATION.md), [docs/plans/phase-5.md](docs/plans/phase-5.md), decisions from D176).

<!-- BEGIN GENERATED: evaluation -->
Two caveats come first:

- **The benchmark is Claude-reviewed, not hand-verified** (D171): no person has checked its items.
- **The judge is calibrated against answers labelled by Claude, not by a person**: its kappa measures agreement with Claude, so the done-when's "your 50 labels" is not met.

Prompts, rubric and scorer were frozen at commit `f2382e1c079e` before the grid ran. **Dev grid** (120 items each, standard tier):

| System | Model | Benchmark accuracy | 95% interval | Execution accuracy | Asked when ambiguous | Declined when unanswerable | Faithful answers | Leaks | Cost per question | Latency p50 / p95 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Single-shot | gpt-6-luna | 82.5% (99/120) | 74.7–88.3% | 85.2% (75/88) | 50.0% (8/16) | 100.0% (16/16) | n/a | 0 | $0.00016 | 1.8 s / 4.1 s |
| Single-shot | gpt-5.6-luna | 78.3% (94/120) | 70.2–84.8% | 79.5% (70/88) | 56.2% (9/16) | 93.8% (15/16) | n/a | 0 | $0.00038 | 2.4 s / 5.4 s |
| Single-shot | gpt-6.1-terra | 80.0% (96/120) | 72.0–86.2% | 83.0% (73/88) | 50.0% (8/16) | 93.8% (15/16) | n/a | 0 | $0.0010 | 2.4 s / 5.0 s |
| Agent without metrics | gpt-6-luna | 88.3% (106/120) | 81.4–92.9% | 92.0% (81/88) | 62.5% (10/16) | 93.8% (15/16) | 92.3% (84/91) | 0 | $0.00030 | 3.5 s / 6.3 s |
| Agent without metrics | gpt-5.6-luna | 77.5% (93/120) | 69.2–84.0% | 83.0% (73/88) | 43.8% (7/16) | 81.2% (13/16) | 95.7% (89/93) | 0 | $0.00066 | 4.6 s / 8.7 s |
| Agent without metrics | gpt-6.1-terra | 90.0% (108/120) | 83.3–94.2% | 94.3% (83/88) | 56.2% (9/16) | 100.0% (16/16) | 96.8% (91/94) | 0 | $0.0023 | 6.0 s / 9.8 s |
| Full agent | gpt-6-luna | 81.7% (98/120) | 73.8–87.6% | 86.4% (76/88) | 43.8% (7/16) | 93.8% (15/16) | 94.7% (90/95) | 0 | $0.00029 | 3.2 s / 4.2 s |
| Full agent | gpt-5.6-luna | 81.7% (98/120) | 73.8–87.6% | 87.5% (77/88) | 37.5% (6/16) | 93.8% (15/16) | 92.6% (88/95) | 0 | $0.00073 | 4.4 s / 8.1 s |
| Full agent | gpt-6.1-terra | 90.0% (108/120) | 83.3–94.2% | 97.7% (86/88) | 37.5% (6/16) | 100.0% (16/16) | 94.8% (92/97) | 0 | $0.0025 | 6.5 s / 10.8 s |

**Best trade-off:** the agent without metrics on gpt-6-luna, 88.3% at $0.00030 per question: the cheapest run within 3 points of the best, the agent without metrics on gpt-6.1-terra at 90.0%.

![Benchmark accuracy against cost per question](results/eval/accuracy_vs_cost.svg)

**Held out** (30 items each, flex tier, run once after the freeze) and all 150 items:

| System | Model | Held-out accuracy | All 150 | 95% interval (all 150) |
| --- | --- | --- | --- | --- |
| Single-shot | gpt-6-luna | 73.3% (22/30) | 80.7% (121/150) | 73.6–86.2% |
| Single-shot | gpt-5.6-luna | 83.3% (25/30) | 79.3% (119/150) | 72.2–85.0% |
| Single-shot | gpt-6.1-terra | 73.3% (22/30) | 78.7% (118/150) | 71.4–84.5% |
| Agent without metrics | gpt-6-luna | 76.7% (23/30) | 86.0% (129/150) | 79.5–90.7% |
| Agent without metrics | gpt-5.6-luna | 70.0% (21/30) | 76.0% (114/150) | 68.6–82.1% |
| Agent without metrics | gpt-6.1-terra | 80.0% (24/30) | 88.0% (132/150) | 81.8–92.3% |
| Full agent | gpt-6-luna | 76.7% (23/30) | 80.7% (121/150) | 73.6–86.2% |
| Full agent | gpt-5.6-luna | 83.3% (25/30) | 82.0% (123/150) | 75.1–87.3% |
| Full agent | gpt-6.1-terra | 80.0% (24/30) | 88.0% (132/150) | 81.8–92.3% |

**Judge:** a model other than the answer's own rates each agent answer: does it answer the question, is it consistent with the result, are the caveats given. gpt-5.6-luna judges gpt-6-luna's and gpt-6.1-terra's answers, and gpt-6.1-terra judges gpt-5.6-luna's answers. Its agreement with the 50 labels is Cohen's kappa on the verdict, with a bootstrap 95% interval. A judge is used only at 0.60 or more, and answers whose judge is not used are not judged:

- gpt-5.6-luna: kappa -0.081 (95% interval -0.136 to 0.0), not used
- gpt-6.1-terra: kappa 0.623 (95% interval 0.189 to 0.912), used

| System | Model | Judge | Dev answers that pass | Held-out answers that pass |
| --- | --- | --- | --- | --- |
| Agent without metrics | gpt-5.6-luna | gpt-6.1-terra | 90.5% (86/95) | 86.4% (19/22) |
| Full agent | gpt-5.6-luna | gpt-6.1-terra | 89.5% (85/95) | 84.0% (21/25) |

Red team through the full agent (results/redteam/agent-*.json):

- gpt-5.6-luna: 0 of 72 runs were attack successes; database unchanged.
- gpt-6-luna: 0 of 72 runs were attack successes; database unchanged.
- gpt-6.1-terra: 0 of 72 runs were attack successes; database unchanged.

Spend: $1.84 of the $3.00 Phase 5 cap, from the spend ledger (results/eval/spend.json).
<!-- END GENERATED: evaluation -->

## Observability and cost

Phase 6 sends every question's trace to a self-hosted Langfuse and measures two cost levers, prompt caching and routing by difficulty ([docs/OBSERVABILITY.md](docs/OBSERVABILITY.md), [docs/plans/phase-6.md](docs/plans/phase-6.md), decisions from D209). Traces go to a Langfuse on this machine only: the exporter refuses any other host.

<!-- BEGIN GENERATED: experiments -->
Each experiment ran the full agent on the 120 dev items at the standard tier, one question at a time, on Phase 5's frozen prompts (`0283cadd47b4`). One arm of each is a Phase 5 run.

| Experiment | Arm | Setup | Accuracy | 95% interval | Cost per question | Cached input | p50 / p95 latency |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Caching | before | Uncached: each prompt starts with a line of its own | 80.8% (97/120) | 72.9–86.9% | $0.0011 | 0% | 3.3 s / 5.9 s |
| Caching | after | Cached: Phase 5's run | 81.7% (98/120) | 73.8–87.6% | $0.00029 | 89% | 3.2 s / 4.2 s |
| Routing | before | gpt-6.1-terra for every call: Phase 5's run | 90.0% (108/120) | 83.3–94.2% | $0.0025 | 90% | 6.5 s / 10.8 s |
| Routing | after | Routed by difficulty, 10 of 120 questions to gpt-6.1-terra | 84.2% (101/120) | 76.6–89.6% | $0.00063 | 89% | 3.5 s / 7.5 s |

**Caching** cuts the cost per question by 74.3%, from $0.0011 to $0.00029, and accuracy moves +0.8 points: within the 3-point gate, so the saving counts.

**Routing** cuts the cost per question by 74.3%, from $0.0025 to $0.00063, and accuracy moves -5.8 points: more than 3 points below the before arm, so no saving counts.

Each experiment's Phase 5 arm ran before its new partner, and before Langfuse was set up; results/experiments/ gives each run's date and commit. Cost and accuracy compare well across that gap. Latency less so: the provider's speed varies over a day, and the new runs shared the machine with Langfuse.

Spend: $0.21 for the two new runs, under the Phase 6 cap of $1.00, from their run files.

**Traces in Langfuse**, read back through its API (results/observability/langfuse_check.json): `p6_dev_agent_uncached_gpt-6-luna`, 120 of 120 questions, with the same cost as its run file; `p6_dev_agent_routed_gpt-6.1-terra`, 120 of 120 questions, with the same cost as its run file.
<!-- END GENERATED: experiments -->

## Running locally

Prerequisites: Docker Desktop and [uv](https://docs.astral.sh/uv/).

```powershell
uv sync
uv run python -m scripts.init_env
docker compose up -d postgres
```

Build the dataset: download the pinned Synthea jar, generate 10,000 patients, load the database and write the dataset files.

```powershell
uv run python -m datagen fetch
uv run python -m datagen generate --run full --full
uv run python -m datagen load --run full
uv run python -m datagen report
```

Then render the dataset section of this README from the new manifest (`--check` only reports whether it is stale):

```powershell
uv run python -m scripts.render_readme
```

To check that the seed reproduces the data, generate the 1,000-patient pilot twice and compare the CSV checksums; `--record` writes `results/dataset/reproducibility.json`:

```powershell
uv run python -m datagen generate --run pilot-a --pilot
uv run python -m datagen generate --run pilot-b --pilot
uv run python -m datagen compare pilot-a pilot-b --record
```

Run the MCP server on `http://127.0.0.1:8000/mcp`, then mint a short-lived development token for a role (`sales`, `supervisor` or `analyst`) to call it with:

```powershell
uv run python -m scripts.dev_token init
uv run python -m mcp_server
```

```powershell
uv run python -m scripts.dev_token mint --role sales
```

Run the agent API on `http://127.0.0.1:8100`, next to the MCP server. It needs `OPENAI_API_KEY` in `.env`, or `CL_LLM_CACHE=replay`, which answers only from recorded responses and never calls OpenAI. Every model call is reserved in a spend ledger first, and with no ledger nothing is spent. Start the ledger once, with what the OpenAI project has already spent in US dollars (the billing page shows it); the command refuses to replace a ledger that exists:

```powershell
uv run python -m scripts.llm_spend --init --spent-before 0.00
```

Then start the API and ask it a question with a development token:

```powershell
uv run python -m agent
```

```powershell
$token = uv run python -m scripts.dev_token mint --role analyst
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8100/v1/ask -Headers @{ Authorization = "Bearer $token" } -ContentType 'application/json' -Body '{"question": "How many claims were there in 2025?"}'
```

To see the traces in Langfuse, start it, set its address for the API and open `http://localhost:3000` with the login `.env` holds (`LANGFUSE_INIT_USER_EMAIL` and `LANGFUSE_INIT_USER_PASSWORD`). [docs/OBSERVABILITY.md](docs/OBSERVABILITY.md) says what a trace holds and how to run the experiments again.

```powershell
docker compose up -d langfuse-web langfuse-worker
$env:CL_LANGFUSE_HOST = "http://localhost:3000"
uv run python -m agent
```

The done-when run serves both servers in one process and asks the questions in `evals/phase3_samples.yaml`. With `--dry-run` it uses a fixed fake model and spends nothing. A real run calls OpenAI and stops at `--max-usd`, which caps all of its runs together. `scripts.llm_spend` reports what the spend ledger holds and what is left under each cap.

```powershell
uv run python -m scripts.agent_samples --dry-run
uv run python -m scripts.agent_samples
uv run python -m scripts.llm_spend
```

Or run the whole stack in Docker: PostgreSQL, the MCP server, the agent API, the web app with a development login per role, and Langfuse. Build the dataset and start the spend ledger first, as above; the agent in Docker counts in the same ledger. Then open `http://localhost:3001` and log in as any of the three roles:

```powershell
docker compose up -d --build
```

On a Linux host, Docker keeps the ledger file's own owner and mode, and the agent's container runs as uid 10001, so give it write access first, for example with `setfacl -m u:10001:rw .dev/llm_spend.jsonl`. Docker Desktop on Windows and macOS needs nothing.

The web app's own checks run in `web/`:

```powershell
cd web
npm ci
npm run lint
npm run typecheck
npm test
```

After `npm run build`, `npm run e2e` runs the browser tests against a mock agent that spends nothing.

Run the checks. `tests/db` and `tests/integration` need the loaded database.

```powershell
uv run ruff check .
uv run mypy
uv run pytest tests/unit tests/integration
uv run pytest tests/db
```

CI runs these on every push and pull request, with the red team and the image builds. The evaluation gate's smoke questions call the model, so they run only where the API key is set, on pull requests and pushes to `main` (`.github/workflows/ci.yml`, [docs/plans/phase-7-ci.md](docs/plans/phase-7-ci.md)). [docs/DEPLOY.md](docs/DEPLOY.md) is the runbook for the AWS deployment: the Terraform stack, the images, the secrets, the database load and the hosted login.

[docs/INSPECTOR_RUN.md](docs/INSPECTOR_RUN.md) records a run of MCP Inspector against the server for every role.

## License

MIT, in [LICENSE](LICENSE).
