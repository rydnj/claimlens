import { NextRequest } from "next/server";
import { vi, type Mock } from "vitest";

import { loadConfig } from "@/lib/config";
import type { Role } from "@/lib/roles";
import { sealSession, sessionCookieName, type Session } from "@/lib/session";

/**
 * A stand-in access token, shaped like a JWT so any leak of it is easy to spot. It is not
 * a real token: nothing verifies it here.
 */
export const TOKEN =
  "eyJhbGciOiJSUzI1NiIsInR5cCI6ImF0K2p3dCJ9.eyJzdWIiOiJ0ZXN0LXVzZXIifQ.dGVzdC1vbmx5LXNpZ25hdHVyZS1tYXJrZXI";

export const TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736";

export interface Sent {
  url: string;
  method: string;
  headers: Headers;
  body: string | null;
}

export interface FakeFetch {
  mock: Mock;
  sent: Sent[];
}

/** Replaces global fetch for one test; every request it gets is kept in `sent`. */
export function fakeFetch(answer: (sent: Sent) => Response | Promise<Response>): FakeFetch {
  const sent: Sent[] = [];
  const mock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const request = new Request(input, init);
    const body = request.body === null ? null : await request.text();
    const record: Sent = {
      url: request.url,
      method: request.method,
      headers: request.headers,
      body,
    };
    sent.push(record);
    return answer(record);
  });
  vi.stubGlobal("fetch", mock);
  return { mock, sent };
}

export function json(body: unknown, status = 200, headers: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json", ...headers },
  });
}

/** A session cookie for the current settings, as `name=value`. */
export async function sessionCookie(overrides: Partial<Session> = {}): Promise<string> {
  const config = loadConfig();
  const session: Session = {
    token: TOKEN,
    expiresAt: Math.floor(Date.now() / 1000) + 1800,
    subject: "test-user",
    role: "analyst" as Role,
    mode: config.authMode,
    ...overrides,
  };
  return `${sessionCookieName(config.secure)}=${await sealSession(session, config.sessionSecret)}`;
}

export function request(
  url: string,
  init: { method?: string; headers?: Record<string, string>; body?: string; cookie?: string } = {},
): NextRequest {
  const headers = new Headers(init.headers);
  if (init.cookie !== undefined) {
    headers.set("cookie", init.cookie);
  }
  return new NextRequest(url, {
    method: init.method ?? "GET",
    headers,
    ...(init.body === undefined ? {} : { body: init.body }),
  });
}

export function askRequest(
  appUrl: string,
  body: unknown,
  init: { cookie?: string; headers?: Record<string, string> } = {},
): NextRequest {
  return request(`${appUrl}/api/ask`, {
    method: "POST",
    headers: { "content-type": "application/json", ...init.headers },
    body: JSON.stringify(body),
    ...(init.cookie === undefined ? {} : { cookie: init.cookie }),
  });
}

/** The agent's answer to the question every role asks (tests/integration/test_agent_e2e.py). */
export function agentAnswer(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    status: "answered",
    answer: "The top patients by charges are in the table.",
    queries: [
      {
        tool: "run_sql",
        submitted: "SELECT patient_key, round(sum(charges), 2) AS charges FROM claims GROUP BY patient_key ORDER BY charges DESC LIMIT 5",
        executed_sql: "SELECT patient_key, round(sum(charges), 2) AS charges FROM v_analyst.claims GROUP BY patient_key ORDER BY charges DESC LIMIT 5",
        row_count: 2,
        truncated: false,
        suppressed_cells: 0,
        refused: null,
      },
    ],
    table: {
      columns: [
        { name: "patient_key", type: "integer" },
        { name: "charges", type: "numeric" },
      ],
      rows: [
        [101, "1534.20"],
        [102, "1200.00"],
      ],
      row_count: 2,
      truncated: false,
    },
    metric: null,
    checks: { filtered: [], unsupported_numbers: [] },
    trace_id: TRACE_ID,
    request_id: "a1b2c3d4e5f60718293a4b5c6d7e8f90",
    usage: {
      calls: 3,
      input_tokens: 1200,
      cached_tokens: 0,
      output_tokens: 90,
      reasoning_tokens: 0,
      replayed_calls: 0,
      cost_usd: "0.0004",
      models: ["test-model"],
    },
    ...overrides,
  };
}

/** The agent's trace for TRACE_ID, in the contract's shape. */
export function agentTrace(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    trace_id: TRACE_ID,
    spans: [
      {
        span_id: "00f067aa0ba902b7",
        parent_id: null,
        name: "agent.ask",
        kind: "graph",
        start: "2026-12-04T12:00:00Z",
        duration_ms: 1520.4,
        attributes: { "claimlens.role": "analyst", "claimlens.status": "answered" },
      },
      {
        span_id: "53995c3f42cd8ad8",
        parent_id: "00f067aa0ba902b7",
        name: "tool.run_sql",
        kind: "tool",
        start: "2026-12-04T12:00:01Z",
        duration_ms: 210,
        attributes: { "claimlens.tool": "run_sql", "claimlens.rows": 2, "claimlens.truncated": false },
      },
    ],
    request_id: "0f1e2d3c4b5a69788796a5b4c3d2e1f0",
    ...overrides,
  };
}

/** Everything a response shows its client: status, headers and body. */
export async function visible(response: Response): Promise<string> {
  const headers = [...response.headers.entries()].map(([name, value]) => `${name}: ${value}`);
  return [String(response.status), ...headers, await response.text()].join("\n");
}
