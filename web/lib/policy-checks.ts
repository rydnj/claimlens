import type { Role } from "./roles";
import type { AskResponse } from "./types";

// What the policy did for one answer, read from the answer itself: the queries the policy
// server ran or refused, small-cell suppression, the answer check's removals, and whether
// every number in the answer is in the result. Each line is "done" when the policy held
// with nothing to report, "caution" when it stepped in or a check found something. Details
// are the agent's own strings, shown as text.

export interface PolicyCheck {
  signal: "done" | "caution";
  text: string;
  detail: string | null;
}

function plural(count: number, one: string, many: string): string {
  return `${count} ${count === 1 ? one : many}`;
}

export function policyChecks(result: AskResponse, role: Role): PolicyCheck[] {
  const checks: PolicyCheck[] = [];
  const ran = result.queries.filter((query) => query.refused === null);
  const refused = result.queries.filter((query) => query.refused !== null);
  if (result.queries.length === 0) {
    checks.push({ signal: "done", text: "Ran no query", detail: null });
  }
  if (ran.length > 0) {
    checks.push({
      signal: "done",
      text: `${plural(ran.length, "read-only query", "read-only queries")} on the ${role} views, as the ${role} database login`,
      detail: null,
    });
  }
  if (refused.length > 0) {
    checks.push({
      signal: "caution",
      text: `The policy server refused ${plural(refused.length, "query", "queries")}`,
      detail: [...new Set(refused.map((query) => query.refused ?? ""))].join("; "),
    });
  }
  const suppressed = result.queries.reduce((sum, query) => sum + (query.suppressed_cells ?? 0), 0);
  if (suppressed > 0) {
    checks.push({ signal: "done", text: `Small-cell suppression hid ${plural(suppressed, "cell", "cells")}`, detail: null });
  }
  if (result.checks.filtered.length === 0) {
    checks.push({ signal: "done", text: "Answer check: nothing removed", detail: null });
  } else {
    checks.push({ signal: "caution", text: "The answer check removed", detail: result.checks.filtered.join(", ") });
  }
  if (result.status === "answered") {
    if (result.checks.unsupported_numbers.length === 0) {
      checks.push({ signal: "done", text: "Every number in the answer is in the result", detail: null });
    } else {
      checks.push({
        signal: "caution",
        text: "Numbers in the answer that are not in the result",
        detail: result.checks.unsupported_numbers.join(", "),
      });
    }
  }
  return checks;
}
