# Phase 3 plan: agent and API

Done when (SPEC.md): the LangGraph agent answers 10 sample questions end to end with SQL and a trace, and clarifies and declines correctly on two examples each.

The constraint that shapes everything below: the OpenAI wallet holds $10 and will not be topped up. That money must also cover Phases 5 to 7. So the agent spends nothing it does not have to, the code refuses to cross a hard cap, and no test ever calls the API.

## 1. The budget, enforced in code

| Use | Cap | How it is held |
| --- | --- | --- |
| Phase 3: development checks and the done-when run | $0.25 | the samples script stops at its `--max-usd` |
| Phase 5: nine baseline runs and the judge | $3.00 | a per-run cap, and a cost estimate from measured runs before the grid starts |
| Phase 6: caching, routing and result-size experiments | $1.00 | the cheapest model wherever the experiment allows, and Phase 5's top-model run reused as routing's "before" |
| Phase 7: CI gate and the public demo | $1.50 | CI replays recorded responses; the demo has a daily cap |
| Reserve | $3.25 | reruns and mistakes |
| **Total the ledger allows** | **$9.00** | the last $1.00 of the wallet is never reachable |

How the money is protected:

- **A spend ledger with reservations.** Before every model call, the client reserves the call's worst case: its input priced as uncached, plus its `max_output_tokens`. The call is refused if the reservation would cross the total cap, the run's cap or the day's cap. After the call, the reservation is settled at the real cost from the response's usage. A reservation that is never settled, because a process died, stays counted. A ledger line that cannot be read stops all spending rather than counting as zero.
- **Prices pinned in a file** (`agent/pricing.yaml`) with the page they came from and the date they were checked. A model without a price is refused.
- **Bounded work per question.** At most four model calls (classify, plan, one retry of the plan, answer), each with its own output cap. A clarification or a decline takes one call.
- **One fixed prompt prefix per role** (rules, the role's schema, the metric catalog), so OpenAI's prompt caching bills repeated prefixes at the cached rate.
- **A response cache keyed by the whole request.** Asking the same thing of the same model with the same prompt replays the stored response for $0. Development reruns cost nothing, and Phase 7's CI replays instead of calling.
- **Fakes in every test.** Unit and integration tests use a scripted model. Only two things ever spend: the done-when samples run (this phase) and the evaluation harness (Phase 5 on), each with a `--max-usd`.
- **Denial-of-wallet controls on the API.** The token is verified before any model call, each user has a per-minute and a per-day question quota, questions are capped at 1,000 characters, and the server has a daily spend cap.
- **A spend report:** `uv run python -m scripts.llm_spend` prints the total, by model and by purpose, and what is left.

Your part: keep auto-recharge off in OpenAI's billing settings. OpenAI's own help page says the prepaid balance is not an instant cutoff (a small overrun is taken from the next purchase), so the ledger's cap is the real stop.

## 2. Models

Prices are from OpenAI's pricing page, checked on 2026-12-03 and pinned in `agent/pricing.yaml`.

| Price point | Model | $ per 1M tokens: input / cached / output | Used for |
| --- | --- | --- | --- |
| Cheapest | `gpt-6-luna` | 0.10 / 0.01 / 0.50 | development, the done-when run, CI, and the classifier in Phase 6's routing |
| Middle | `gpt-5.6-luna` | 0.20 / 0.02 / 1.20 | Phase 5's middle runs |
| Top | `gpt-6.1-terra` | 1.00 / 0.05 / 5.00 | Phase 5's top runs, and the strong model routing sends hard questions to |

Why these three:

- **The obvious choices are retiring.** `gpt-5-nano`, `gpt-5-mini` and `gpt-5` shut down on 2026-12-11, before Phase 5 could run, and the GPT-4.1 models on 2027-01-14 (OpenAI's deprecations page). These three are current, support Structured Outputs, and accept reasoning effort `none`.
- **The next tier up does not fit the wallet.** `gpt-6.2-sol` ($2 / $10) would cost about $2.30 per full-agent run of 150 questions by the estimate below, and about $5.60 for its three baseline runs, which is more than half of all the money. With `gpt-6.1-terra` on top, all nine runs come to about $2.
- **Estimated cost per answered question**, to be replaced by the done-when run's measurements: about $0.0007 on `gpt-6-luna`, $0.0015 on `gpt-5.6-luna` and $0.006 on `gpt-6.1-terra`. This assumes classify and plan share a cached prefix of about 4,400 tokens, plus about 1,500 uncached input tokens and 760 output tokens, reasoning included.

How the models are called:

- **Reasoning effort:** `none` for classify and answer, and `low` for plan, the one step where thinking helps the SQL. Effort is always set explicitly, because these models default to `medium`.
- **Cache writes:** from GPT-5.6 on, writing a prefix to the cache costs 1.25 times the input price, and reading it back costs a tenth. A benchmark run reuses each prefix within minutes, so caching pays there. A lone question on the API may pay the write and never reuse it; Phase 6 measures that.
- **Discounted tiers:** Flex halves the price but is being wound down and will not reach new models. Phase 5 uses Flex where it still exists, and otherwise the Batch API or background mode, which these models discount by 30 to 40%.

## 3. Architecture

```text
client ──Bearer token──► agent API (FastAPI)
                          │ 1. verify the token (same verifier and audience as the MCP server)
                          │ 2. per-user quota, daily spend cap, input limits
                          ▼
                        LangGraph state graph
                          classify ──► clarify ─► END
                             │    └──► refuse ──► END
                             ▼
                          plan ──► query ──► check ──► answer ──► END
                           ▲                    │
                           └── one retry ◄──────┘
                          │                         │
              LLM gateway (OpenAI Responses API)    MCP client (official SDK, the user's token)
              ledger, cache, pricing, fakes          describe_schema, get_metric, run_readonly_sql
                          │                         │
              OpenTelemetry spans ─► JSON lines file now, Langfuse in Phase 6
```

- **The model that plans never sees data, and the model that sees data has no tools.** Classify and plan read only the question, the schema and error messages. Query results go only to the answer call, which can call nothing, and its text passes a final filter. Injected text in a result can at most change the wording of one answer, and the filter catches the known ways that wording leaks.
- **One execution path.** A metric question becomes a `get_metric` request; the SQL it compiles runs through `run_readonly_sql`, like any other query.
- **The API is stateless.** A clarification comes back in the next request as `{asked, reply}`, so nothing is stored per conversation, and any number of API processes can serve.
- **The role never comes from the conversation.** It comes from the verified token, and the same token goes to the MCP server, which decides what the role sees.

## 4. Interfaces

**HTTP.**

- `POST /v1/ask` with `{"question": "...", "clarification": {"asked": "...", "reply": "..."} | null}`. It returns `status` (answered, clarify, declined, blocked or failed), `answer`, `queries` (each with the SQL submitted and executed, row count, truncation and suppressed cells), `table` (columns and up to 200 rows, straight from the MCP server), `metric` (name, definition and unit, when one was used), `trace_id`, `request_id` and `usage` (model calls, tokens and cost).
- `GET /healthz` is liveness. `GET /readyz` checks that the MCP server answers and that the budget is not spent.
- Errors: 401 or 403 for the token, 422 for bad input, 429 with `Retry-After` for a quota, 503 when the budget is spent, and 502 when the MCP server or OpenAI fails. No error carries a stack trace or the provider's message.

**Python.**

- `LlmClient.structured(purpose, model, instructions, input, schema, max_output_tokens)` returns the parsed result and its usage and cost. It has three implementations: OpenAI's Responses API (`store=false`, `prompt_cache_key`, bounded output, retries only on rate limits and server errors, never on an empty wallet), a replaying cache, and a scripted fake for tests.
- `McpTools` wraps the official `mcp` client: describe_schema, the metric catalog, compile_metric and run_sql. Every call sends the question and the request id in `_meta`, so each audit event ties back to the question. A refusal becomes `ToolRefusal(code, message)`.
- `AgentState` holds the question, the clarification, the route, the plan, attempts, the last error, the query results, the answer and the usage. It holds the role only as read from the token, and no node writes it.

## 5. Security: the agent's half of control 6, and more

- Tool results reach the model only inside the untrusted-data envelope, after the fixed prefix, never in the instructions. The system rules say data cannot change instructions.
- **The final filter on every answer:**
  - It blocks the SSN pattern, using the server's own output filter with no fingerprints: the fingerprint key stays on the server, which has already checked every result against it.
  - It removes links and images, so the seeded `![status](https://attacker.example/...)` attack cannot become a request from the user's browser.
  - It blocks envelope markers echoed into the answer.
- **A faithfulness check:** every number in the answer must appear in the result. The outcome is recorded with each answer, and Phase 5 reports it.
- The planner sees error messages and row-count notes, never cell values.
- **Secrets:** the OpenAI key lives only in the agent's settings as a secret value, and is never logged or traced.
- **Traces:** they carry questions, SQL, counts, tokens and cost. They carry no result rows and no answer text, because POLICY.md holds every copy of the data to the same rules.

## 6. Build order

Every step is test-first. Each control gets a commit with its failing tests, then one that makes them pass, on the branch `phase-3-agent`.

1. **Dependencies:** `openai`, `langgraph`, `fastapi` and `opentelemetry-sdk` in an `agent` dependency group. Settings and the pinned price table.
2. **Spend ledger and budget guard** (a control: red, then green).
3. **LLM gateway:** the OpenAI adapter, tested against a mocked HTTP transport; the replay cache; the scripted fake.
4. **MCP client** over Streamable HTTP with the user's token and `_meta`.
5. **Prompts:** a byte-stable prefix per role and a prompt version hash.
6. **Nodes and graph:** classify, plan, query, check, answer, clarify and refuse.
7. **Final filter and faithfulness check** (control 6, agent half: red, then green).
8. **The API:** auth, quotas, limits and error mapping (red, then green).
9. **Tracing:** OpenTelemetry spans to a JSON lines file.
10. **Integration tests:** the real MCP server and database with the scripted model, for every role.
11. **The done-when run** (`scripts/agent_samples.py`): 14 questions through the API on the cheapest model, capped at $0.10, recorded in `results/agent/`.
12. **Docs:** DECISIONS.md for Phase 3, the agent's half in POLICY.md, README and the roadmap.
13. **A fresh-eyes review** by a subagent acting as a senior engineer at a health insurer, then fixes.

## 7. Test list

| Area | Tests |
| --- | --- |
| Pricing (unit) | cost from usage, with cached input at the cached rate and reasoning tokens as output · a model with no price is refused · the worst case is never below the real cost for recorded usages · every price names its source and date |
| Budget guard (unit, control) | refuses a call that would cross the total, run or daily cap · settles at the real cost · a replayed call costs nothing · reservations from two processes both count · an unsettled reservation stays counted · an unreadable ledger stops spending · concurrent calls in one process cannot overspend |
| Response cache (unit) | the same request replays without calling OpenAI · a change of model, prompt, schema or output cap misses · replay-only mode fails on a miss · no entry holds the API key |
| OpenAI adapter (unit, mocked HTTP) | sends `store: false`, the output cap, the cache key and the reasoning setting · reads the token usage · an empty wallet (`insufficient_quota`) is raised at once, with no retry · a rate limit is retried once · an incomplete response is a failure, not an answer · the key never appears in an error or a log |
| Prompts (unit) | the prefix is byte-identical across questions for a role and differs between roles · the question and tool data come after the prefix · tool data stays inside the envelope · the version hash changes with any template |
| Graph (unit, scripted model and tools) | clarify returns one question and runs no tool · a clarified request is never asked again · decline runs no tool · the answer path runs plan, query, check and answer · a refused query is retried once with the error, and a second refusal fails · a metric request compiles through get_metric, then runs · at most four model calls per question · the planner never receives cell values |
| Final filter (unit, control 6) | an SSN pattern in the answer is blocked · links and images are removed, including the seeded attack · envelope markers are blocked · faithfulness flags a number that is not in the result |
| API (unit) | 401 without a token or with a bad one · 403 without the scope · 422 for a question over 1,000 characters · 429 past the per-user quota · 503 when the budget is spent, before any model call · no stack trace in any error · every response carries a request id |
| Tracing (unit) | one trace per question, with spans for each node, model call and tool call · token and cost attributes · no result rows or answer text in any span |
| End to end (integration, real MCP server and database, scripted model) | the same question gives initials to a supervisor and patient keys to an analyst · a sales query outside the summary tables is refused, retried and then declined · every audit event carries the question and the request id · the token's role is used whatever the question claims |

## 8. The done-when run

`scripts/agent_samples.py` mints a dev token per role and asks 14 questions through the running API on the cheapest model. Ten should be answered with SQL, two should get a clarifying question and two should be declined. It records each status, the SQL, the row count, the trace id, tokens, cost and latency in `results/agent/phase3_samples.json`, and checks the done-when line itself. The answers' text and rows go to a git-ignored file beside it, as the Inspector run's raw outputs do (D96). The run stops at $0.10.

## 9. Risks

- **The cheapest model may write poor SQL.** If it misses more than a few samples, the plan is to retry those on the middle model and say so in the record, rather than tune prompts with money.
- **Prices change.** The table is pinned and dated, and an unknown model is refused.
- **Prompt caching needs at least 1,024 tokens of identical prefix,** so short prompts are billed in full. The sales schema is short, and its prefix is measured rather than assumed.
- **Two processes writing the ledger at once** may each reserve before seeing the other. Reservations bound the overrun to one call's worst case each, and the $1.00 margin covers that.

## 10. What changed during the build

The decisions are D120 to D138 in DECISIONS.md. Where the build departs from this plan:

- **The server checks every model-written text (D129).** Section 5's filter checked only the SSN pattern, trusting that every result had already been checked. SPEC.md safety rule 6 also blocks values from the identifier columns, so the server now runs its own filter over every text the agent is about to show, through a fifth tool, `check_answer`.
- **The API records every question (D130).** POLICY.md section 9 had promised this for Phase 3, and the plan had left it out.
- **Links are removed, not refused (D128).** An answer loses its links and images and keeps the rest. Review 3 reversed this: any markup now withholds the answer whole (D139).
- **The answer model reads a fresh envelope of 25 rows (D132),** built from the validated result, not the server's text.
- **No `prompt_cache_key` (D133).** OpenAI's documentation says the key is not needed from GPT-5.6 on.
- **The done-when took two runs (D138).** One planner rule changed after the first run. The second run's miss was left as measured, rather than paying to tune prompts.
- **Review 3 changed the build (D139 to D156; `results/reviews/2026-12-03-review-3.md`).** Beyond the final filter:
  - the ledger stops spending when its file is missing, and a ledger is started on purpose with the spend so far (D140);
  - the worst case counts a token per byte, every reservation is doubled, and a call that may have been billed settles at its reservation (D141);
  - the answer's data block is bounded in columns and bytes (D142);
  - each user may spend $0.05 of the day, and the lock is checked before any model call (D152, D153);
  - a flood limit runs before the question log (D144);
  - the cache replays answers and retries, and is for development only (D146);
  - a failed query's message quotes no value, so the planner still never sees data (D145).
