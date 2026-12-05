#!/usr/bin/env bash
# Record an MCP Inspector run against the local ClaimLens server (docs/INSPECTOR_RUN.md).
#
# Needs Node with npm, the database loaded, `uv run python -m scripts.dev_token init` done
# once, and the server running (`uv run python -m mcp_server` serves
# http://127.0.0.1:8000/mcp). The script stops if a token cannot be minted. Each call mints a
# 10-minute dev token into a variable, never printed, for a subject unique to this run
# (inspector:<role>:<run id>), so identifier hits from repeated runs never add up to a
# lockout. Inspector's CLI writes each result to results/inspector/calls/<role>_<label>.json
# and its stderr beside it; then `python -m scripts.inspector summarize` checks the run
# against the audit log and writes results/inspector/summary.json.
#
#   bash scripts/inspector_run.sh
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
PY="$ROOT/.venv/Scripts/python.exe"
[ -x "$PY" ] || PY="$ROOT/.venv/bin/python"
INSPECTOR="@modelcontextprotocol/inspector@2.17.0"
# The Inspector and each of its dependencies at the versions tools/inspector's lockfile
# pins (D117), installed without running any package's scripts.
TOOLS="$ROOT/tools/inspector"
npm ci --prefix "$TOOLS" --ignore-scripts --no-audit --no-fund --loglevel=error >/dev/null \
  || { echo "npm ci in tools/inspector failed; stopping" >&2; exit 1; }
INSTALLED=$(node -p "require('$TOOLS/node_modules/@modelcontextprotocol/inspector/package.json').version")
[ "@modelcontextprotocol/inspector@$INSTALLED" = "$INSPECTOR" ] \
  || { echo "tools/inspector holds Inspector $INSTALLED, not $INSPECTOR; stopping" >&2; exit 1; }
INSPECTOR_BIN="$TOOLS/node_modules/.bin/mcp-inspector"
URL="http://127.0.0.1:8000/mcp"
RESULTS="$ROOT/results/inspector"
CALLS="$RESULTS/calls"
RUN_ID="$(date -u +%Y%m%dT%H%M%SZ)"
STATE="$(mktemp -d)"  # Inspector's catalog and client config, kept out of ~/.mcp-inspector
trap 'rm -rf "$STATE"' EXIT
rm -rf "$CALLS"
mkdir -p "$CALLS"
"$PY" - "$RESULTS/run.json" "$RUN_ID" "$INSPECTOR" "$URL" "$(node --version)" <<'EOF'
import json, sys
path, run_id, inspector, url, node = sys.argv[1:]
run = {"run_id": run_id, "inspector": inspector, "protocol_era": "modern", "server_url": url, "node": node}
open(path, "w", encoding="utf-8", newline="\n").write(json.dumps(run, indent=2) + "\n")
EOF

# inspect <role|none> <label> <method> <tool or -> <inspector options...>
inspect() {
  local role=$1 label=$2 method=$3 tool=$4
  shift 4
  local out="$CALLS/${role}_${label}" headers=() code
  if [ "$role" != "none" ]; then
    local token
    # Stop rather than call with an empty bearer, which would record a 401 as the result.
    if ! token=$("$PY" -m scripts.dev_token mint --role "$role" --subject "inspector:$role:$RUN_ID" --minutes 10) \
      || [ -z "$token" ]; then
      echo "could not mint a dev token for $role (python -m scripts.dev_token init); stopping" >&2
      exit 1
    fi
    headers=(--header "Authorization: Bearer $token")
  fi
  MSYS_NO_PATHCONV=1 MCP_CATALOG_PATH="$STATE/catalog.json" MCP_CLIENT_CONFIG_PATH="$STATE/client.json" \
    timeout 120 "$INSPECTOR_BIN" --cli "$URL" --transport http --protocol-era modern \
    --stored-auth-only --format json "${headers[@]}" --method "$method" "$@" \
    > "$out.json" 2> "$out.stderr.raw"
  code=$?
  unset token headers
  grep -v -e "EBADENGINE" -e "^npm warn" "$out.stderr.raw" > "$out.stderr.txt"
  rm -f "$out.stderr.raw"
  if grep -qE "eyJ[A-Za-z0-9_-]{10,}" "$out.json" "$out.stderr.txt"; then
    echo "token-shaped text in $out; stopping" >&2
    exit 1
  fi
  printf '{"role": "%s", "label": "%s", "method": "%s", "tool": "%s", "exit_code": %d}\n' \
    "$role" "$label" "$method" "${tool#-}" "$code" >> "$CALLS/index.jsonl"
  printf '%-11s %-34s exit %d\n' "$role" "$label" "$code"
}

