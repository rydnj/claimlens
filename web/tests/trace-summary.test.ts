import { describe, expect, it } from "vitest";

import { duration, summarizeTrace, treeOrder } from "@/lib/trace-summary";
import type { Span } from "@/lib/types";

// The side panel and the trace page read a question's spans (lib/trace-summary.ts): its
// time, model, cost, tokens and steps, and a timeline row per span under its parent.

const T0 = Date.parse("2026-12-04T12:00:00.000Z");

function at(ms: number): string {
  return new Date(T0 + ms).toISOString().replace("Z", "+00:00");
}

function span(id: string, parent: string | null, name: string, kind: Span["kind"], start: number, ms: number, attributes: Span["attributes"] = {}): Span {
  return { span_id: id, parent_id: parent, name, kind, start: at(start), duration_ms: ms, attributes };
}

const SPANS: Span[] = [
  span("a", null, "agent.ask", "other", 0, 8858, {
    "claimlens.steps": "classify, plan, query, check, answer",
    "claimlens.llm.cost_usd": "0.0012868",
  }),
  span("b", "a", "mcp.tool", "tool", 389, 362.9, { "mcp.tool.name": "describe_schema" }),
  span("c", "a", "agent.node.classify", "graph", 825, 2062.7),
  span("d", "c", "llm.call", "model", 826, 2061.2, {
    "claimlens.llm.purpose": "classify",
    "gen_ai.request.model": "gpt-6-luna",
    "gen_ai.usage.input_tokens": 4441,
    "gen_ai.usage.output_tokens": 59,
  }),
  span("e", "a", "agent.node.query", "graph", 3862, 3845.1),
  span("f", "e", "mcp.tool", "tool", 3862, 3844.2, { "mcp.tool.name": "run_readonly_sql", "claimlens.rows": 5 }),
  span("g", "a", "agent.node.answer", "graph", 7710, 1142.7),
  span("h", "g", "llm.call", "model", 7712, 1097.5, {
    "claimlens.llm.purpose": "answer",
    "gen_ai.request.model": "gpt-6-luna",
    "gen_ai.usage.input_tokens": "437",
    "gen_ai.usage.output_tokens": "90",
  }),
];

describe("summarizeTrace", () => {
  it("reads the time, model, cost, tokens and steps", () => {
    const summary = summarizeTrace(SPANS);
    expect(summary.totalMs).toBe(8858);
    expect(summary.models).toEqual(["gpt-6-luna"]);
    expect(summary.costUsd).toBeCloseTo(0.0012868, 10);
    expect(summary.modelCalls).toBe(2);
    expect(summary.inputTokens).toBe(4878);
    expect(summary.outputTokens).toBe(149);
    expect(summary.toolCalls).toBe(2);
    expect(summary.steps).toEqual(["classify", "plan", "query", "check", "answer"]);
  });

  it("gives each span a row under its parent, with its offset, label and note", () => {
    const rows = summarizeTrace(SPANS).rows;
    expect(rows.map((row) => [row.label, row.depth])).toEqual([
      ["agent.ask", 0],
      ["describe_schema", 1],
      ["classify", 1],
      ["llm.call", 2],
      ["query", 1],
      ["run_readonly_sql", 2],
      ["answer", 1],
      ["llm.call", 2],
    ]);
    const sql = rows.find((row) => row.label === "run_readonly_sql");
    expect(sql).toMatchObject({ offsetMs: 3862, durationMs: 3844.2, note: "5 rows", kind: "tool" });
    expect(rows.find((row) => row.id === "d")?.note).toBe("classify · 4,441 in / 59 out");
  });

  it("takes the steps from the graph's spans when the root does not name them", () => {
    const [root, ...rest] = SPANS;
    const bare = { ...root!, attributes: {} };
    const summary = summarizeTrace([bare, ...rest]);
    expect(summary.steps).toEqual(["classify", "query", "answer"]);
    expect(summary.costUsd).toBeNull();
  });

  it("keeps a span whose parent is missing, at the top", () => {
    const orphan = span("z", "missing", "mcp.tool", "tool", 10, 5, { "mcp.tool.name": "get_metric" });
    expect(treeOrder([...SPANS, orphan]).find((row) => row.span.span_id === "z")?.depth).toBe(0);
  });
});

describe("duration", () => {
  it("shows milliseconds under a second and seconds from there", () => {
    expect(duration(13.4)).toBe("13 ms");
    expect(duration(2061.2)).toBe("2.06 s");
  });
});
