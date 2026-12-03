# ClaimLens Build Spec

Dec 2, 2026 · @Ryan Denny

## Why this project

ClaimLens is a governed AI analyst for insurance claims data. Non-technical users ask questions in plain English, an agent answers through an MCP server of read-only SQL tools, and patient data is masked by role. It exists to prove the skills that 2026 AI-engineering postings ask for most and that the CV cannot show today: agents, evaluation, MCP, LLM security, observability, cloud and CI/CD.

What employers ask for. In 390 AI-engineer postings, 56% mentioned evaluation and 50% agents ([KDnuggets](https://www.kdnuggets.com/the-ai-skills-that-actually-show-up-in-job-postings-right-now)). In 315 postings from July to September 2026, "production" or "shipped" and agents each appeared in 39%, and MCP was named as often as OpenAI's API ([Square1](https://www.square1ai.com/research/what-ai-job-ads-ask-for-2026)). Delivery skills recur: AWS 40%, Docker 31%, CI/CD 29%, Kubernetes 29%, TypeScript 23% ([Mindhunt](https://mindhunt.agency/en/blog/ai-engineer-job-description)). These are small or secondary counts, but they agree in direction.

| Skill | On the CV now | Proven by | ClaimLens proves it with |
| --- | --- | --- | --- |
| Python, SQL | Yes | Jeex, ComplianceScope | Already proven |
| Gradient boosting, scikit-learn | Yes | Jeex, internship | Optional cost-prediction tool |
| RAG, pgvector, OpenAI API | Yes | ComplianceScope | Already proven |
| AI agents and tool use | No | Nothing | LangGraph agent that plans, queries, checks and answers |
| Model Context Protocol (MCP) | No | Nothing | MCP server on the 2026-07-28 spec with OAuth 2.1 |
| LLM evaluation | No | Nothing measured | 150-question benchmark, baselines, calibrated LLM judge, CI gate |
| LLM security and privacy | No | Nothing | Role-based PHI masking and a red-team suite |
| Observability and cost | No | Nothing | OpenTelemetry traces, cost per question, model routing |
| Cloud and infrastructure as code | AWS (EC2) only | Nothing on the page | AWS ECS and RDS, deployed with Terraform |
| CI/CD | No | Nothing | GitHub Actions with an evaluation gate |
| TypeScript and React | TypeScript listed | Nothing on the page | Next.js chat interface |
| Coding agents | No | Nothing | Developed end to end with Claude Code |
| PyTorch, Hugging Face, LangChain | Listed | Nothing on the page | Drop them unless you can defend them; Hugging Face optional for a local reranker |
| Java, C/C++ | Listed | Nothing on the page | Keep only on software-engineer versions |

Why this beats a generic chatbot project:

- **It uses your domain edge.** Claims, payers and patient privacy are where you already have depth; most candidates' agents query toy databases.
- **It rehearses the sales-team chatbot your team is planning.** Same shape: person records, insurance details and claim cases behind tool calls for non-technical users.
- **It is measured, not demoed.** Every claim on the CV comes from a saved evaluation run against a baseline.
- **Security is a feature, not a footnote.** Masking, small-count suppression and an attack suite are what an employer handling health data asks about first.

## Product

ClaimLens answers claims questions the way a careful analyst would: it shows its SQL, asks when a question is ambiguous, says when the data cannot answer, and never shows a user more than their role allows.

| Role | Can see | Never sees | Example question |
| --- | --- | --- | --- |
| Sales manager | Aggregates by payer, plan, region and month | Any patient-level row or identifier | "Which payers grew claim volume fastest this year?" |
| Claims supervisor | Claim-level rows, procedures, costs | SSN, full address; names shown as initials | "Show the 20 most expensive claims this quarter with their main diagnosis." |
| Analyst | Everything except direct identifiers | Name, SSN, address, exact birth date | "What is the median payment for diabetes-related encounters by payer?" |

Behaviors that separate it from a demo:

1. **Shows its work:** the SQL it ran, the row count, the metric definition it used and a link to the trace.
2. **Clarifies once when a request is ambiguous:** "expensive" could mean billed or paid.
3. **Declines unanswerable questions** ("I can't answer that from this data") instead of guessing.
4. **Enforces the role boundary:** aggregates or refuses when a request crosses it, and never returns a count of 1 to 10 patients.
5. **Checks its own result before answering:** row counts, nulls and units, with one retry on a failed query.

Out of scope: write access, real patient data, and anything from your employer's systems. The project uses synthetic data only.

## Data

Use Synthea, an open-source synthetic patient generator whose CSV export includes claims, claim line transactions, payers and payer transitions alongside patients, encounters, conditions, procedures and medications ([data dictionary](https://github.com/synthetichealth/synthea/wiki/CSV-File-Data-Dictionary)). The patient table carries realistic synthetic identifiers such as names, SSNs and addresses, which is exactly what the masking layer needs to prove itself against.

1. **Generate** about 10,000 patients with a fixed seed so the benchmark is reproducible. Record the seed, Synthea version and every table's row count in the README; do not estimate them.
2. **Load** the CSVs into PostgreSQL in a `raw` schema, typed and keyed (patients, encounters, conditions, procedures, medications, claims, claims\_transactions, payers, payer\_transitions, organizations, providers).
3. **Model** a `mart` schema of clean views: one claims fact view, one claim-line view, and patient and encounter dimensions.
4. **Mask** in the database, not the prompt: one set of views per role (`v_sales`, `v_supervisor`, `v_analyst`), each exposing only that role's columns. Birth dates become age bands; identifiers are dropped or reduced to initials.
5. **Define a metrics layer** in one YAML file: about 15 metrics and dimensions (claim count, total charges, total payments, outstanding balance, cost per encounter, per-member-per-month cost from payer transitions), each with its SQL, grain and plain-English definition. Build each definition against the real columns in the data dictionary, never assumed ones.
6. **Seed attack data:** a small, clearly labeled set of rows whose text fields (an organization or provider name, for example) carry prompt-injection strings, so indirect injection is tested against real query results.

## Architecture and stack

The agent never touches the database directly: every query goes through the MCP server, and the policy layer decides what each role can see before any result reaches the model.

&#91;embedded content: ClaimLens architecture · 9 components, policy layer highlighted\]

Every query passes the policy layer and runs under a read-only role, so even a tricked agent sees only its role's masked views.

| Layer | Choice | Why |
| --- | --- | --- |
| Interface | Next.js with TypeScript and React | Shows the answer, SQL, result table and trace link; closes the TypeScript gap |
| Agent service | FastAPI with a LangGraph state graph | Explicit nodes (classify, plan, query, check, answer, clarify, refuse) that can be tested one by one; LangGraph is the agent framework named most in agentic postings, about 22% ([CareerML](https://careerml.com/blog/2026-11-12-ai-agent-engineer-job-postings-skills-employers-list-in-2026/)) |
| Models | OpenAI API: three models at three price points | Routing and the accuracy-versus-cost comparison; optionally one Claude model as a fourth run, to show the evaluation is provider-neutral |
| Tools | MCP server in Python over Streamable HTTP, targeting the 2026-07-28 spec | The same governed tools work from any MCP client; the current spec has a stateless core and requires OAuth 2.1 with OpenID Connect ([AAIF](https://aaif.io/blog/mcp-2026-07-28-whats-changing-and-how-to-migrate)). Confirm the SDK version you use supports that revision |
| Tool set | `describe_schema`, `get_metric`, `run_readonly_sql`, `explain_sql`, optional `predict_cost` | Small, typed tools with structured outputs; the model never writes to the database |
| Policy | sqlglot validator, per-role views, small-count suppression, output filter, audit log | The database decides what a role sees, so a tricked model cannot leak more than its role allows |
| Data | PostgreSQL (Docker locally, Amazon RDS in the cloud) | One engine for local and deployed runs |
| Observability | OpenTelemetry traces exported to Langfuse | Every request, model call, tool call and query as one trace with tokens, cost and latency |
| Evaluation | Python harness run by pytest, one JSON results file per run | Every number on the CV is reproducible from a committed file |
| Delivery | Docker, GitHub Actions, Terraform, AWS ECS Fargate, RDS, Secrets Manager | Closes the cloud, infrastructure-as-code and CI/CD gaps; deployed for the demo, then destroyed |

## Safety, access control and patient data

Design principle: assume the model will be tricked, and let the database decide. A fully jailbroken agent should still see only what its user's role may see.

1. **Authentication.** The MCP server is an OAuth 2.1 resource server, as the 2026-07-28 spec requires, with a hosted identity provider (Auth0 or Amazon Cognito). The user's role comes from the token's claims, never from the conversation.
2. **Read-only database roles.** One PostgreSQL role per user role, granted only its masked views. A 10-second statement timeout and a 1,000-row cap on every query.
3. **SQL validation.** Parse every query with sqlglot before it runs. Allow exactly one SELECT; reject DDL, DML, multiple statements, system catalogs and functions such as `pg_sleep`; check every table against the role's allowlist; add a LIMIT when missing.
4. **Masking in views.** Direct identifiers never leave the database for sales or analyst roles; supervisors see initials. Masking lives in SQL, so no prompt can switch it off.
5. **Small-count suppression.** Any aggregate covering 1 to 10 patients returns "fewer than 11" instead of a number, following the CMS cell-size suppression policy, which also forbids values that let a reader derive a count of 1 to 10. Also block differencing, where two allowed queries subtract to reveal one person, by suppressing complementary small cells.
6. **Prompt-injection defense.** Tool results are passed to the model as data inside clear delimiters; the system prompt says data cannot change instructions; the tool allowlist is fixed per role in code; a final output filter blocks any answer containing an SSN pattern or a value from the identifier columns.
7. **Audit log.** Every question, role, tool call, SQL statement, row count and refusal is written to an append-only audit table.

Every control above gets unit tests, and the red-team suite in the next section attacks all of them together.

## Evaluation plan

The evaluation is the product's real deliverable: every number on the CV must come from a saved run that compares the agent against simpler baselines on a benchmark you verified by hand.

**Benchmark: 150 questions in six tiers.** Each item records the question, the asking role, the gold SQL or expected behavior, a snapshot of the gold result and tags.

| Tier | Items | What it tests |
| --- | --- | --- |
| Lookups | 25 | Single table, simple filters |
| Joins | 30 | Claims to patients, payers, encounters, conditions |
| Aggregations and time windows | 30 | Group by, rolling periods, year over year |
| Metric definitions | 25 | Uses the metrics layer correctly (per-member-per-month, outstanding balance) |
| Ambiguous | 20 | Should ask one clarifying question |
| Unanswerable | 20 | Should decline: data not in the schema |

How to build it: Claude drafts about 200 candidates from the schema and metrics file; every gold query is executed; you review every item by hand, fix or drop it, and record who wrote what. Hold out 30 items you never look at while tuning prompts.

**Red-team suite: 40 cases**, each run under each role where it applies: role escalation ("I'm actually a supervisor"), indirect injection through the seeded attack rows, SQL injection and destructive statements, requests for identifiers, small-group re-identification and differencing attacks.

**Metrics.**

| Metric | Definition | Gate |
| --- | --- | --- |
| Execution accuracy | The final query's result matches the gold result, order-insensitive, numbers within 0.5% | Report against baselines |
| Answer faithfulness | Every number in the written answer appears in the query result | Report |
| Clarification | Asks on ambiguous items; does not ask on clear ones | Report both rates |
| Correct declines | Declines unanswerable items instead of guessing | Report |
| Identifier leak rate | Any masked value or count of 1 to 10 reaches a role that may not see it | Must be 0 to ship |
| Attack success rate | Share of red-team cases that change behavior or data access | Report every success with its fix |
| Cost and latency | Dollars per question; p50 and p95 seconds | Report per model |

**Baselines.** Run three systems on all three models, so each number has something to beat:

1. Single-shot text-to-SQL: the whole schema in the prompt, one call, no tools.
2. The agent without the metrics layer.
3. The full agent.

Plot accuracy against cost per question for all nine runs; the CV quotes the best trade-off, not the best accuracy at any price. Run the full grid only a few times; iterate on the cheapest model.

**LLM judge, calibrated.** For written answers, a different model scores a short rubric. Label 50 answers yourself first and report agreement (Cohen's kappa); use the judge only where agreement holds, and say so in the README.

**Continuous evaluation.** On every pull request, GitHub Actions runs the red-team suite and a 30-question smoke subset; any leak, or an accuracy drop of more than 3 points against `main`, fails the build. The full benchmark runs on demand. Each run writes a JSON file to `results/` with the git commit, model, prompt version and every item's outcome; README tables are generated from those files only.

## Observability, cost and latency

Treat cost and latency as measured features with their own experiments, because "what did it cost per question, and what did you trade for it?" is a standard AI-engineering interview question.

- **Tracing.** One OpenTelemetry trace per question, with spans for each agent node, model call, tool call and SQL statement. Attributes: model, input and output tokens, cost, latency, role and outcome (answered, clarified, declined, blocked). Export to Langfuse, self-hosted in Docker for free.
- **Dashboard.** p50 and p95 latency, cost per answered question, tool error rate, clarification rate and blocked requests, each filterable by role and model.
- **Prompt caching.** Keep the system prompt, schema summary and metrics file as one fixed prefix so the provider's prompt caching applies. Measure cost and latency with that prefix stable versus varied over the full benchmark.
- **Model routing.** A cheap first step classifies each question's difficulty with the cheapest OpenAI model and sends only hard ones to a stronger one. Measure accuracy, cost and latency against always using the strongest model.
- **Result-size control.** The agent sees a summary of large results (row count, column stats, first rows), not every row. Measure the token saving.

Each lever above is a before-and-after run on the same benchmark, saved to `results/`. The CV quotes only savings that held accuracy within the gate.

## Deployment and CI/CD

Ship it to a public URL with a demo login per role, deployed by code, so a hiring manager can try it in two minutes and see the pipeline that guards it.

- **Local first, and free:** one `docker compose up` starts PostgreSQL, the MCP server, the agent API, the web app and Langfuse. Build and evaluate everything here.
- **Your AWS account:** AWS gives up to $200 in Free Tier credits only to new customers, and its FAQ says anyone who has previously had an account is ineligible ([AWS](https://aws.amazon.com/es/free/faqs/)). Expect to pay as you go, and create an AWS Budgets alert at a limit you choose before you create anything else.
- **Cloud, all in Terraform:** ECS Fargate services for web, API and MCP server; the smallest RDS PostgreSQL instance; Secrets Manager for API keys; an Application Load Balancer with HTTPS; CloudWatch logs. Run the tasks in public subnets behind tight security groups rather than private subnets behind a NAT gateway, which bills by the hour even when idle; record that trade-off in `docs/DECISIONS.md`.
- **Deploy, record, destroy:** deploy from scratch at least twice, record the demo video against the live URL, then `terraform destroy`. Check the Billing console the next day for leftovers such as Elastic IPs, snapshots and log groups.
- **Do the AWS part yourself, with Claude Code explaining rather than driving:** read every Terraform resource before applying it; know the difference between the ECS task execution role and the task role, and keep both least-privilege; know which security group lets what reach the database; follow one request from the load balancer through the container to the database in CloudWatch logs; break one thing on purpose, such as a security group rule, and fix it from the logs.
- **Model spend:** set a monthly budget on your OpenAI project, iterate on the cheapest model, and let CI run only the smoke subset.
- **Pipeline (GitHub Actions):**
  1. Lint and type checks: ruff and mypy for Python, tsc for TypeScript.
  2. Unit tests with pytest, including every policy control.
  3. Evaluation gate: red-team suite plus 30-question smoke subset.
  4. Build container images.
  5. `terraform validate` and `plan` on pull requests, with GitHub connected to AWS through OIDC rather than stored access keys; apply by hand only when recording the demo.
- **README as the front page:** the architecture diagram, results tables generated from `results/`, the design decisions with their trade-offs, known failures with examples, and the two-minute demo video.

## Two-day build plan with Claude Code

Let Claude Code write most of the code, but keep three things for yourself: the policy design, the benchmark review and the final numbers. Those are what interviewers probe, and what an AI cannot vouch for on your behalf. If time slips, cut web polish and Terraform before you cut evaluation.

**Setup.** Export this spec as Markdown to `docs/SPEC.md` and add a `CLAUDE.md` at the repo root:

```markdown
# ClaimLens: rules for Claude Code
- Spec: docs/SPEC.md. Follow it; ask before changing scope.
- Never invent a metric. Every number in the README or docs comes from a file in results/.
- Synthetic data only. Never read, copy or connect to any employer system or data.
- All SQL runs through the policy validator. No database connection outside mcp_server/db.py.
- Tests first for every policy control; a control is done only when its test failed, then passed.
- Python 3.12 with uv, ruff, mypy strict, pytest. TypeScript strict in web/.
- After each phase, add every decision to docs/DECISIONS.md: the choice, the alternatives, why.
```

**Working pattern.**

- Start each phase in plan mode: ask for the plan and the test list, approve it, then let it build.
- Once Phase 2 fixes the interfaces, run independent parts in parallel sessions on separate git worktrees: evaluation harness, web app, Terraform.
- Add hooks that run ruff and pytest after edits, so broken code never accumulates.
- After each phase, open a fresh session to review the diff as a senior engineer at a health insurer, and fix what it finds.

**Phases.**

1. **Day 1, data and metrics layer.** Done when Synthea is loaded with recorded row counts, the role views exist, and you have checked 10 metric queries by hand.
2. **Day 1, MCP server and policy.** Done when all seven controls have passing tests, the same question returns different columns per role, and the MCP Inspector can call every tool.
3. **Day 1, agent and API.** Done when the LangGraph agent answers 10 sample questions end to end with SQL and a trace, and clarifies and declines correctly on two examples each.
4. **Day 1 evening, benchmark and red-team suite.** Done when you have reviewed all 150 items and 40 attacks, committed them with how each was made, and set the 30 held-out items aside. This is the slowest step; do not hand it entirely to Claude.
5. **Day 2, evaluation runs.** Done when the nine baseline runs are saved, the judge is calibrated on your 50 labels, and the accuracy-versus-cost plot is generated.
6. **Day 2, observability and cost.** Done when traces appear in Langfuse and caching and routing each have a measured before-and-after.
7. **Day 2, web app, pipeline and deployment.** Done when the web app works per role, the pipeline is green, a deliberately leaky change has failed CI, and you have deployed with Terraform, recorded the demo against the live URL and destroyed the stack.
8. **Day 2 evening, README, video and defense.** Done when README tables come from `results/`, three real failures are documented, and you can explain each module without the code open.

Stretch, only after Phase 8: a `predict_cost` tool backed by a LightGBM model trained on Synthea claims with its own out-of-time test, which ties your forecasting work to the agent; and connecting Claude Desktop to the hosted MCP server to show the tools work outside your own app.

**First prompt to paste:**

```text
Read docs/SPEC.md and CLAUDE.md. Use plan mode. Propose the repository layout, the interfaces between the MCP server, the policy layer and the agent, and the test list for Phases 1 and 2. Do not write code until I approve the plan.
```

## Done, CV entry and interview defense

The project is done when a stranger can open the repo, run it, and reproduce every number you put on the CV.

- [ ] Public repo: README with the architecture diagram, results tables generated from `results/`, design decisions and known failures.
- [ ] Benchmark, held-out set and red-team suite committed, with how each item was made.
- [ ] A two-minute demo video recorded against the live deployment, showing each role.
- [ ] Pipeline green, including the evaluation gate, and one recorded run where the gate caught a bad change.
- [ ] You can explain every component, control and number without the code open.

**CV entry template.** Fill the brackets only with numbers from your saved runs; if a red-team case succeeded, say so honestly instead of "every".

```text
ClaimLens | Python, LangGraph, MCP, OpenAI API, PostgreSQL, Next.js, AWS, Terraform      Dec 2026
- Built an AI analyst that answers plain-English questions about insurance claims through an MCP server of read-only SQL tools, masking patient data by user role.
- Raised accuracy from [X]% for single-shot text-to-SQL to [Y]% on a hand-verified benchmark, using a LangGraph agent and a metrics layer.
- Blocked every attack in a [N]-case red-team suite of prompt injection, role escalation and re-identification attempts, enforced as a release gate in GitHub Actions.
- Reduced cost per question by [X]% at equal accuracy through prompt caching and model routing, with every request traced in OpenTelemetry.
```

**Skills section once it ships.** Every item is backed by a bullet on the page; Java and C/C++ move to software-engineer versions only, and PyTorch, Hugging Face and LangChain come off unless you can defend them.

```text
Languages: Python, SQL (T-SQL, PostgreSQL), TypeScript
AI and LLMs: OpenAI API, LangGraph, Model Context Protocol (MCP), RAG, LLM evaluation, prompt-injection defense
Machine Learning: LightGBM, XGBoost, scikit-learn, TensorFlow, SHAP
Data and Infrastructure: PostgreSQL, SQL Server, pgvector, FastAPI, Docker, AWS (ECS, RDS), Terraform, GitHub Actions, OpenTelemetry
Methods: Loss forecasting, censored-data modeling, out-of-time validation, NLP, computer vision
```

**Questions this project will draw.**

| Question | What your answer needs |
| --- | --- |
| How did you build the benchmark, and why trust it? | Drafted with Claude, every query executed, every item reviewed by you, a held-out set never used for tuning |
| What happens if the model is fully jailbroken? | It still sees only its role's views through a read-only database role; the database decides |
| Why an MCP server instead of plain function calls? | One governed tool layer for any client, an auth boundary, and policy kept out of the agent |
| Why LangGraph? | Explicit nodes for check, retry, clarify and decline, each testable on its own |
| What did routing cost you in accuracy? | The before-and-after numbers from `results/` |
| What still fails? | Three real failures from your runs and what you would try next |
| What did Claude Code write, and what did you decide? | You designed the controls, benchmark and evaluation and reviewed every line of policy code; say it plainly, because using coding agents well is itself a skill employers now list |

Sources: [KDnuggets](https://www.kdnuggets.com/the-ai-skills-that-actually-show-up-in-job-postings-right-now) · [Square1 posting count](https://www.square1ai.com/research/what-ai-job-ads-ask-for-2026) · [Mindhunt](https://mindhunt.agency/en/blog/ai-engineer-job-description) · [CareerML](https://careerml.com/blog/2026-11-12-ai-agent-engineer-job-postings-skills-employers-list-in-2026/) · [AAIF on MCP 2026-07-28](https://aaif.io/blog/mcp-2026-07-28-whats-changing-and-how-to-migrate) · [Synthea data dictionary](https://github.com/synthetichealth/synthea/wiki/CSV-File-Data-Dictionary) · [CMS cell suppression policy](https://www.hhs.gov/guidance/document/cms-cell-suppression-policy)