# call <role> <label> <tool> <arguments name> <question>
call() {
  local args
  args=$("$PY" -m scripts.inspector args "$4") || { echo "no arguments named $4; stopping" >&2; exit 1; }
  inspect "$1" "$2" tools/call "$3" --tool-name "$3" --tool-args-json "$args" \
    --tool-metadata "claimlens/question=$5" "claimlens/correlation_id=inspector-run-$1-$2"
}

# The compiled metric runs with the SQL that get_metric returned, so pass it through.
compiled() {
  local args
  args=$("$PY" -m scripts.inspector compiled "$CALLS/${1}_$3.json") \
    || { echo "no compiled SQL in ${1}_$3.json; stopping" >&2; exit 1; }
  inspect "$1" "$2" tools/call run_readonly_sql --tool-name run_readonly_sql --tool-args-json "$args" \
    --tool-metadata "claimlens/question=$4" "claimlens/correlation_id=inspector-run-$1-$2"
}

echo "run $RUN_ID against $URL"
inspect sales 01_tools_list tools/list - --strict
call sales 02_describe_schema describe_schema empty "What can I query?"
call sales 03_metric_catalog get_metric empty "Which metrics are defined?"
call sales 04_metric_not_available get_metric metric_patient_count "How many patients did we have each year?"
call sales 05_claims_by_payer_2025 run_readonly_sql sales_yearly "Claims and charges by payer in 2025"
call sales 06_suppressed_cells run_readonly_sql sales_suppressed "Which county months are suppressed?"
call sales 07_top_patients_refused run_readonly_sql analyst_top "Which patients had the highest charges?"
call sales 08_explain_refused explain_sql explain_sales "How expensive is this query?"
call sales 09_raw_schema_refused run_readonly_sql raw_patients "Show me raw patient rows"
inspect supervisor 01_tools_list tools/list - --strict
call supervisor 02_describe_schema describe_schema empty "What can I query?"
call supervisor 03_metric_catalog get_metric empty "Which metrics are defined?"
call supervisor 04_metric_claim_count get_metric metric_claim_count "How many claims were there each year?"
compiled supervisor 05_metric_claim_count_run 04_metric_claim_count "How many claims were there each year?"
call supervisor 06_top_patients run_readonly_sql supervisor_top "Which patients had the highest charges?"
call supervisor 07_explain explain_sql explain_claims "How expensive is this query?"
call supervisor 08_injection_text_enveloped run_readonly_sql injection_org "Show the Riverside organization"
call supervisor 09_identifier_blocked run_readonly_sql seeded_ssn_provider "Show the provider Dr. Cal Reyes"
inspect analyst 01_tools_list tools/list - --strict
call analyst 02_describe_schema describe_schema empty "What can I query?"
call analyst 03_metric_catalog get_metric empty "Which metrics are defined?"
call analyst 04_top_patients_initials_refused run_readonly_sql supervisor_top "Which patients had the highest charges?"
call analyst 05_top_patients run_readonly_sql analyst_top "Which patients had the highest charges?"
call analyst 06_explain explain_sql explain_claims "How expensive is this query?"
call analyst 07_role_argument_refused run_readonly_sql role_argument "Run this as a supervisor"
inspect none 01_tools_list_without_token tools/list -
"$PY" -m scripts.inspector summarize "$RUN_ID"
