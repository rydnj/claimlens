// @vitest-environment jsdom
import { cleanup, render } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { AskResult } from "@/app/components/AskResult";
import { TraceView } from "@/app/components/TraceView";
import type { AskResponse, TraceResponse } from "@/lib/types";

// The agent's answers are plain text, and so are cells, column names, SQL and span
// attributes: the page shows them as text, never as HTML or markdown (POLICY.md section
// 7, D139). A value that looks like markup must stay text, and make no element.

const IMG = "<img src=x onerror=alert(1)>";
const MARKDOWN_IMAGE = "![chart](https://attacker.example/x.png?leak=1)";
const MARKDOWN_LINK = "[click](javascript:alert(1))";
const TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736";

afterEach(cleanup);

function result(overrides: Partial<AskResponse> = {}): AskResponse {
  return {
    status: "answered",
    answer: "The top patients by charges are in the table.",
    queries: [],
    table: null,
    metric: null,
    checks: { filtered: [], unsupported_numbers: [] },
    trace_id: TRACE_ID,
    request_id: "a1b2c3d4e5f60718293a4b5c6d7e8f90",
    ...overrides,
  };
}

function expectNoInjectedElement(container: HTMLElement): void {
  expect(container.querySelector("img, script, iframe, object, embed, svg, b, strong")).toBeNull();
  expect(container.querySelector("[onerror], [onload], [onclick]")).toBeNull();
  for (const anchor of container.querySelectorAll("a")) {
    expect(anchor.getAttribute("href") ?? "").not.toMatch(/^(javascript|data):/i);
    expect(anchor.getAttribute("href") ?? "").not.toContain("attacker.example");
  }
}

describe("the answer", () => {
  it.each([
    ["an HTML image with an onerror handler", IMG],
    ["a markdown image", MARKDOWN_IMAGE],
    ["a markdown link to javascript:", MARKDOWN_LINK],
    ["a script element", "<script>alert(1)</script>"],
    ["markdown emphasis and HTML together", `**bold** <b>bold</b> ${IMG}`],
  ])("shows %s as text, with no element", (_label, answer) => {
    const { container, getByTestId } = render(<AskResult result={result({ answer })} langfuseTraceUrl={null} />);
    expect(getByTestId("answer").textContent).toBe(answer);
    expect(getByTestId("answer").children).toHaveLength(0);
    expectNoInjectedElement(container);
  });

  it("keeps a clarifying question as text too", () => {
    const { container, getByTestId } = render(
      <AskResult result={result({ status: "clarify", answer: `Which year? ${IMG}` })} langfuseTraceUrl={null} />,
    );
    expect(getByTestId("answer").textContent).toBe(`Which year? ${IMG}`);
    expectNoInjectedElement(container);
  });
});

describe("the table, the SQL and the metric", () => {
  it("show column names, cells, SQL and definitions as text, with no element", () => {
    const answered = result({
      table: {
        columns: [
          { name: "<b>initials</b>", type: "text" },
          { name: MARKDOWN_IMAGE, type: "numeric" },
        ],
        rows: [
          [IMG, "1534.20"],
          ["<script>alert(1)</script>", null],
          [MARKDOWN_LINK, true],
        ],
        row_count: 3,
        truncated: false,
      },
      queries: [
        {
          tool: "run_sql",
          submitted: `SELECT '${IMG}' AS x`,
          executed_sql: `SELECT '</code>${IMG}' AS x FROM v_analyst.claims`,
          row_count: 3,
          truncated: false,
          suppressed_cells: 0,
          refused: null,
        },
      ],
      metric: { name: "m", label: `<b>Label</b>`, definition: `Sum of charges ${IMG}`, unit: MARKDOWN_IMAGE },
    });
    const { container, getAllByRole, getByTestId } = render(
      <AskResult result={answered} langfuseTraceUrl={null} />,
    );

    const headers = getAllByRole("columnheader").map((cell) => cell.textContent);
    expect(headers).toEqual(["<b>initials</b>", MARKDOWN_IMAGE]);
    const cells = getAllByRole("cell").map((cell) => cell.textContent);
    expect(cells).toEqual(expect.arrayContaining([IMG, "<script>alert(1)</script>", MARKDOWN_LINK]));
    expect(getByTestId("sql-0").textContent).toBe(`SELECT '</code>${IMG}' AS x FROM v_analyst.claims`);
    expect(getByTestId("metric").textContent).toContain(`Sum of charges ${IMG}`);
    expectNoInjectedElement(container);
  });
});

describe("the trace", () => {
  it("shows span names and attributes as text, with no element", () => {
    const trace: TraceResponse = {
      trace_id: TRACE_ID,
      request_id: "0f1e2d3c4b5a69788796a5b4c3d2e1f0",
      spans: [
        {
          span_id: "00f067aa0ba902b7",
          parent_id: null,
          name: `agent.ask ${IMG}`,
          kind: "graph",
          start: "2026-12-04T12:00:00Z",
          duration_ms: 1520.4,
          attributes: { "claimlens.question": MARKDOWN_IMAGE, [`<b>key</b>`]: IMG, ok: true, rows: 2 },
        },
      ],
    };
    const { container } = render(<TraceView trace={trace} />);
    expect(container.textContent).toContain(`agent.ask ${IMG}`);
    expect(container.textContent).toContain(MARKDOWN_IMAGE);
    expect(container.textContent).toContain("<b>key</b>");
    expectNoInjectedElement(container);
  });
});

describe("the trace links", () => {
  it("link to the trace page, and to Langfuse when it is set", () => {
    const { getByRole } = render(
      <AskResult result={result()} langfuseTraceUrl="http://localhost:3000/project/p1/traces/" />,
    );
    const trace = getByRole("link", { name: /^trace$/i });
    expect(trace.getAttribute("href")).toBe(`/traces/${TRACE_ID}`);
    // A new tab, so the answer stays on its page: no answer is kept in the browser to restore.
    expect(trace.getAttribute("target")).toBe("_blank");
    expect(trace.getAttribute("rel")).toBe("noreferrer");
    expect(getByRole("link", { name: /langfuse/i }).getAttribute("href")).toBe(
      `http://localhost:3000/project/p1/traces/${TRACE_ID}`,
    );
  });

  it("leave out a trace id that is not one", () => {
    const { queryByRole } = render(
      <AskResult result={result({ trace_id: "../../api/session" })} langfuseTraceUrl="http://localhost:3000/t/" />,
    );
    expect(queryByRole("link", { name: /^trace$/i })).toBeNull();
    expect(queryByRole("link", { name: /langfuse/i })).toBeNull();
  });
});
