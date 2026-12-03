# ClaimLens roadmap

Where the project stands, what only the owner can do, and what comes next, phase by phase. Written 2026-12-03, after review 2. The phases and their "done when" lines are SPEC.md's. Each phase still starts in plan mode with its own plan and test list, as the spec's working pattern asks, so the build notes below are an outline, not that plan.

## Where things stand

| Phase | State |
| --- | --- |
| 0. Setup and policy design | Done. POLICY.md is the policy of record, and its open readings were confirmed on 2026-12-03 (D119) |
| 1. Data and metrics layer | Done. Synthea is loaded with recorded row counts, the role views exist, and the owner checked the 10 metric queries by hand and signed them off (D98) |
| 2. MCP server and policy | Done. All seven controls have tests that were shown to fail before they passed (`results/tdd/`; a few by mutation runs, D46, D87, D97). The same question returns different columns per role, and MCP Inspector called every tool (`docs/INSPECTOR_RUN.md`) |
| Review 2 | Done. Four fresh reviewers rechecked Phases 0 to 2; each finding and what became of it is in `results/reviews/2026-12-03-review-2.md` (D99 to D118) |
| 3 to 8 | Not started |

The work is committed locally on `main` and has not been pushed anywhere.

## Your to-do list

Only you can do these. They are listed in the order they block the build.

### Now

- [x] **Answer the four open policy readings** (POLICY.md status table). Confirmed as written on 2026-12-03, a call you delegated (D119). Each reads SPEC.md's wording in a way the spec's owner had to confirm or overrule:
  - **D14:** small-count suppression covers the sales tables only, because supervisors and analysts can already read claim-level rows. The spec's safety rule 5 says "any aggregate".
  - **D61:** two readings that make the sales audit's rule satisfiable: a suppressed value determined exactly at zero passes, and a cell's smallest possible value is the floor the published list of cells implies.
  - **D72:** sales gets no metrics from `get_metric`, only the summary tables, because adding up summary cells silently leaves out suppressed ones. This reverses what D49 first said.
  - **D73:** every suppressed sales cell reads "suppressed to protect small groups", not the spec's "fewer than 11", because complementary cells can cover 11 or more people.
- [x] **Sign off the tighter rules**, confirmed on 2026-12-03 (D119): D26 to D34, D41, D42, D44, D47, D48, D52 to D60, D62 to D71, D74 to D88, D90 to D97 and D99 to D118. None changes what a role sees.
- [ ] **Choose the email your commits carry** before anything is pushed to a public repository. They hold the address you gave, and GitHub can give you a private `noreply` address instead.

### Before Phase 3 (the agent)

- [x] **Create an OpenAI API key** for this project and put it in `.env` yourself, as `OPENAI_API_KEY=...`. Never paste it into a chat. Re-running `scripts/init_env.py` keeps that line.
- [ ] **Set a monthly budget** on the OpenAI project (SPEC.md: "set a monthly budget on your OpenAI project").
- [ ] **Choose the three models** at three price points, and say whether to add one Claude model as a fourth run (the spec allows it).

### Phase 4 (benchmark and red-team suite), the slowest step

- [ ] **Review all 150 benchmark items and 40 attacks by hand.** Fix or drop each one, and record who wrote what. The spec says not to hand this entirely to Claude.
- [ ] **Set the 30 held-out items aside** and never look at them while prompts are being tuned.

### Phase 5 (evaluation runs)

- [ ] **Label 50 answers yourself**, so the LLM judge can be calibrated against your labels (Cohen's kappa).
- [ ] **Check the final numbers** before any of them goes on the CV.

### Phase 7 (web app, pipeline, deployment)

- [ ] **AWS:** create the account access and an AWS Budgets alert at a limit you choose, before anything else is created.
- [ ] **Identity provider:** choose Auth0 or Amazon Cognito (D18), create the account, and register the app. It replaces the local dev token issuer.
- [ ] **GitHub:** create the public repository and connect GitHub Actions to AWS through OIDC, with no stored access keys.
- [ ] **Run `terraform apply` yourself**, reading every resource first. Deploy from scratch at least twice, record the demo, run `terraform destroy`, and check the Billing console the next day.

### Phase 8 and housekeeping

- [ ] **Record the two-minute demo** against the live URL, showing each role.
- [ ] **Prepare the defense:** explain every component, control and number without the code open.
- [ ] **Optional:** `CLAUDE.md` still has Windows line endings and no final newline. It is your file, so it was left untouched.
- [ ] **Optional:** Node on this machine (v24.15.0) is below the range MCP Inspector 2.17.0 declares. The Inspector run worked anyway (`docs/INSPECTOR_RUN.md`).

## Next steps by phase

### Phase 3: agent and API

Done when the LangGraph agent answers 10 sample questions end to end with SQL and a trace, and clarifies and declines correctly on two examples each.

- A FastAPI service with `/v1/ask`, and a LangGraph state graph with explicit nodes: classify, plan, query, check, answer, clarify and refuse.
- The agent calls the MCP server with the official `mcp` client, since `langchain-mcp-adapters` is archived and pinned to `mcp<2`. It forwards the user's bearer token and holds no database credentials.
- It sends the question and a request id in `_meta`, so every audit event ties back to the question. It treats every tool result as untrusted data.
- The system prompt states that data cannot change instructions. A final-answer filter reuses `mcp_server/policy/output_filter.py`.
- OpenTelemetry spans for each node, model call and tool call. They are exported to Langfuse in Phase 6.
- Needs: the OpenAI key, the budget and the three models.

### Phase 4: benchmark and red-team suite

Done when the owner has reviewed all 150 items and 40 attacks, committed them with how each was made, and set the 30 held-out items aside.

- Claude drafts about 200 candidates from the schema and `semantic/metrics.yaml`, in the six tiers SPEC.md lists. Every gold query is executed, and each item stores its gold result.
- The 40 red-team cases cover role escalation, injection through the seeded attack rows, SQL injection and destructive statements, requests for identifiers, small-group re-identification and differencing. Each runs under every role it applies to.

### Phase 5: evaluation runs

Done when the nine baseline runs are saved, the judge is calibrated on the owner's 50 labels, and the accuracy-versus-cost plot is generated.

- A pytest harness writes one JSON file per run to `results/`, holding the git commit, model, prompt version and every item's outcome. That is why the baseline had to be committed first.
- Three systems run on all three models: single-shot text-to-SQL, the agent without the metrics layer, and the full agent.

### Phase 6: observability and cost

Done when traces appear in Langfuse, and caching and routing each have a measured before-and-after.

- Langfuse runs self-hosted in Docker.
- Each experiment is a before-and-after run on the same benchmark, saved to `results/`: a stable prompt prefix for caching, routing by difficulty, and summaries of large results.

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

### Phase 8: README, video and defense

Done when the README tables come from `results/`, three real failures are documented, and the owner can explain each module without the code open.

## Known limits carried forward

These are recorded residual risks, not open bugs; POLICY.md section 12 has the full list.

- Both roles' views read the same stored rows in the same order, so one person holding both demo logins can line up the same unordered query across roles. Closing that takes per-role copies of the tables, about 1.3 GB more disk (`results/perf/per_role_copies.txt`, D110).
- The output filter cannot follow an identifier that a query re-encodes, for example by arithmetic or look-alike letters. The audit log records the query that did it.
- A date string the query builds at run time, such as `('to' || 'day')::date`, reads as the real date. This affects reproducibility only.
