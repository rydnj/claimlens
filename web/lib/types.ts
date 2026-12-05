// The agent API's shapes (agent/api.py) and the trace endpoint's (docs/plans/phase-7.md,
// "The contract"). Names keep the agent's spelling.

export type Status = "answered" | "clarify" | "declined" | "blocked" | "failed";

export interface Clarification {
  asked: string;
  reply: string;
}

export interface AskRequest {
  question: string;
  clarification?: Clarification;
}

export type Cell = string | number | boolean | null;

export interface Query {
  tool: string;
  submitted: string;
  executed_sql: string | null;
  row_count: number | null;
  truncated: boolean | null;
  suppressed_cells: number | null;
  refused: string | null;
}

export interface Column {
  name: string;
  type: string;
}

export interface Table {
  columns: Column[];
  rows: Cell[][];
  row_count: number;
  truncated: boolean;
}

export interface Metric {
  name: string;
  label: string;
  definition: string;
  unit: string;
}

export interface Checks {
  filtered: string[];
  unsupported_numbers: string[];
}

/** What the web passes on to the browser: the agent's answer without its usage. */
export interface AskResponse {
  status: Status;
  answer: string;
  queries: Query[];
  table: Table | null;
  metric: Metric | null;
  checks: Checks;
  trace_id: string;
  request_id: string;
}

export type SpanKind = "graph" | "model" | "tool" | "other";

export type AttributeValue = string | number | boolean;

export interface Span {
  span_id: string;
  parent_id: string | null;
  name: string;
  kind: SpanKind;
  start: string;
  duration_ms: number;
  attributes: Record<string, AttributeValue>;
}

export interface TraceResponse {
  trace_id: string;
  spans: Span[];
  request_id: string;
}

/**
 * A refusal or failure as the browser sees it, in the agent's own envelope: a fixed code,
 * a plain message the web chose for that code, and the agent's request id when there was
 * one.
 */
export interface ErrorBody {
  error: { code: string; message: string };
  request_id: string | null;
  /** Where to go next: set on 401, to the login page. */
  login?: string;
}
