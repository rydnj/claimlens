import type { AttributeValue, Span, SpanKind } from "./types";

// What a question's spans say about it, for the answer's side panel and the trace page:
// its total time, model, cost and tokens, its steps, and a timeline row per span. The spans
// come from the agent's GET /v1/traces/{id} and hold no rows and no answer text
// (docs/plans/phase-7.md, section 1.3); every value here is shown as text.

const ROOT_SPAN = "agent.ask";
const NODE_PREFIX = "agent.node.";

export interface TimelineRow {
  id: string;
  depth: number;
  kind: SpanKind;
  label: string;
  note: string | null;
  offsetMs: number;
  durationMs: number;
}

export interface TraceSummary {
  totalMs: number;
  models: string[];
  costUsd: number | null;
  modelCalls: number;
  inputTokens: number;
  outputTokens: number;
  toolCalls: number;
  steps: string[];
  rows: TimelineRow[];
}

function text(value: AttributeValue | undefined): string | null {
  if (value === undefined) return null;
  return typeof value === "string" ? value : String(value);
}

function numeric(value: AttributeValue | undefined): number | null {
  if (typeof value === "number") return Number.isFinite(value) ? value : null;
  if (typeof value === "string" && value.trim() !== "") {
    const parsed = Number(value);
    return Number.isFinite(parsed) ? parsed : null;
  }
  return null;
}

function startOf(span: Span): number {
  const parsed = Date.parse(span.start);
  return Number.isNaN(parsed) ? 0 : parsed;
}

/** The spans in tree order, each parent then its children by start time, with depth. */
export function treeOrder(spans: readonly Span[]): { span: Span; depth: number }[] {
  const ids = new Set(spans.map((span) => span.span_id));
  const children = new Map<string | null, Span[]>();
  for (const span of spans) {
    const parent = span.parent_id !== null && ids.has(span.parent_id) ? span.parent_id : null;
    children.set(parent, [...(children.get(parent) ?? []), span]);
  }
  const rows: { span: Span; depth: number }[] = [];
  const seen = new Set<string>();
  const visit = (parent: string | null, depth: number): void => {
    const found = [...(children.get(parent) ?? [])].sort((a, b) => a.start.localeCompare(b.start));
    for (const span of found) {
      if (seen.has(span.span_id)) continue;
      seen.add(span.span_id);
      rows.push({ span, depth });
      visit(span.span_id, depth + 1);
    }
  };
  visit(null, 0);
  return rows;
}

function labelOf(span: Span): string {
  if (span.kind === "tool") return text(span.attributes["mcp.tool.name"]) ?? span.name;
  if (span.name.startsWith(NODE_PREFIX)) return span.name.slice(NODE_PREFIX.length);
  return span.name;
}

function noteOf(span: Span): string | null {
  if (span.kind === "model") {
    const purpose = text(span.attributes["claimlens.llm.purpose"]);
    const input = numeric(span.attributes["gen_ai.usage.input_tokens"]);
    const output = numeric(span.attributes["gen_ai.usage.output_tokens"]);
    const tokens = input !== null && output !== null ? `${input.toLocaleString("en-US")} in / ${output.toLocaleString("en-US")} out` : null;
    return [purpose, tokens].filter((part) => part !== null).join(" · ") || null;
  }
  if (span.kind === "tool") {
    const rows = numeric(span.attributes["claimlens.rows"]);
    return rows !== null ? `${rows} ${rows === 1 ? "row" : "rows"}` : null;
  }
  return null;
}

export function summarizeTrace(spans: readonly Span[]): TraceSummary {
  const ordered = treeOrder(spans);
  const root = spans.find((span) => span.parent_id === null && span.name === ROOT_SPAN) ?? ordered[0]?.span;
  const origin = root !== undefined ? startOf(root) : Math.min(...spans.map(startOf));
  const rows: TimelineRow[] = ordered.map(({ span, depth }) => ({
    id: span.span_id,
    depth,
    kind: span.kind,
    label: labelOf(span),
    note: noteOf(span),
    offsetMs: Math.max(startOf(span) - origin, 0),
    durationMs: Math.max(span.duration_ms, 0),
  }));
  const models = spans.filter((span) => span.kind === "model");
  const named = models.map((span) => text(span.attributes["gen_ai.request.model"])).filter((name) => name !== null);
  const tokens = (key: string) => models.reduce((sum, span) => sum + (numeric(span.attributes[key]) ?? 0), 0);
  const steps = text(root?.attributes["claimlens.steps"]);
  return {
    totalMs: rows.reduce((end, row) => Math.max(end, row.offsetMs + row.durationMs), 0),
    models: [...new Set(named)],
    costUsd: numeric(root?.attributes["claimlens.llm.cost_usd"]),
    modelCalls: models.length,
    inputTokens: tokens("gen_ai.usage.input_tokens"),
    outputTokens: tokens("gen_ai.usage.output_tokens"),
    toolCalls: spans.filter((span) => span.kind === "tool").length,
    steps:
      steps !== null
        ? steps.split(",").map((step) => step.trim()).filter((step) => step !== "")
        : rows.filter((row) => row.kind === "graph" && row.id !== root?.span_id).map((row) => row.label),
    rows,
  };
}

/** A duration for a person: milliseconds under a second, seconds from there. */
export function duration(ms: number): string {
  return ms >= 1000 ? `${(ms / 1000).toFixed(2)} s` : `${ms.toFixed(0)} ms`;
}
