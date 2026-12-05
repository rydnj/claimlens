# Phase 6: observability and cost

## Context

SPEC.md's done-when: "traces appear in Langfuse and caching and routing each have a measured before-and-after."

**The owner's scope choice (2026-12-04): the done-when only.**

- Langfuse's own views serve as the dashboard. Every trace is tagged with its role, model and outcome, so its tables and charts filter by them.
- Result-size control stays as built (the row count and the first 25 rows), unmeasured. It is recorded as left out at the owner's choice.

**What existed to build on:**

- **Tracing:** one OpenTelemetry trace per question (`agent/tracing.py`). It has spans for each graph node, model call (tokens, cost) and MCP tool call (the SQL), written to a local JSON lines file. A span never holds rows or the answer's text (POLICY.md).
- **Caching:** each role has one fixed prompt prefix, so OpenAI's prompt caching already applies. Phase 5's gpt-6-luna run had most of its input tokens cached.
- **The classify step** already labels every question easy or hard (`Route.difficulty`, `agent/schemas.py`). Until now nothing used the label.
- **Phase 3's plan set Phase 6 up:** $1.00 for it, gpt-6-luna as routing's classifier, gpt-6.1-terra as the strong model, and Phase 5's top-model run reused as routing's "before".

**Spend: at most $1.00, enforced by the ledger** (a `p6_` campaign cap, as Phase 5 had `p5_`). The estimate was about $0.25.

## 1. Langfuse in Docker Compose

- **The services:** Langfuse v4's web, worker, ClickHouse, Redis, MinIO and Langfuse's own Postgres join `docker-compose.yml`, as Langfuse's official compose file has them. Langfuse never uses the claims database.
- **Locked down:** images pinned by digest, like the others; only the web UI published, on `127.0.0.1:3000`; the databases not published; Langfuse's telemetry to its makers off.
- **Secrets:** `scripts/init_env.py` writes Langfuse's secrets to `.env` once, as random values that are never printed.
- **Headless setup:** it creates the organization, the project, its API keys and one local login, an `@claimlens.localhost` address with a random password, both in `.env` for the owner.
- **Memory:** Docker has 8 GB here, and Langfuse asks 16 GiB for production. A light local load fits beside the claims database, with memory limits on the larger containers.

## 2. Traces to Langfuse (tests first)

