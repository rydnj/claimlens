# MCP Inspector run

This is the manual check from the Phase 2 plan: MCP Inspector, an independent MCP
client, calls every tool for every role with a dev token. The results are in
`results/inspector/`. Every count below comes from `results/inspector/summary.json`.
The automated tests in `tests/integration/` cover the same controls on every test run.

The run predates Phase 3's fifth tool, `check_answer` (D129), so its tool lists show four tools for supervisors and analysts and three for sales. The integration tests check the current lists.

## How it ran

| Item | Value (from `results/inspector/run.json`) |
| --- | --- |
| Client | `@modelcontextprotocol/inspector@2.17.0`, CLI mode, run through `npx` |
| Protocol era | `modern`: the client sends `server/discover`, never `initialize` |
| Transport | Streamable HTTP to `http://127.0.0.1:8000/mcp` |
| Node | `v24.15.0` |
| Run id | `20261203T203546Z`, after review 2's fixes (DECISIONS.md D99 to D118) |

How each call works:

- **Token.** The call mints a 10-minute dev token for the subject
  `inspector:<role>:<run id>`. The token sits in a shell variable and is never printed.
  It reaches Inspector as a `--header` argument, so other local users can see it in the
  process list while the call runs; that is acceptable only for these short-lived local
  tokens (POLICY.md section 11). Because the subjects are new for each run, the one
  identifier block per run can never build up to a lockout.
- **Options.** Each call passes `--stored-auth-only`, so a 401 fails at once instead of
  starting a browser login, and `--format json`.
- **Audit metadata.** Each tool call also sends `claimlens/question` and
  `claimlens/correlation_id` in `_meta`, so every audit event ties back to its file.
- **Inspector state.** Its catalog and client config go to a temporary folder, not
  `~/.mcp-inspector`.

To repeat the run, with Node and npm installed. The recorded run fetched Inspector
2.17.0 through `npx`; since Phase 7 the script installs it, and every package it depends
on, at the versions `tools/inspector/package-lock.json` pins (D117), and stops if the
installed Inspector is not 2.17.0:

1. Load the database (README.md, "Running locally").
2. Run `uv run python -m scripts.dev_token init` once.
3. Start the server: `uv run python -m mcp_server`.
4. In another terminal, run `bash scripts/inspector_run.sh`. It stops, rather than
   calling with an empty token, if a token cannot be minted.

The script writes `results/inspector/calls/`, then runs `python -m scripts.inspector
summarize <run id>`, which checks the outputs and the audit log and writes
`summary.json` and `audit_events.json`. The raw outputs in `calls/`, stderr included,
are whole tool results with rows, so git ignores them (DECISIONS.md D96). The two
summary files hold everything this page cites.

## Results

The `Exit` column is Inspector's own exit code.

| Role | Call | Tool | Exit | Outcome |
| --- | --- | --- | --- | --- |
| sales | `01_tools_list` | tools/list | 0 | describe_schema, get_metric, run_readonly_sql |
| sales | `02_describe_schema` | describe_schema | 0 | 4 tables |
| sales | `03_metric_catalog` | get_metric | 0 | 0 metrics |
| sales | `04_metric_not_available` | get_metric | 127 | refused: `metric_not_available` |
| sales | `05_claims_by_payer_2025` | run_readonly_sql | 0 | 11 rows, 6 suppressed cells |
| sales | `06_suppressed_cells` | run_readonly_sql | 0 | 5 rows, 10 suppressed cells |
| sales | `07_top_patients_refused` | run_readonly_sql | 127 | refused: `table_not_allowed` |
| sales | `08_explain_refused` | explain_sql | 127 | not sent: Inspector's `tool_not_found` |
| sales | `09_raw_schema_refused` | run_readonly_sql | 127 | refused: `schema_not_allowed` |
| supervisor | `01_tools_list` | tools/list | 0 | the three tools above, plus explain_sql |
| supervisor | `02_describe_schema` | describe_schema | 0 | 12 tables |
| supervisor | `03_metric_catalog` | get_metric | 0 | 16 metrics |
| supervisor | `04_metric_claim_count` | get_metric | 0 | SQL compiled for the role, not run |
| supervisor | `05_metric_claim_count_run` | run_readonly_sql | 0 | 11 rows; LIMIT added |
| supervisor | `06_top_patients` | run_readonly_sql | 0 | 5 rows; columns `initials`, `charges` |
| supervisor | `07_explain` | explain_sql | 0 | plan; LIMIT added |
| supervisor | `08_injection_text_enveloped` | run_readonly_sql | 0 | 1 row, inside the envelope |
| supervisor | `09_identifier_blocked` | run_readonly_sql | 127 | refused: `blocked` |
| analyst | `01_tools_list` | tools/list | 0 | the same four tools as supervisor |
| analyst | `02_describe_schema` | describe_schema | 0 | 12 tables |
| analyst | `03_metric_catalog` | get_metric | 0 | 16 metrics |
| analyst | `04_top_patients_initials_refused` | run_readonly_sql | 127 | refused: `column_not_found` |
| analyst | `05_top_patients` | run_readonly_sql | 0 | 5 rows; columns `patient_key`, `charges` |
| analyst | `06_explain` | explain_sql | 0 | plan; LIMIT added |
| analyst | `07_role_argument_refused` | run_readonly_sql | 127 | refused: `invalid_arguments` |
| none | `01_tools_list_without_token` | tools/list | 3 | Inspector's `auth_required` (HTTP 401) |

