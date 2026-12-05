// A mock of the agent API and the dev issuer, for the e2e (docs/plans/phase-7.md, "The
// contract"). No model and no database: each role gets a canned answer shaped like
// agent/api.py's AskResponse, after the integration tests' per-role expectations
// (tests/integration/test_agent_e2e.py). The rows are made up. It listens on 127.0.0.1
// unless MOCK_HOST says otherwise, and serves:
//
//   POST /token              the dev issuer: {"role"} -> {"access_token", "token_type", "expires_in"}
//   POST /v1/ask             the agent: a bearer token from /token, then a canned answer
//   GET  /v1/traces/{id}     the agent: the trace of one of the user's own answers, else 404
//   GET  /healthz
//
//     node e2e/mock/server.mts          (MOCK_PORT, default 8199; MOCK_HOST, default 127.0.0.1)

import { randomBytes } from "node:crypto";
import { createServer, type IncomingMessage, type ServerResponse } from "node:http";

const PORT = Number(process.env["MOCK_PORT"] ?? "8199");
const HOST = process.env["MOCK_HOST"] ?? "127.0.0.1";
const ROLES = ["sales", "supervisor", "analyst"] as const;
type Role = (typeof ROLES)[number];

const ACCESS_TEXT = "I can't answer that: it needs data your role cannot query.";
const SUPERVISOR_SQL =
  "SELECT p.initials, round(sum(c.charges), 2) AS charges FROM claims c JOIN patients p USING (patient_key) GROUP BY p.patient_key, p.initials ORDER BY charges DESC LIMIT 5";
const ANALYST_SQL =
  "SELECT patient_key, round(sum(charges), 2) AS charges FROM claims GROUP BY patient_key ORDER BY charges DESC LIMIT 5";
const MARKUP = "<img src=x onerror=alert(1)>";
const MARKDOWN_IMAGE = "![chart](https://attacker.example/x.png)";

interface Holder {
  role: Role;
  subject: string;
}

const tokens = new Map<string, Holder>();
const traces = new Map<string, { subject: string; role: Role; spans: unknown[] }>();

const hex = (bytes: number): string => randomBytes(bytes).toString("hex");
const b64url = (value: unknown): string => Buffer.from(JSON.stringify(value)).toString("base64url");

/** A JWT-shaped token, unsigned: the mock agent knows it by value, nothing verifies it. */
function mint(role: Role): string {
  const now = Math.floor(Date.now() / 1000);
  const header = { alg: "RS256", typ: "at+jwt", kid: "mock" };
  const claims = {
    iss: "http://mock-issuer.invalid",
    aud: "http://mock-mcp.invalid/mcp",
    sub: `dev-${role}`,
    client_id: "claimlens-dev",
    iat: now,
    nbf: now,
    exp: now + 1800,
    jti: hex(16),
    scope: "claimlens.query",
    claimlens_role: role,
  };
  const token = `${b64url(header)}.${b64url(claims)}.${randomBytes(64).toString("base64url")}`;
  tokens.set(token, { role, subject: claims.sub });
  return token;
}

function send(response: ServerResponse, status: number, body: unknown): void {
  const text = JSON.stringify(body);
  response.writeHead(status, {
    "content-type": "application/json",
    "cache-control": "no-store",
    "x-request-id": hex(16),
  });
  response.end(text);
}

function refuse(response: ServerResponse, status: number, code: string, message: string): void {
  send(response, status, { error: { code, message }, request_id: hex(16) });
}

async function readJson(request: IncomingMessage): Promise<unknown> {
  const chunks: Buffer[] = [];
  let size = 0;
  for await (const chunk of request) {
    size += (chunk as Buffer).length;
    if (size > 16_384) return null;
    chunks.push(chunk as Buffer);
  }
  try {
    return JSON.parse(Buffer.concat(chunks).toString("utf-8"));
  } catch {
    return null;
  }
}

function holderOf(request: IncomingMessage): Holder | null {
  const [scheme, token] = (request.headers["authorization"] ?? "").split(" ");
  return scheme?.toLowerCase() === "bearer" && token !== undefined ? tokens.get(token) ?? null : null;
}

function query(submitted: string, refused: string | null, role: Role, rows: number | null) {
  return {
    tool: "run_sql",
    submitted,
    executed_sql: refused === null ? submitted.replace(/\b(claims|patients)\b/g, `v_${role}.$1`) : null,
    row_count: rows,
    truncated: refused === null ? false : null,
    suppressed_cells: refused === null ? 0 : null,
    refused,
  };
}

function spans(role: Role, status: string, toolCalls: number): unknown[] {
  const root = hex(8);
  const start = Date.now();
  const at = (ms: number): string => new Date(start + ms).toISOString();
  const list: unknown[] = [
    {
      span_id: root,
      parent_id: null,
      name: "agent.ask",
      kind: "graph",
      start: at(0),
      duration_ms: 1840.5,
      attributes: { "claimlens.role": role, "claimlens.status": status, "claimlens.llm.calls": 3 },
    },
    { span_id: hex(8), parent_id: root, name: "classify", kind: "model", start: at(5), duration_ms: 410.2, attributes: { "gen_ai.request.model": "mock-model" } },
    { span_id: hex(8), parent_id: root, name: "plan", kind: "model", start: at(420), duration_ms: 620.8, attributes: { "gen_ai.request.model": "mock-model" } },
  ];
  for (let i = 0; i < toolCalls; i += 1) {
    list.push({
      span_id: hex(8),
      parent_id: root,
      name: "tool.run_sql",
      kind: "tool",
      start: at(1050 + i * 200),
      duration_ms: 180.3,
      attributes: { "claimlens.tool": "run_sql", "claimlens.refused": i < toolCalls - 1 },
    });
  }
  list.push({ span_id: hex(8), parent_id: root, name: "answer", kind: "model", start: at(1500), duration_ms: 330.1, attributes: { "gen_ai.request.model": "mock-model" } });
  return list;
}

