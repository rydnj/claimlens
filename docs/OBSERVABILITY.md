# Observability and cost

Phase 6 sends every question's trace to a self-hosted Langfuse, and measures two cost levers, prompt caching and routing by difficulty, each with a before-and-after run (SPEC.md; [plans/phase-6.md](plans/phase-6.md); decisions from D209). The results are in the README's "Observability and cost" section, generated from `results/experiments/` and `results/observability/`.

## 1. What a trace holds

One OpenTelemetry trace per question, started by the agent API (`agent/api.py`, `agent/tracing.py`):

| Span | What it carries |
| --- | --- |
| `agent.ask`, the root | The role, the subject, the request id, whether it answers a clarification, the steps taken, the difficulty label, the status, the call count and the count of unsupported numbers. The question is the span's input, replaced whole when it holds an SSN pattern; its output is the status alone. |
| `agent.node.<name>` | One per graph node: classify, plan, query, check, answer, clarify, refuse. |
| `llm.call` | The purpose, the model, the effort, the input, cached, output and reasoning tokens, the cost, the latency, whether the response cache answered it, and the prompt version. |
| `mcp.tool` | The tool's name, the SQL submitted and executed, the row count, whether the result was cut, suppressed cells, a refusal's code and the audit id. |

A span never holds a result row or an answer's text: an answer check's span holds the text's length only (POLICY.md section 11).

## 2. Where traces go

- **Always:** a JSON lines file in a folder only the owner can open (`CL_TRACE_PATH`, D136).
- **When `CL_LANGFUSE_HOST` is set:** also a Langfuse on this machine, over OTLP/HTTP with the project's keys (D210, D218). The exporter refuses any host but `localhost`, `127.0.0.1` or `::1` when it starts, so a trace, which is a copy of the data, never leaves the machine. A held-out evaluation run never sends traces to Langfuse, whatever the setting (D210).

What Langfuse reads (D211):

- **On every span:** the trace's name, its user (the token's subject) and tags for the role (`role:analyst`), the configured model (`model:gpt-6-luna`) and, on the root, the outcome (`outcome:answered`). A span processor copies them onto every span, since Langfuse filters each observation on its own attributes. In a routed run the model tag names the configured model; each generation names the model its call used.
- **Model calls are generations**, with their model, token counts (input, cached input, output, reasoning) and cost, so Langfuse's cost views need no price table of their own.
- **MCP calls are tools.**

## 3. Running Langfuse

```powershell
uv run python -m scripts.init_env
docker compose up -d langfuse-web langfuse-worker
```

- **The services:** Langfuse v4's web and worker, its own Postgres, ClickHouse, Redis and MinIO, as Langfuse's own compose file has them (D209). None of them uses the claims database. Every image is pinned by digest, and only the web UI is published, on `127.0.0.1:3000`. Langfuse's telemetry to its makers is off.
- **Secrets:** `scripts/init_env.py` writes every Langfuse password, key and salt to `.env` once, as random values.
- **Headless setup:** on first start Langfuse creates the organization, the project, its API keys and one login. The login's address is `LANGFUSE_INIT_USER_EMAIL` and its password `LANGFUSE_INIT_USER_PASSWORD`, both in `.env`. Sign-up is off.
- **Sending traces:** set `CL_LANGFUSE_HOST=http://localhost:3000` for `python -m agent` or `python -m evals measure`. `.env` holds the keys but not the address, so nothing is exported unless asked (D218).
- **Memory:** the web container is capped at 1.5 GiB, the worker at 1 GiB and ClickHouse at 2 GiB. The stack ran beside the claims database in Docker's 8 GB here.

## 4. Langfuse as the dashboard

At the owner's choice, Langfuse's own views are the dashboard (D212):

- **Traces:** filter by the tags (`role:`, `model:`, `outcome:`), by user or by name. Each trace shows its spans as a tree, with every model call's tokens, cost and latency.
- **Generations:** cost, tokens and latency by model and over time.
- **Users:** each subject's questions and spend.

## 5. The two experiments

Each experiment runs the full agent on the 120 dev items, at the standard tier, one question at a time, on Phase 5's frozen prompts. One arm of each is a Phase 5 run, as Phase 3's plan said (D215).

| Experiment | Before | After |
| --- | --- | --- |
| Caching | `agent_uncached` on gpt-6-luna: every call's instructions start with a line of their own, so the provider's prompt cache never matches | Phase 5's full agent on gpt-6-luna, `p5_dev_agent_gpt-6-luna` |
| Routing | Phase 5's full agent on gpt-6.1-terra, `p5_dev_agent_gpt-6.1-terra` | `agent_routed`: classify on gpt-6-luna, then plan and answer the questions it labels hard with gpt-6.1-terra, the rest with gpt-6-luna |

- **Routing** reads the classify step's own difficulty label, which it wrote from Phase 3 on and nothing used. There is no extra call and no prompt change (D214). It is an `AgentServices` option that only the harness turns on; `python -m agent` serves one model for every call.
- **The gate:** a saving counts only when the after arm's benchmark accuracy is at most 3 points below the before arm's, the rule Phase 5's best trade-off used. It was fixed before the runs (D217).
- **The report** (`python -m evals experiments`, `evals/experiments.py`) refuses a pair unless both runs are complete, measured, on the whole dev part at the standard tier, one at a time, from a clean tree, with the same prompts, scorer and items. Two scorer versions proven to score alike count as the same (D221). It writes `results/experiments/caching.json` and `routing.json`: each arm's accuracy with its Wilson interval, cost per question, cached share of input tokens, p50 and p95 latency and, for routing, the questions sent to the strong model.
- **Spend:** the experiments' run ids start with `p6_`, and the ledger holds them to a $1.00 campaign cap of their own (D216). They run on the dev part only.
- **Caveat:** each Phase 5 arm ran earlier than its new partner, without Langfuse running. Cost and accuracy compare well across that gap; latency less so.

To run them again:

```powershell
$env:CL_LANGFUSE_HOST = "http://localhost:3000"
uv run python -m evals measure --system agent_uncached --model gpt-6-luna --part dev --max-usd 0.30
uv run python -m evals measure --system agent_routed --model gpt-6.1-terra --part dev --max-usd 0.60
uv run python -m evals experiments
uv run python -m scripts.langfuse_check
uv run python -m scripts.render_readme
```

## 6. The read-back check

`python -m scripts.langfuse_check` reads both new runs' traces back through Langfuse's public API (`/api/public/v2/observations`) and writes `results/observability/langfuse_check.json`, the evidence that traces appear in Langfuse. For each run it counts the questions traced, the traces, the observations by name and type, the tags and the models. It sets Langfuse's token and cost totals beside the run file's. It writes counts and names only, and never asks for Langfuse's `io` or `metadata` field groups, which hold span inputs, outputs and attributes such as the SQL (D210).

## 7. Left out

- **Measuring result-size control,** at the owner's choice (D213). It stays as built: the server returns at most 1,000 rows, and the answer step sees the first 25.
- **A dashboard of our own,** at the owner's choice (D212).