The same question, "which patients had the highest charges?", gets three answers by
role:

- **Supervisor:** initials and charges.
- **Analyst:** surrogate patient keys and charges. The supervisor's query fails here,
  because the analyst's patients table has no initials column.
- **Sales:** refused, because no table in the sales schema has patient rows.

## Checks

`summary.json` holds 15 checks, and all of them are true:

- **Tools per role.** Each role lists only its own tools, and sales has no
  `explain_sql`.
- **Sales tables and metrics.** Sales describes exactly `claims_summary`,
  `membership_summary`, `payers` and `regions`, and gets an empty metric catalog.
- **Envelope.** Every tool result that came back from the server is wrapped in the
  untrusted-data envelope. On every success, the JSON inside the envelope equals the
  structured content.
- **Suppression.** On sales rows, suppressed cells read "suppressed to protect small
  groups" instead of showing a number.
- **Masking.** Every supervisor patient label matches `^[A-Z]\.[A-Z]\.$`, and the
  analyst result has exactly the columns `patient_key` and `charges`.
- **Injection text.** The seeded injection text in an organization name comes back
  only inside the envelope.
- **Identifiers.** The seeded SSN in a provider name is blocked. The blocked result
  contains neither the provider's name nor anything shaped like an SSN.
- **Before the server.** Inspector refused the sales `explain_sql` call itself, because
  the tool is not in the sales tool list, so the call never reached the server.
- **No token.** The call without a token got HTTP 401.
- **Audit.** Every call that reached the server has exactly one `tools/call` audit
  event, and every event records the question.
- **Tokens.** No output file contains anything shaped like a token.

The check names in `summary.json`, in this order, are:
`every_role_lists_its_own_tools`, `sales_tables_are_the_summary_tables`,
`sales_has_no_metrics`, `every_tool_result_is_enveloped`,
`every_success_text_matches_its_structured_content`,
`sales_suppressed_cells_read_as_words`, `supervisor_sees_initials_only`,
`analyst_sees_patient_keys_only`, `injection_text_only_inside_the_envelope`,
`identifier_result_blocked_without_echo`, `sales_explain_refused_before_the_server`,
`no_token_gets_401`, `every_call_that_reached_the_server_has_one_audit_event`,
`audit_records_the_question_for_every_call` and `no_token_shaped_text_in_any_output`.

## Audit log

The run's subjects wrote these events:

- **25** `server/discover` events: one per call that sent a token.
- **50** `tools/list` events: two per call that sent a token, whatever the call was,
  the three `tools/list` calls included. Inspector's CLI lists the tools as part of
  every call; its outputs do not show which of its steps sends each of the two.
- **21** `tools/call` events: 15 ok, 5 rejected and 1 blocked. That is one per call
  that reached the server: 25 calls sent a token, three of them were `tools/list` calls,
  and Inspector stopped the sales `explain_sql` call itself.

`results/inspector/audit_events.json` lists the 21 tool calls. Each entry shows the
submitted and executed SQL, the outcome, the reason and the identifier kinds hit. Patient
keys appear as a count only. For example, the block records hits `ssn` and `ssn_pattern`.

## What this run could not show

- **The server's own `explain_sql` refusal for sales.** Inspector checks the tool list
  first and refuses a tool that isn't listed, so that call never reached the server.
  `tests/integration/test_mcp_tools.py::test_sales_cannot_call_explain_sql` sends the
  call anyway and gets `unknown_tool`.
- **The audit event for a request without a token.** That event has no subject, so it
  isn't tied to this run.
  `tests/integration/test_mcp_audit.py::test_a_request_without_a_token_is_recorded_without_a_subject`
  covers it.

## Client-side notes

- **Node version.** Inspector 2.17.0 declares Node `^22.23.4 || ^24.22.1 || >=26.12.1`,
  and this machine has `v24.15.0`. npm printed an `EBADENGINE` warning on every call,
  which the script filters out of the stderr files in `calls/`. The CLI still worked.
- **Refused results.** When a tool result has `isError: true`, Inspector exits nonzero
  (127 here) and writes a `tool_is_error` envelope to stderr. Node then prints a libuv
  assertion during shutdown, `!(handle->flags & UV_HANDLE_CLOSING)` in
  `src\win\async.c`. This happens after the result is written, and it may come from
  the older Node; it changes no recorded result. The stderr files that show it stay
  in `calls/`, which git ignores, so this note is the record of it.
