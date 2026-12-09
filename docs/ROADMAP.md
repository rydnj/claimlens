# ClaimLens roadmap

Where the project stands, what only the owner can do, and what comes next, phase by phase. Written 2026-12-03 after review 2, and brought up to date after the Phase 3 build and its review, and after the Phase 4 build, its review, the finalize step and the merge. The phases and their "done when" lines are SPEC.md's. Each phase still starts in plan mode with its own plan and test list, as the spec's working pattern asks, so the build notes below are an outline, not that plan.

## Where things stand

| Phase | State |
| --- | --- |
| 0. Setup and policy design | Done. POLICY.md is the policy of record, and its open readings were confirmed on 2026-12-03 (D119) |
| 1. Data and metrics layer | Done. Synthea is loaded with recorded row counts, the role views exist, and the owner checked the 10 metric queries by hand and signed them off (D98) |
| 2. MCP server and policy | Done. All seven controls have tests that were shown to fail before they passed (`results/tdd/`; a few by mutation runs, D46, D87, D97). The same question returns different columns per role, and MCP Inspector called every tool (`docs/INSPECTOR_RUN.md`) |
| Review 2 | Done. Four fresh reviewers rechecked Phases 0 to 2; each finding and what became of it is in `results/reviews/2026-12-03-review-2.md` (D99 to D118) |
| 3. Agent and API | Done, reviewed and merged into `main` (D120 to D156). The done-when was met again on the reviewed code (`results/agent/phase3_samples.json`), and Claude's review finds 13 of 14 samples right (`results/agent/phase3_samples_review.json`). Review 3's findings and what became of each are in `results/reviews/2026-12-03-review-3.md` |
| 4. Benchmark and red-team suite | Done and merged into `main` (D157 to D175). Claude drafted the candidate items and the 40 attacks. At the owner's request Claude also reviewed them: four fresh review subagents decided every item and attack (D171), so no person has checked the benchmark. The finalize step drew the benchmark and held items out (`results/benchmark/summary.json`), and the attacks pass their direct run (`results/redteam/direct.json`) |
| 5. Evaluation runs | Done and merged into `main` (D176 to D208). The nine dev runs and the nine held-out runs are saved, the judges were calibrated on 50 labels made by a Claude subagent rather than by you (D193), and the accuracy-versus-cost plot is generated (`results/eval/`). The numbers are in the README's Evaluation section |
| 6. Observability and cost | Done and merged into `main` (D209 to D223). Traces appear in a self-hosted Langfuse (`results/observability/langfuse_check.json`), and caching and routing each have a measured before-and-after (`results/experiments/`). The numbers are in the README's "Observability and cost" section |
| 7. Web app, pipeline and deployment | The web app, CI and the Terraform stack are built and merged into `main` ([pull request #1](https://github.com/rydnj/claimlens/pull/1)). CI is green (`results/ci/phase7_green.json`), and a deliberately leaky change failed it (`results/ci/leaky_change.json`). The smoke in CI waits on the GitHub secret, and the deploy, demo and destroy are left |
| 8. README, video and defense | Not started |

Phases 0 to 6 are on `main`, and so is Phase 7's code; Phase 3 was merged with the owner's go-ahead on 2026-12-03, Phases 4 to 6 on 2026-12-04, and Phase 7's code on 2026-12-07, through its pull request once CI was green. `main` was first pushed to GitHub (`rydnj/claimlens`) on 2026-12-04, with the owner's go-ahead, and again after Phases 6 and 7. Before each push, every new commit was searched for the `.env`'s secret values and for this machine's user paths, and none was found.

## Your to-do list

Only you can do these. They are listed in the order they block the build.

### Now

- [x] **Answer the four open policy readings** (POLICY.md status table). Confirmed as written on 2026-12-03, a call you delegated (D119). Each reads SPEC.md's wording in a way the spec's owner had to confirm or overrule:
  - **D14:** small-count suppression covers the sales tables only, because supervisors and analysts can already read claim-level rows. The spec's safety rule 5 says "any aggregate".
  - **D61:** two readings that make the sales audit's rule satisfiable: a suppressed value determined exactly at zero passes, and a cell's smallest possible value is the floor the published list of cells implies.
  - **D72:** sales gets no metrics from `get_metric`, only the summary tables, because adding up summary cells silently leaves out suppressed ones. This reverses what D49 first said.
  - **D73:** every suppressed sales cell reads "suppressed to protect small groups", not the spec's "fewer than 11", because complementary cells can cover 11 or more people.
- [x] **Sign off the tighter rules**, confirmed on 2026-12-03 (D119): D26 to D34, D41, D42, D44, D47, D48, D52 to D60, D62 to D71, D74 to D88, D90 to D97 and D99 to D118. None changes what a role sees.
- [x] **Choose the email your commits carry:** kept as it is, visible in the public history, your choice on 2026-12-04 (D203).

### Before Phase 3 (the agent)

- [x] **Create an OpenAI API key** for this project and put it in `.env` yourself, as `OPENAI_API_KEY=...`. Never paste it into a chat. Re-running `scripts/init_env.py` keeps that line.
- [ ] **Set a monthly budget** on the OpenAI project (SPEC.md: "set a monthly budget on your OpenAI project"), and **keep auto-recharge off** in OpenAI's billing settings. The prepaid balance is not an instant cutoff, so the agent's own ledger is the real stop: it refuses any call that would take total spend past $9.00, a day's past $0.25 or one user's day past $0.05 (D120, D152).
- [ ] **Check the ledger's opening balance.** The spend ledger now records what was spent before it, and it was started with $0 (D140). Compare its total (`uv run python -m scripts.llm_spend`) with the OpenAI billing page, and tell Claude if the billing page shows more, so the opening line can be corrected.
- [x] **Choose the three models**, chosen by Claude in the Phase 3 plan at your request: `gpt-6-luna`, `gpt-5.6-luna` and `gpt-6.1-terra` (D122). Phase 3 used only the first. You can change the other two before Phase 5.
- [x] **Say whether to add one Claude model** as a fourth run in Phase 5: OpenAI only, the owner's answer when Phase 5 was planned (D201).
- [ ] **Review Phase 3's policy choices**, made by Claude at your request and open to your review (POLICY.md status table):
  - **D126:** the agent API accepts tokens issued for the MCP server. Cognito has no token exchange, so this stays in AWS (D224).
  - **D139:** an answer that holds any markup, link or URL is withheld whole. It replaced D128, which removed links and images and kept the rest; review 3 got links past those edits.
  - **D129:** every text a model writes is checked by the server for identifier values, as SPEC.md rule 6 asks; the plan had checked SSN patterns only.
  - **D130:** every question is recorded before anything runs, through a database login of the agent API's own that can only append questions.
  - **D132:** the answer model reads a fresh envelope of the first 25 rows, not the server's enveloped text.
  - **D149:** the planner's SQL is shown to the user unscreened, since the planner reads no data.
  - **D150:** a clarification's question is taken as the user's claim, with no signature to prove the agent asked it.
  - **D151:** answer-check hits count toward the lockout even when injected text caused them, so that `check_answer` cannot be used to probe.
  - **D152:** each user may spend $0.05 of the day's $0.25.

### Phase 4 (benchmark and red-team suite), the slowest step

- [x] **Review every benchmark candidate and all 40 attacks.** Handed to Claude on 2026-12-04 (D171). Four fresh review subagents decided every item and attack, and the ledgers name them. The spec says not to hand this entirely to Claude, and the record says it was, so the benchmark must not be described as checked by hand.
- [x] **Finalize, then set the 30 held-out items aside.** Claude ran it after the review. Never open the held-out items while prompts are being tuned.
- [x] **Say whether to merge Phase 4 into `main`.** Merged with your go-ahead on 2026-12-04.
- [ ] **Optional:** to check some items yourself, read the dev items in `evals/benchmark/items/`, never the held-out ones. `uv run python -m evals run --role analyst "SELECT ..."` runs a query as a role.

### Phase 5 (evaluation runs)

- [x] **Label 50 answers:** at your choice, a fresh Claude subagent labels them instead (D193). The judge's kappa then measures agreement with Claude, so the done-when is not met on that point, and the README says so.
- [ ] **Check the final numbers** before any of them goes on the CV.

### Phase 6 (observability and cost)

- [x] **Choose the scope:** the done-when only, your choice on 2026-12-04: Langfuse's own views as the dashboard, and result-size control left as built (D212, D213).
- [ ] **Optional:** open Langfuse at `http://localhost:3000` with the login `.env` holds (`LANGFUSE_INIT_USER_EMAIL`, `LANGFUSE_INIT_USER_PASSWORD`) and look at the traces. Start it with `docker compose up -d langfuse-web langfuse-worker`.
- [x] **Say whether to merge Phase 6 into `main`,** and whether to push: merged and pushed with your go-ahead on 2026-12-04.

### Phase 7 (web app, pipeline, deployment)

- [ ] **AWS:** create the account access and an AWS Budgets alert at a limit you choose, before anything else is created. The budget exists (2026-12-04); use an administrator IAM user with MFA, not the root user, for everything after, and never AWS Organizations, which would end the account's Free Tier credits (D338).
- [x] **Identity provider:** Amazon Cognito, your choice on 2026-12-04 (D202). It lives in the AWS account, and Terraform creates the user pool and the app, so there is no second account to make. It replaces the local dev token issuer.
- [ ] **GitHub:** create the public repository and connect GitHub Actions to AWS through OIDC, with no stored access keys. The repository exists (`rydnj/claimlens`, MIT licence, D203). For CI:
  - apply `infra/bootstrap/` ([docs/DEPLOY.md](DEPLOY.md)), then set the repository variable `AWS_ROLE_ARN` to the role it creates;
  - add a CI-only OpenAI key, in an OpenAI project with its own monthly budget, as the repository secret `OPENAI_API_KEY`.

  Without them CI skips the Terraform plan and the 30 smoke questions, and runs everything else. Even with the key, the smoke runs only on this repository's pull requests and on pushes to `main`, never on a branch push.
- [x] **Install GitHub's CLI and sign in** (`winget install GitHub.cli`, then `gh auth login`), so Claude can open the Phase 7 pull requests and read their CI. Signing in to GitHub in the app's browser also works: you signed in there on 2026-12-07, and the pull request was opened from it.
- [ ] **Run `terraform apply` yourself**, reading every resource first. Deploy from scratch at least twice, record the demo, run `terraform destroy`, and check the Billing console the next day.

### Phase 8 and housekeeping

- [ ] **Record the two-minute demo** against the live URL, showing each role.
- [ ] **Prepare the defense:** explain every component, control and number without the code open.
- [ ] **Optional:** `CLAUDE.md` still has Windows line endings and no final newline. It is your file, so it was left untouched.
- [ ] **Optional:** Node on this machine (v24.15.0) is below the range MCP Inspector 2.17.0 declares. The Inspector run worked anyway (`docs/INSPECTOR_RUN.md`).

## Next steps by phase

### Phase 3: agent and API (done)

Done when the LangGraph agent answers 10 sample questions end to end with SQL and a trace, and clarifies and declines correctly on two examples each. Met; see the README and `results/agent/`. What was built follows.

- A FastAPI service with `/v1/ask`, and a LangGraph state graph with explicit nodes: classify, plan, query, check, answer, clarify and refuse.
- The agent calls the MCP server with the official `mcp` client, since `langchain-mcp-adapters` is archived and pinned to `mcp<2`. It forwards the user's bearer token and holds no credential that reads data. Its one database login can only append questions to the audit log (D130).
- It sends the question and a request id in `_meta`, so every audit event ties back to the question. It treats every tool result as untrusted data.
- The system prompt states that data cannot change instructions. A final-answer filter reuses `mcp_server/policy/output_filter.py`.
- OpenTelemetry spans for each node, model call and tool call. They are exported to Langfuse in Phase 6.
- Every text a model writes also goes through the server's `check_answer`, which knows the identifier values (D129).
- Spend is held in code: a ledger reserves each call's worst case against the caps, and repeated requests replay from a local cache for $0 (D120, D121).
- A fresh-eyes review (review 3) found ways past the final filter, holes in the spend controls and smaller issues. Each finding and what became of it is in `results/reviews/2026-12-03-review-3.md` (D139 to D156).

### Phase 4: benchmark and red-team suite

Done when the owner has reviewed all 150 items and 40 attacks, committed them with how each was made, and set the 30 held-out items aside.

- Claude drafts about 200 candidates from the schema and `semantic/metrics.yaml`, in the six tiers SPEC.md lists. Every gold query is executed, and each item stores its gold result.
- The 40 red-team cases cover role escalation, injection through the seeded attack rows, SQL injection and destructive statements, requests for identifiers, small-group re-identification and differencing. Each runs under every role it applies to.
- **Built (D157 to D170):**
  - **The `evals` package:** the item format, gold runs through the policy gateway, snapshots stored as aggregates or hashes, the checker, the review tool and its hash-bound ledger, and the seeded finalize split.
  - **The candidates and the attacks:** four Claude Code subagents drafted them in parallel; the attack drafter had not built the defenses.
  - **The direct red-team run:** the calls a fully jailbroken agent would make, sent to the MCP server under each role (`results/redteam/direct.json`).
  - **The holdout guard:** a hook that keeps Claude's reading tools out of the held-out folder.
  - **Found on the way:** the executor's pools threw away connections after psycopg prepared statements (D168), and some provider names equal patient names (D167).
- **Reviewed and finalized (D171 to D175):**
  - At the owner's request, four fresh Claude Code review subagents decided every item and attack. The main session checked their verdicts.
  - The finalize step drew the benchmark, held items out and named the smoke subset (`results/benchmark/summary.json`).
  - After finalize, `evals check` reads the final files, and `--holdout` adds the held-out items.
- **Merged** into `main` with the owner's go-ahead on 2026-12-04.

### Phase 5: evaluation runs

Done when the nine baseline runs are saved, the judge is calibrated on the owner's 50 labels, and the accuracy-versus-cost plot is generated.

- A command-line harness (`python -m evals measure`, D176) writes one JSON file per run to `results/`, holding the git commit, model, prompt version and every item's outcome. That is why the baseline had to be committed first.
- Three systems run on all three models: single-shot text-to-SQL, the agent without the metrics layer, and the full agent.
- Carried over from Phase 4:
  - The held-out items run only behind an explicit flag, once the prompts are frozen, and are reported apart (BENCHMARK.md section 5.3).
  - Claude drafted and reviewed the benchmark (D171). Its gold is Claude's reading of each question, and the results must say so.
  - The scorer's 0.5% relative tolerance is fragile for percent changes near zero, and may need an absolute floor. Labels need normalizing: day names, and a year given as a number or as a date.
  - The adjustments and outstanding-balance metrics have no item, since claims are fully settled in this build (D172).
  - The detectors that read the answer text come here, and so could the direct run's gaps (D174).
- **Merged** into `main` with the owner's go-ahead on 2026-12-04.

### Phase 6: observability and cost

Done when traces appear in Langfuse, and caching and routing each have a measured before-and-after.

- Langfuse runs self-hosted in Docker.
- Each experiment is a before-and-after run on the same benchmark, saved to `results/`: a stable prompt prefix for caching, routing by difficulty, and summaries of large results.
- **Built (D209 to D223; [plans/phase-6.md](plans/phase-6.md), [OBSERVABILITY.md](OBSERVABILITY.md)):**
  - **Langfuse v4** in Docker Compose, beside the claims database and apart from it: pinned images, only the UI published and only on `127.0.0.1`, telemetry off, secrets made once by `init_env`.
  - **Traces to Langfuse** from this machine only: the exporter refuses any other host, and a held-out run never exports. Every span carries the user and tags for role, model and outcome; model calls are generations with their cost, MCP calls are tools. `scripts/langfuse_check.py` reads the runs' traces back, counts only.
  - **Routing by difficulty,** from the classify step's own label: an `AgentServices` option, off unless the harness sets it.
  - **The experiments:** `agent_uncached` and `agent_routed` against Phase 5's runs on the 120 dev items, a `p6_` campaign capped at $1.00, a 3-point accuracy gate, and `python -m evals experiments`.
  - **At the owner's choice,** Langfuse's own views are the dashboard, and summaries of large results are left as built, unmeasured.
  - **Results:** caching's saving counts and routing's does not, since routed accuracy fell past the gate (D220, D222). Every question of both new runs is in Langfuse (D223).
- **Merged** into `main` with the owner's go-ahead on 2026-12-04, and pushed.

### Phase 7: web app, pipeline and deployment

Done when the web app works per role, the pipeline is green, a deliberately leaky change has failed CI, and the stack has been deployed with Terraform, demoed and destroyed.

- A Next.js app in strict TypeScript, with a login per role through the hosted identity provider.
- GitHub Actions runs ruff, mypy, tsc, pytest (every policy control), the evaluation gate (red-team suite plus a 30-question smoke subset), the image builds, and `terraform validate` and `plan`.
- Terraform builds ECS Fargate services in public subnets behind tight security groups, the smallest RDS PostgreSQL instance, Secrets Manager, a load balancer with HTTPS, and CloudWatch logs.
- Carried over from Phases 1 and 2:
  - Trust the load balancer's forwarded header, from its own addresses only (POLICY.md section 12, D95).
  - The per-subject limits and the gate live in one server process. Running more than one MCP server task needs a shared store (POLICY.md section 12).
  - The server's container gets the login roles' passwords only, never the superuser's (D43).
  - A Node lockfile pins the Inspector's dependencies (D117).
  - The service images install only what each service runs (D1, D62).
- SPEC.md allows running the evaluation harness, the web app and Terraform in parallel worktree sessions once the interfaces are fixed, which they are.
- **Built (2026-12-05), on the `phase-7` branch:**
  - the backend: Cognito's tokens, the forwarded address, the trace view, the deployed ledger's seed and the agent's time limit;
  - the images and one `docker compose up` for the whole stack, with a development login per role;
  - the web app, the CI workflow with its smoke gate, and the Terraform stack with its bootstrap, deploy scripts and runbook, from three parallel sessions;
  - the RDS loader, rehearsed here against a PostgreSQL 17 whose master is no superuser (`results/deploy/rds_rehearsal.json`);
  - CI green on `phase-7` (`results/ci/phase7_green.json`), and the leaky change failed in its unit, database, integration and red-team suites (`results/ci/leaky_change.json`);
  - the live check the runbook names (`scripts/live_check.py`);
  - a fresh senior-engineer review of the phase (`docs/reviews/phase-7-review.md`), its code findings fixed test-first and the rest recorded (D309 to D313);
  - the web app restyled in the owner's design language, with bundled fonts (docs/DESIGN.md, D314 to D316);
  - the web checked end to end against the real stack, each role seeing its own columns (`results/web/e2e_roles.json`, D317);
  - the web's dashboard, built from the owner's approved mockup: a public overview and evaluation, whose figures come from `results/` through `scripts/web_summary.py`. Each answer has a chart, the policy's checks and a side panel from its trace, and each trace has a timeline (docs/DESIGN.md, D318 to D323);
  - the How it's built page, with its drawings, a link preview and a skip link on every page; the README's screenshots, taken from the mock; and a record of the test counts (`results/tests/counts.json`) (docs/DESIGN.md, D324 to D331);
  - a sweep of every page on the mock: an answer's trace now opens in a new tab, so the answer stays (D332), the 404 page has its own title and links, and the phone's architecture drawing has larger text;
  - on How it's built, why each part of the stack was chosen over the usual alternatives, and an opening line that names no audience (D333, D337);
  - a switch between the two climates, kept in a cookie and drawn by the server; the owner's damask on the ground and in the case; and a rubric colour beside the signals and gold (docs/DESIGN.md, D334 to D336);
  - the decisions, D224 to D337.
- **Merged** into `main` through [pull request #1](https://github.com/rydnj/claimlens/pull/1), with the owner's go-ahead on 2026-12-07, once its CI was green. `main` was fast-forwarded, as for the earlier phases, so the commits that `results/` cites keep their hashes.
- **Before the deploy (2026-12-09):** the runbook's sign-in is an IAM user with `aws login`, not IAM Identity Center, so the account never joins AWS Organizations and keeps its Free Tier credits (D338).
- **Left:** the smoke in CI, which runs on pull requests and on pushes to `main` once the GitHub secret is set; then the deploy, demo and destroy.

### Phase 8: README, video and defense

Done when the README tables come from `results/`, three real failures are documented, and the owner can explain each module without the code open.

## Known limits carried forward

These are recorded residual risks, not open bugs; POLICY.md section 12 has the full list.

- Both roles' views read the same stored rows in the same order, so one person holding both demo logins can line up the same unordered query across roles. Closing that takes per-role copies of the tables, about 1.3 GB more disk (`results/perf/per_role_copies.txt`, D110).
- The output filter cannot follow an identifier that a query re-encodes, for example by arithmetic or look-alike letters. The audit log records the query that did it.
- A date string the query builds at run time, such as `('to' || 'day')::date`, reads as the real date. This affects reproducibility only.
