import "server-only";

import { addressFromViewerHeader, VIEWER_HEADER } from "./client-address";
import type { WebConfig } from "./config";
import { plainMessage } from "./messages";
import type { Session } from "./session";
import type {
  AskRequest,
  AskResponse,
  AttributeValue,
  Cell,
  Checks,
  Column,
  Metric,
  Query,
  Span,
  SpanKind,
  Status,
  Table,
  TraceResponse,
} from "./types";

// The web's calls to the agent API (docs/plans/phase-7.md, "The contract"): the user's
// token as the bearer, and in cognito mode the viewer's address as X-Forwarded-For. What
// comes back is copied field by field into the shapes in lib/types.ts, so nothing the
// agent adds reaches the browser, and its errors become the web's own plain messages.

/** CloudFront gives up after 60 s, and the deployed agent's own limit is below that. */
export const AGENT_TIMEOUT_MS = 58_000;

export const TRACE_ID = /^[0-9a-f]{32}$/;

export type AgentResult<T> =
  | { ok: true; body: T }
  | { ok: false; status: number; code: string; message: string; requestId: string | null };

/** The address to pass on as X-Forwarded-For: CloudFront's, in cognito mode only. */
export function forwardedFor(headers: Headers, config: WebConfig): string | null {
  return config.authMode === "cognito" ? addressFromViewerHeader(headers.get(VIEWER_HEADER)) : null;
}

function failure(status: number, code: string, requestId: string | null = null): AgentResult<never> {
  return { ok: false, status, code, message: plainMessage(code), requestId };
}

async function call(
  config: WebConfig,
  session: Session,
  path: string,
  init: { method: "GET" | "POST"; body?: string },
  viewer: string | null,
): Promise<{ status: number; body: unknown } | AgentResult<never>> {
  const headers = new Headers({ authorization: `Bearer ${session.token}`, accept: "application/json" });
  if (init.body !== undefined) {
    headers.set("content-type", "application/json");
  }
  if (viewer !== null) {
    headers.set("x-forwarded-for", viewer);
  }
  let response: Response;
  try {
    response = await fetch(`${config.agentUrl}${path}`, {
      method: init.method,
      headers,
      ...(init.body === undefined ? {} : { body: init.body }),
      cache: "no-store",
      redirect: "error",
      signal: AbortSignal.timeout(AGENT_TIMEOUT_MS),
    });
  } catch (error) {
    const name = error instanceof Error ? error.name : "";
    return failure(name === "TimeoutError" ? 504 : 502, name === "TimeoutError" ? "timeout" : "agent_unreachable");
  }
  const body: unknown = await response.json().catch(() => null);
  return { status: response.status, body };
}

/** The agent's error envelope, as a failure with the web's own message for its code. */
function fromEnvelope(status: number, body: unknown): AgentResult<never> {
  const record = isRecord(body) ? body : {};
  const error = isRecord(record["error"]) ? record["error"] : {};
  const rawCode = error["code"];
  const code = typeof rawCode === "string" && /^[a-z][a-z_]{0,39}$/.test(rawCode) ? rawCode : "agent_error";
  const requestId = typeof record["request_id"] === "string" && /^[0-9a-f]{32}$/.test(record["request_id"])
    ? record["request_id"]
    : null;
  if (status === 401) {
    return failure(401, "unauthorized_agent", requestId);
  }
  const shown = status >= 400 && status <= 599 ? status : 502;
  return failure(shown, code, requestId);
}

export async function askAgent(
  config: WebConfig,
  session: Session,
  asked: AskRequest,
  viewer: string | null,
): Promise<AgentResult<AskResponse>> {
  const answer = await call(config, session, "/v1/ask", { method: "POST", body: JSON.stringify(asked) }, viewer);
  if ("ok" in answer) {
    return answer;
  }
  if (answer.status !== 200) {
    return fromEnvelope(answer.status, answer.body);
  }
  const body = toAskResponse(answer.body);
  return body === null ? failure(502, "agent_malformed") : { ok: true, body };
}

export async function traceFromAgent(
  config: WebConfig,
  session: Session,
  traceId: string,
  viewer: string | null,
): Promise<AgentResult<TraceResponse>> {
  if (!TRACE_ID.test(traceId)) {
    return failure(404, "not_found");
  }
  const answer = await call(config, session, `/v1/traces/${traceId}`, { method: "GET" }, viewer);
  if ("ok" in answer) {
    return answer;
  }
  if (answer.status !== 200) {
    return fromEnvelope(answer.status, answer.body);
  }
  const body = toTraceResponse(answer.body);
  return body === null || body.trace_id !== traceId ? failure(502, "agent_malformed") : { ok: true, body };
}

// -- copying the agent's answers, field by field ------------------------------------------

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

const STATUSES: readonly Status[] = ["answered", "clarify", "declined", "blocked", "failed"];
const KINDS: readonly SpanKind[] = ["graph", "model", "tool", "other"];

function str(value: unknown): string | null {
  return typeof value === "string" ? value : null;
}

function strOrNull(value: unknown): string | null | undefined {
  return value === null ? null : typeof value === "string" ? value : undefined;
}

