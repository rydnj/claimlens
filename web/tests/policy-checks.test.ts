import { describe, expect, it } from "vitest";

import { policyChecks } from "@/lib/policy-checks";
import type { AskResponse, Query } from "@/lib/types";

// The answer's "What the policy checked" lines come from the answer itself
// (lib/policy-checks.ts): never a claim the response does not support.

function query(overrides: Partial<Query> = {}): Query {
  return {
    tool: "run_readonly_sql",
    submitted: "SELECT 1",
    executed_sql: "SELECT 1",
    row_count: 1,
    truncated: false,
    suppressed_cells: 0,
    refused: null,
    ...overrides,
  };
}

function result(overrides: Partial<AskResponse> = {}): AskResponse {
  return {
    status: "answered",
    answer: "Five patients.",
    queries: [query()],
    table: null,
    metric: null,
    checks: { filtered: [], unsupported_numbers: [] },
    trace_id: "4bf92f3577b34da6a3ce929d0e0e4736",
    request_id: "a1b2c3d4e5f60718293a4b5c6d7e8f90",
    ...overrides,
  };
}

describe("policyChecks", () => {
  it("lists a clean answer's checks, all done", () => {
    expect(policyChecks(result(), "analyst")).toEqual([
      { signal: "done", text: "1 read-only query on the analyst views, as the analyst database login", detail: null },
      { signal: "done", text: "Answer check: nothing removed", detail: null },
      { signal: "done", text: "Every number in the answer is in the result", detail: null },
    ]);
  });

  it("says no query ran for a decline, and makes no claim about numbers", () => {
    const checks = policyChecks(result({ status: "declined", queries: [] }), "sales");
    expect(checks.map((check) => check.text)).toEqual(["Ran no query", "Answer check: nothing removed"]);
  });

  it("shows refusals, suppression, removals and unsupported numbers as they happened", () => {
    const checks = policyChecks(
      result({
        queries: [
          query({ suppressed_cells: 3 }),
          query({ refused: "only SELECT is allowed" }),
          query({ refused: "only SELECT is allowed" }),
        ],
        checks: { filtered: ["format", "ssn"], unsupported_numbers: ["42"] },
      }),
      "sales",
    );
    expect(checks).toEqual([
      { signal: "done", text: "1 read-only query on the sales views, as the sales database login", detail: null },
      { signal: "caution", text: "The policy server refused 2 queries", detail: "only SELECT is allowed" },
      { signal: "done", text: "Small-cell suppression hid 3 cells", detail: null },
      { signal: "caution", text: "The answer check removed", detail: "format, ssn" },
      { signal: "caution", text: "Numbers in the answer that are not in the result", detail: "42" },
    ]);
  });
});
