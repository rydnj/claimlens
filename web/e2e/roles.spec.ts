import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";

import { expect, test } from "@playwright/test";

import { JWT_SHAPE, MOCK, watchCsp } from "./support";

// Each role logs in through the dev login, asks the same question, and sees its own
// columns, as text, with no content security policy violation (docs/plans/phase-7.md,
// sections 9 and 12). The question is the one every role asks in
// tests/integration/test_agent_e2e.py (TOP_PATIENTS): a supervisor sees initials, an
// analyst patient keys and never initials, and sales is declined, with no table. The mock
// answers exactly so; a real model may word its answer and name its columns its own way,
// so against a stack the checks are on the identifying columns alone, and sales may also
// get a summary answer, as long as it holds no patient column. A supervisor may also see
// its own patient_key: POLICY.md section 4 gives both trusted roles per-role keyed
// surrogates, unrelated between roles, so only initials tell the two roles apart.

const QUESTION = "Who are the top five patients by charges?";

interface Expected {
  /** The mock's status, and the statuses a real model may give. */
  mock: string;
  real: string[];
  /** Columns the role must see, and columns it must never see. */
  include: string[];
  exclude: string[];
}

const EXPECTED: Record<"sales" | "supervisor" | "analyst", Expected> = {
  sales: { mock: "declined", real: ["declined", "answered"], include: [], exclude: ["initials", "patient_key"] },
  supervisor: { mock: "answered", real: ["answered"], include: ["initials"], exclude: [] },
  analyst: { mock: "answered", real: ["answered"], include: ["patient_key"], exclude: ["initials"] },
};

interface RoleRecord {
  role: string;
  status: string;
  columns: string[] | null;
  rows_shown: number;
  answer_is_text: boolean;
  trace_spans: number;
  csp_violations: number;
  token_in_page: boolean;
}

const records: RoleRecord[] = [];

for (const [role, expected] of Object.entries(EXPECTED)) {
  test(`${role} logs in, asks, and sees its own columns as text, with no CSP violation`, async ({ page, context }) => {
    const csp = await watchCsp(page);
    const shown: string[] = [];
    page.on("response", async (response) => {
      const type = response.headers()["content-type"] ?? "";
      if (/json|html|text\/x-component|javascript/.test(type)) {
        shown.push(await response.text().catch(() => ""));
      }
    });

    const login = await page.goto("/login");
    expect(login?.headers()["content-security-policy"]).toMatch(/script-src 'self' 'nonce-[A-Za-z0-9+/=]+'/);
    await page.getByTestId(`login-${role}`).click();
    await expect(page).toHaveURL(/\/ask$/);
    await expect(page.getByTestId("role")).toContainText(role);

    await page.getByRole("textbox", { name: "Question", exact: true }).fill(QUESTION);
    const asked = page.waitForResponse((response) => response.url().endsWith("/api/ask"));
    await page.getByRole("button", { name: "Ask", exact: true }).click();
    const response = await asked;
    expect(response.status()).toBe(200);
    const body = (await response.json()) as {
      status: string;
      answer: string;
      table: { columns: { name: string }[]; rows: unknown[][] } | null;
      trace_id: string;
    };
    if (MOCK) {
      expect(body.status).toBe(expected.mock);
    } else {
      expect(expected.real).toContain(body.status);
    }

    // The answer shows as the very characters the agent sent, with no element inside.
    const answer = page.getByTestId("answer");
    await expect(answer).toBeVisible();
    const answerText = await answer.evaluate((element) => ({ text: element.textContent, children: element.children.length }));
    expect(answerText).toEqual({ text: body.answer, children: 0 });

    // The table's columns are the role's own.
    let columns: string[] | null = null;
    let rowsShown = 0;
    const table = page.getByTestId("result-table");
    if (body.table === null) {
      expect(expected.include).toEqual([]);
      await expect(table).toHaveCount(0);
    } else {
      expect(MOCK && expected.mock === "declined").toBe(false);
      await expect(table).toBeVisible();
      columns = await table.locator("thead th").allTextContents();
      expect(columns).toEqual(body.table.columns.map((column) => column.name));
      for (const name of expected.include) expect(columns).toContain(name);
      for (const name of expected.exclude) expect(columns).not.toContain(name);
      rowsShown = await table.locator("tbody tr").count();
      expect(rowsShown).toBe(body.table.rows.length);
    }

    // The trace link opens the question's spans in a new tab, so the answer stays. The spans
    // are read here, in this page, where the CSP watch and the token check run, and the role
    // still shows.
    const traceLink = page.getByRole("link", { name: "Trace", exact: true });
    await expect(traceLink).toHaveAttribute("target", "_blank");
    await page.goto((await traceLink.getAttribute("href")) ?? "");
    await expect(page).toHaveURL(new RegExp(`/traces/${body.trace_id}$`));
    await expect(page.getByTestId("role")).toContainText(role);
    const spans = page.getByTestId("spans").locator(":scope > li");
    await expect(spans.first()).toBeVisible();
    const traceSpans = await spans.count();

    // The token never reached the browser: not in any page, payload or script it got, and
    // the session cookie is httpOnly.
    const tokenInPage = shown.some((text) => JWT_SHAPE.test(text)) || JWT_SHAPE.test(await page.content());
    expect(tokenInPage).toBe(false);
    const session = (await context.cookies()).find((cookie) => cookie.name.endsWith("cl_session"));
    expect(session?.httpOnly).toBe(true);
    expect(session?.sameSite).toBe("Lax");

    const violations = await csp.violations();
    expect(violations).toEqual([]);

    records.push({
      role,
      status: body.status,
      columns,
      rows_shown: rowsShown,
      answer_is_text: answerText.children === 0 && answerText.text === body.answer,
      trace_spans: traceSpans,
      csp_violations: violations.length,
      token_in_page: tokenInPage,
    });
  });
}

test.afterAll(() => {
  if (records.length !== Object.keys(EXPECTED).length) {
    return; // a role failed: no record
  }
  const out = join(__dirname, "..", "..", "results", "web");
  mkdirSync(out, { recursive: true });
  const record = {
    what: "The web e2e: each role logs in, asks the same question, sees its own columns as text, with no CSP violation",
    target: MOCK ? "the mock agent and dev issuer (web/e2e/mock/server.mts): canned answers, no model, no database" : "a running stack",
    question: QUESTION,
    browser: "chromium",
    roles: records,
  };
  const name = MOCK ? "e2e_roles_mock.json" : "e2e_roles.json";
  writeFileSync(join(out, name), `${JSON.stringify(record, null, 2)}\n`, "utf-8");
});