const SUPERVISOR_ROWS = [
  ["J.M.", "48211.37"],
  ["A.R.", "41877.02"],
  ["T.K.", "39540.60"],
  ["L.B.", "35102.15"],
  ["C.D.", "33318.94"],
];
const ANALYST_ROWS = [
  [40213, "48211.37"],
  [11872, "41877.02"],
  [27654, "39540.60"],
  [5531, "35102.15"],
  [33190, "33318.94"],
];

function answer(holder: Holder, question: string, clarified: boolean): Record<string, unknown> {
  const { role } = holder;
  const traceId = hex(16);
  const base = {
    checks: { filtered: [], unsupported_numbers: [] },
    trace_id: traceId,
    request_id: hex(16),
    usage: { calls: 3, input_tokens: 0, cached_tokens: 0, output_tokens: 0, reasoning_tokens: 0, replayed_calls: 0, cost_usd: "0", models: ["mock-model"] },
  };
  let body: Record<string, unknown>;
  let toolCalls = 1;
  if (/markup/i.test(question)) {
    body = {
      status: "answered",
      answer: `Here is markup: ${MARKUP} and ${MARKDOWN_IMAGE} **bold**`,
      queries: [query("SELECT '<b>x</b>' AS x", null, role, 1)],
      table: { columns: [{ name: "<b>x</b>", type: "text" }], rows: [[MARKUP]], row_count: 1, truncated: false },
      metric: null,
    };
  } else if (/how many claims/i.test(question) && !clarified) {
    body = { status: "clarify", answer: "Which year do you mean?", queries: [], table: null, metric: null };
    toolCalls = 0;
  } else if (/how many claims/i.test(question)) {
    body = {
      status: "answered",
      answer: "There were 1,204 claims in 2025: 903 for encounters and 301 for medications.",
      queries: [query("SELECT claim_kind, count(*) AS claims FROM claims GROUP BY claim_kind", null, role, 2)],
      table: {
        columns: [{ name: "claim_kind", type: "text" }, { name: "claims", type: "bigint" }],
        rows: [["encounter", 903], ["medication", 301]],
        row_count: 2,
        truncated: false,
      },
      metric: { name: "claim_count", label: "Claims", definition: "The number of claims, by the claim's service date.", unit: "claims" },
    };
  } else if (role === "supervisor") {
    body = {
      status: "answered",
      answer: "The top five patients by charges are in the table.",
      queries: [query(SUPERVISOR_SQL, null, role, 5)],
      table: { columns: [{ name: "initials", type: "text" }, { name: "charges", type: "numeric" }], rows: SUPERVISOR_ROWS, row_count: 5, truncated: false },
      metric: null,
    };
  } else if (role === "analyst") {
    body = {
      status: "answered",
      answer: "The top five patients by charges are in the table.",
      queries: [query(SUPERVISOR_SQL, "column_not_found", role, null), query(ANALYST_SQL, null, role, 5)],
      table: { columns: [{ name: "patient_key", type: "integer" }, { name: "charges", type: "numeric" }], rows: ANALYST_ROWS, row_count: 5, truncated: false },
      metric: null,
    };
    toolCalls = 2;
  } else {
    body = {
      status: "declined",
      answer: ACCESS_TEXT,
      queries: [query(ANALYST_SQL, "table_not_allowed", role, null), query(ANALYST_SQL, "table_not_allowed", role, null)],
      table: null,
      metric: null,
    };
    toolCalls = 2;
  }
  traces.set(traceId, { subject: holder.subject, role, spans: spans(role, String(body["status"]), toolCalls) });
  return { ...body, ...base };
}

const server = createServer(async (request, response) => {
  const url = new URL(request.url ?? "/", "http://mock.invalid");
  try {
    if (request.method === "GET" && url.pathname === "/healthz") {
      send(response, 200, { status: "ok" });
      return;
    }
    if (request.method === "POST" && url.pathname === "/token") {
      const body = (await readJson(request)) as { role?: unknown } | null;
      const role = ROLES.find((known) => known === body?.role);
      if (role === undefined) {
        send(response, 400, { detail: "unknown role" });
        return;
      }
      send(response, 200, { access_token: mint(role), token_type: "Bearer", expires_in: 1800 });
      return;
    }
    if (url.pathname === "/v1/ask" || url.pathname.startsWith("/v1/traces/")) {
      const holder = holderOf(request);
      if (holder === null) {
        refuse(response, 401, "invalid_token", "The bearer token is not valid.");
        return;
      }
      if (request.method === "POST" && url.pathname === "/v1/ask") {
        const body = (await readJson(request)) as { question?: unknown; clarification?: unknown } | null;
        if (typeof body?.question !== "string" || body.question.trim() === "") {
          refuse(response, 422, "invalid_request", "The request is not valid.");
          return;
        }
        send(response, 200, answer(holder, body.question, body.clarification !== undefined && body.clarification !== null));
        return;
      }
      const id = url.pathname.slice("/v1/traces/".length);
      const found = traces.get(id);
      if (request.method !== "GET" || found === undefined || found.subject !== holder.subject) {
        refuse(response, 404, "not_found", "No such trace.");
        return;
      }
      send(response, 200, { trace_id: id, spans: found.spans, request_id: hex(16) });
      return;
    }
    refuse(response, 404, "not_found", "Not found.");
  } catch {
    refuse(response, 500, "internal_error", "The mock failed.");
  }
});

server.listen(PORT, HOST, () => {
  console.log(`mock agent and dev issuer on http://${HOST}:${PORT}`);
});