- **The exporter:** `tracer_provider` (`agent/tracing.py`) adds an OTLP/HTTP exporter beside the JSON lines file when Langfuse's settings are present. It sends Basic auth from the project keys and the `x-langfuse-ingestion-version: 4` header. New dependency: `opentelemetry-exporter-otlp-proto-http`. `python -m agent` and the harness both use it.
- **A new control: traces stay on this machine.** The exporter refuses any host but localhost, 127.0.0.1 or ::1, at startup. A trace is a copy of the data (POLICY.md), which gains a line saying so.
- **What Langfuse reads:**
  - On every trace: its name, the user (the token's subject), and tags for role, model and outcome. A span processor copies the trace-level attributes onto every span, since Langfuse filters on each span.
  - On the root span: the question as its input, withheld when it holds an SSN pattern, as before.
  - On spans: model calls are generations with `gen_ai.usage.cost`, and MCP calls are tools.
- **Nothing new leaves:** spans gain no rows and no answer text.
- **The check:** `python -m scripts.langfuse_check` reads the experiment runs' traces back through Langfuse's public API. It writes counts and span names only, to `results/observability/langfuse_check.json`, the evidence for "traces appear in Langfuse".

## 3. The two experiments

Each experiment compares two runs of the full agent on the 120 dev items, at the standard tier, one question at a time, on Phase 5's frozen prompts. One arm of each is reused from Phase 5, as Phase 3 planned.

| Experiment | Before | After |
| --- | --- | --- |
| Caching | **new:** `agent_uncached` on gpt-6-luna | **reused:** Phase 5's full agent on gpt-6-luna |
| Routing | **reused:** Phase 5's full agent on gpt-6.1-terra | **new:** `agent_routed` |

- **Uncached (harness-only):** a client wrapper puts a unique first line at the start of every call's fixed prefix, so the provider's cache can never match. Nothing else changes.
- **Routed:** classify runs on gpt-6-luna. Its own difficulty label then picks the model for plan and answer: hard goes to gpt-6.1-terra, easy stays on gpt-6-luna. There is no extra call and no prompt change, so the prompt version stays the frozen one. Clarify and decline end on gpt-6-luna. It is an `AgentServices` option, off unless a run turns it on; `python -m agent` serves as before. Each response's usage gains the models it used, so the run records how many questions went to the strong model.
- **The report:** `python -m evals experiments` writes `results/experiments/caching.json` and `routing.json`, and a generated README section. Each holds, per arm: accuracy with its Wilson interval; cost per question; the cached share of input tokens; p50 and p95 latency; for routing, the share of questions sent to the strong model.
- **It refuses a pair whose prompt versions differ,** or a run that is incomplete or unmeasured.
- **The gate:** a saving counts only if the after arm's accuracy is no more than 3 points below the before arm's, the rule Phase 5's best trade-off used. Otherwise the report and the CV quote no saving.
- **Caveat, stated in the report:** each reused arm ran hours before its new partner. Cost and accuracy compare well across that gap; latency less so. Both runs' dates are given.

## 4. Files

```text
docker-compose.yml, scripts/init_env.py, .env.example     Langfuse's services, secrets and settings
agent/config.py, agent/tracing.py                         Langfuse settings, the exporter and its local-only guard, attributes
agent/graph.py, agent/api.py                              routing by the classify step's difficulty; the models used, in usage
evals/systems.py, evals/measure.py                        agent_uncached and agent_routed; the p6_ campaign
evals/experiments.py, evals/__main__.py                   the two experiments' report
scripts/langfuse_check.py, scripts/render_readme.py       the read-back check; the README section
results/experiments/, results/observability/              outputs
docs/OBSERVABILITY.md, this plan, DECISIONS from D209, POLICY.md, ROADMAP, README
```

## 5. Tests first

| File | What it covers |
| --- | --- |
| `test_agent_tracing.py` | The exporter only when configured; local hosts only, others refused; the auth and version headers; trace attributes on every span; generation and tool types; still no rows or answer text |
| `test_agent_graph.py`, `test_agent_api.py` | Routing: hard sends plan and answer to the strong model; easy and clarify stay cheap; off by default; usage lists the models used |
| `test_evals_measure.py` | The `p6_` campaign cap holds apart from `p5_`; the experiments run on dev only; a held-out run sends no traces to Langfuse |
| `test_evals_systems.py`, `test_evals_experiments.py` | The uncached prefix differs on every call and only at its start; the arms and their pairing; versions must match; the gate; savings computed from the run files |
| `test_init_env.py`, `test_compose.py` | Langfuse's secrets are written once and never overwritten; the services' pins, ports, secrets and telemetry |
| `test_render_readme.py` | The experiments section comes from its files |
| `test_langfuse_check.py` | The read-back asks for no input, output or metadata, and writes counts only |

Every new control has a red and a green record in `results/tdd/`.

## 6. Order and verification

1. Build, tests first. All gates stay green: ruff, mypy strict, unit, db, integration and red team.
2. Start Langfuse, and send traces through the agent with the free oracle.
3. Run the uncached arm, then the routed arm, with every trace going to Langfuse.
4. Read the traces back. Generate the experiments' report and the README section.
5. Write the decisions, run the gates again, commit on a `phase-6-observability` branch, and ask the owner before merging and pushing.

## 7. What changed while building it

Each of these is a decision in DECISIONS.md.

- Langfuse's worker is not a dependency of its web container, so the documented start command names both (D209). The web container needed 1.5 GiB.
- Langfuse v4 has no `/api/public/traces` read endpoint; the read-back reads `/api/public/v2/observations` (D210).
- `.env` holds Langfuse's keys but not its address, so exporting is a choice made per command (D218).
- Two guards were added to the harness: the experiments run on the dev part only, and a held-out run never sends traces to Langfuse, whose API Claude's tools can read (D210, D216).
- The first oracle run stopped when Windows refused to rename a file a scanner had open for a moment. Renames are now tried again for two seconds (D219).
- In a routed run the `model:` tag names the configured model; each generation names the model its call used (D211).
- The new runs' scorer version differed from the freeze's, because one field that scores nothing was recorded inside the scorer. The models are now recorded beside it, and the report compares the two runs through an alias proven from the code (D221).