function num(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function numOrNull(value: unknown): number | null | undefined {
  return value === null ? null : num(value) ?? undefined;
}

function boolOrNull(value: unknown): boolean | null | undefined {
  return value === null ? null : typeof value === "boolean" ? value : undefined;
}

function strings(value: unknown): string[] | null {
  return Array.isArray(value) && value.every((item) => typeof item === "string") ? (value as string[]) : null;
}

function toQuery(value: unknown): Query | null {
  if (!isRecord(value)) return null;
  const tool = str(value["tool"]);
  const submitted = str(value["submitted"]);
  const executed = strOrNull(value["executed_sql"]);
  const rowCount = numOrNull(value["row_count"]);
  const truncated = boolOrNull(value["truncated"]);
  const suppressed = numOrNull(value["suppressed_cells"]);
  const refused = strOrNull(value["refused"]);
  if (
    tool === null ||
    submitted === null ||
    executed === undefined ||
    rowCount === undefined ||
    truncated === undefined ||
    suppressed === undefined ||
    refused === undefined
  ) {
    return null;
  }
  return {
    tool,
    submitted,
    executed_sql: executed,
    row_count: rowCount,
    truncated,
    suppressed_cells: suppressed,
    refused,
  };
}

function toCell(value: unknown): Cell | undefined {
  if (value === null || typeof value === "string" || typeof value === "boolean") return value;
  return num(value) ?? undefined;
}

function toTable(value: unknown): Table | null | undefined {
  if (value === null) return null;
  if (!isRecord(value) || !Array.isArray(value["columns"]) || !Array.isArray(value["rows"])) return undefined;
  const columns: Column[] = [];
  for (const column of value["columns"]) {
    if (!isRecord(column)) return undefined;
    const name = str(column["name"]);
    const type = str(column["type"]);
    if (name === null || type === null) return undefined;
    columns.push({ name, type });
  }
  const rows: Cell[][] = [];
  for (const row of value["rows"]) {
    if (!Array.isArray(row) || row.length !== columns.length) return undefined;
    const cells = row.map(toCell);
    if (cells.some((cell) => cell === undefined)) return undefined;
    rows.push(cells as Cell[]);
  }
  const rowCount = num(value["row_count"]);
  const truncated = value["truncated"];
  if (rowCount === null || typeof truncated !== "boolean") return undefined;
  return { columns, rows, row_count: rowCount, truncated };
}

function toMetric(value: unknown): Metric | null | undefined {
  if (value === null) return null;
  if (!isRecord(value)) return undefined;
  const name = str(value["name"]);
  const label = str(value["label"]);
  const definition = str(value["definition"]);
  const unit = str(value["unit"]);
  if (name === null || label === null || definition === null || unit === null) return undefined;
  return { name, label, definition, unit };
}

function toChecks(value: unknown): Checks | null {
  if (!isRecord(value)) return null;
  const filtered = strings(value["filtered"]);
  const unsupported = strings(value["unsupported_numbers"]);
  return filtered === null || unsupported === null ? null : { filtered, unsupported_numbers: unsupported };
}

export function toAskResponse(value: unknown): AskResponse | null {
  if (!isRecord(value)) return null;
  const status = STATUSES.find((known) => known === value["status"]);
  const answer = str(value["answer"]);
  const traceId = str(value["trace_id"]);
  const requestId = str(value["request_id"]);
  const queries = Array.isArray(value["queries"]) ? value["queries"].map(toQuery) : null;
  const table = toTable(value["table"]);
  const metric = toMetric(value["metric"]);
  const checks = toChecks(value["checks"]);
  if (
    status === undefined ||
    answer === null ||
    traceId === null ||
    requestId === null ||
    queries === null ||
    queries.some((query) => query === null) ||
    table === undefined ||
    metric === undefined ||
    checks === null
  ) {
    return null;
  }
  return {
    status,
    answer,
    queries: queries as Query[],
    table,
    metric,
    checks,
    trace_id: traceId,
    request_id: requestId,
  };
}

function toSpan(value: unknown): Span | null {
  if (!isRecord(value)) return null;
  const spanId = str(value["span_id"]);
  const parentId = strOrNull(value["parent_id"]);
  const name = str(value["name"]);
  const kind = KINDS.find((known) => known === value["kind"]);
  const start = str(value["start"]);
  const duration = num(value["duration_ms"]);
  const attributes = value["attributes"];
  if (
    spanId === null ||
    parentId === undefined ||
    name === null ||
    kind === undefined ||
    start === null ||
    duration === null ||
    !isRecord(attributes)
  ) {
    return null;
  }
  const copied: Record<string, AttributeValue> = {};
  for (const [key, item] of Object.entries(attributes)) {
    if (typeof item === "string" || typeof item === "boolean" || (typeof item === "number" && Number.isFinite(item))) {
      copied[key] = item;
    }
  }
  return { span_id: spanId, parent_id: parentId, name, kind, start, duration_ms: duration, attributes: copied };
}

export function toTraceResponse(value: unknown): TraceResponse | null {
  if (!isRecord(value) || !Array.isArray(value["spans"])) return null;
  const traceId = str(value["trace_id"]);
  const requestId = str(value["request_id"]);
  const spans = value["spans"].map(toSpan);
  if (traceId === null || requestId === null || spans.some((span) => span === null)) {
    return null;
  }
  return { trace_id: traceId, spans: spans as Span[], request_id: requestId };
}
