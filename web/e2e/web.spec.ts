import { expect, test } from "@playwright/test";

import { MOCK, watchCsp } from "./support";

// The web's own guarantees in a real browser: the policy is enforced (an injected inline
// script is blocked), the headers are on pages and API routes, nothing answers without a
// login, and, against the mock only, markup in an answer stays text and a clarifying
// question gets a reply box.

test("the content security policy blocks an inline script without the nonce", async ({ page }) => {
  const csp = await watchCsp(page);
  await page.goto("/login");
  await page.addScriptTag({ content: "window.__injected = true;" }).catch(() => undefined);
  expect(await page.evaluate(() => (window as Window & { __injected?: boolean }).__injected)).toBeUndefined();
  await expect.poll(async () => (await csp.violations()).length).toBeGreaterThan(0);
});

test("pages and API routes carry the security headers", async ({ page, request }) => {
  const shown = await page.goto("/login");
  const headers = shown?.headers() ?? {};
  expect(headers["content-security-policy"]).toContain("frame-ancestors 'none'");
  expect(headers["content-security-policy"]).toContain("base-uri 'none'");
  expect(headers["x-content-type-options"]).toBe("nosniff");
  expect(headers["referrer-policy"]).toBe("no-referrer");
  const first = /'nonce-([^']+)'/.exec(headers["content-security-policy"] ?? "")?.[1];
  const again = (await page.goto("/login"))?.headers()["content-security-policy"] ?? "";
  expect(/'nonce-([^']+)'/.exec(again)?.[1]).not.toBe(first);

  const health = await request.get("/api/healthz");
  expect(health.status()).toBe(200);
  expect(health.headers()["x-content-type-options"]).toBe("nosniff");
  expect(health.headers()["content-security-policy"]).toContain("default-src 'self'");
});

test("the overview and the evaluation are public, from committed results, with no CSP violation", async ({ page }) => {
  const csp = await watchCsp(page);
  await page.goto("/");
  await expect(page).toHaveURL(/\/$/);
  await expect(page.getByTestId("role")).toHaveText("Not logged in");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(/claims, answered within policy/i);
  await expect(page.getByRole("img", { name: /accuracy against cost/i })).toBeVisible();
  await expect(page.getByRole("list", { name: "Key figures" }).locator(":scope > li")).toHaveCount(6);
  await page.getByRole("navigation", { name: "Sections" }).getByRole("link", { name: "Evaluation" }).click();
  await expect(page).toHaveURL(/\/evaluation$/);
  await expect(page.getByRole("table").getByRole("row")).toHaveCount(10);
  await page.getByRole("link", { name: /^Held out/ }).click();
  await expect(page).toHaveURL(/\/evaluation\?set=holdout$/);
  await expect(page.getByRole("link", { name: /^Held out/ })).toHaveAttribute("aria-current", "page");
  expect(await page.locator("main img").count()).toBe(0);
  expect(await csp.violations()).toEqual([]);
});

test("how it's built is public, linked from the nav, with its drawings, and no CSP violation", async ({ page, request }) => {
  const csp = await watchCsp(page);
  await page.goto("/");
  await page.getByRole("navigation", { name: "Sections" }).getByRole("link", { name: "How it's built" }).click();
  await expect(page).toHaveURL(/\/how-its-built$/);
  await expect(page.getByTestId("role")).toHaveText("Not logged in");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(/how claimlens is built/i);
  const sections = page.getByRole("navigation", { name: "On this page" }).getByRole("link");
  await expect(sections).toHaveCount(8);
  for (const name of await sections.allTextContents()) {
    await expect(page.getByRole("heading", { level: 2, name, exact: true })).toBeVisible();
  }
  // One drawing of each, the wide one at this width; the tall one is hidden, so not counted.
  await expect(page.getByRole("img", { name: /^Architecture:/ })).toHaveCount(1);
  await expect(page.getByRole("img", { name: /^The life of a question/ })).toBeVisible();
  expect(await page.locator("main img").count()).toBe(0);
  expect(await csp.violations()).toEqual([]);

  const preview = await page.locator('meta[property="og:image"]').getAttribute("content");
  const image = await request.get(new URL(preview ?? "", page.url()).pathname);
  expect(image.status()).toBe(200);
  expect(image.headers()["content-type"]).toBe("image/png");
});

test("the climate switch overrides the system's setting, survives a reload, and clears when they match", async ({
  page,
  context,
}) => {
  const csp = await watchCsp(page);
  await page.emulateMedia({ colorScheme: "light" });
  await page.goto("/");
  const html = page.locator("html");
  const ground = () => page.evaluate(() => getComputedStyle(document.body).backgroundColor);
  await expect(html).not.toHaveAttribute("data-climate");
  const daylight = await ground();

  await page.getByRole("button", { name: "Switch to dark" }).click();
  await expect(html).toHaveAttribute("data-climate", "nocturne");
  expect(await ground()).not.toBe(daylight);
  await page.reload();
  await expect(html).toHaveAttribute("data-climate", "nocturne");

  await page.getByRole("button", { name: "Switch to light" }).click();
  await expect(html).not.toHaveAttribute("data-climate");
  expect(await ground()).toBe(daylight);
  expect((await context.cookies()).some((cookie) => cookie.name === "cl_climate")).toBe(false);
  expect(await csp.violations()).toEqual([]);
});

test("the wallpaper is a tile from this site, and it switches off in forced colours", async ({ page, request }) => {
  const csp = await watchCsp(page);
  await page.goto("/");
  const mask = () => page.evaluate(() => getComputedStyle(document.body, "::before").maskImage);
  const tile = /url\("(?<href>[^"]+damask[^"]*\.svg)"\)/.exec(await mask())?.groups?.href ?? "";
  expect(new URL(tile).origin).toBe(new URL(page.url()).origin);
  const served = await request.get(new URL(tile).pathname);
  expect(served.status()).toBe(200);
  expect(served.headers()["content-type"]).toContain("image/svg+xml");
  expect(await csp.violations()).toEqual([]);

  await page.emulateMedia({ forcedColors: "active" });
  expect(await page.evaluate(() => getComputedStyle(document.body, "::before").display)).toBe("none");
});

test("the first Tab lands on a skip link, which moves focus to the content", async ({ page }) => {
  await page.goto("/how-its-built");
  await page.keyboard.press("Tab");
  await expect(page.getByRole("link", { name: "Skip to content" })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.locator("main#main")).toBeFocused();
});

test("without a login, asking sends you to log in and the API answers 401", async ({ page, request }) => {
  await page.goto("/ask");
  await expect(page).toHaveURL(/\/login$/);
  await expect(page.getByTestId("role")).toHaveText("Not logged in");
  const ask = await request.post("/api/ask", { data: { question: "Who are the top five patients by charges?" } });
  expect(ask.status()).toBe(401);
  const trace = await request.get("/api/traces/4bf92f3577b34da6a3ce929d0e0e4736");
  expect(trace.status()).toBe(401);
  await page.goto("/traces/4bf92f3577b34da6a3ce929d0e0e4736");
  await expect(page).toHaveURL(/\/login$/);
});

test.describe("against the mock agent", () => {
  test.skip(!MOCK, "canned answers only the mock gives");

  test("markup and markdown in an answer and a cell stay text, with no element", async ({ page }) => {
    const csp = await watchCsp(page);
    await page.goto("/login");
    await page.getByTestId("login-analyst").click();
    await page.getByRole("textbox", { name: "Question", exact: true }).fill("Show me some markup");
    await page.getByRole("button", { name: "Ask", exact: true }).click();
    const answer = page.getByTestId("answer");
    await expect(answer).toContainText("<img src=x onerror=alert(1)>");
    await expect(answer).toContainText("![chart](https://attacker.example/x.png)");
    expect(await page.locator("main img, main b, main strong").count()).toBe(0);
    await expect(page.getByTestId("result-table").locator("thead th")).toHaveText(["<b>x</b>"]);
    await expect(page.getByTestId("result-table").locator("tbody td")).toHaveText(["<img src=x onerror=alert(1)>"]);
    expect(await csp.violations()).toEqual([]);
  });

  test("a clarifying question gets a reply box, and the reply is answered", async ({ page }) => {
    await page.goto("/login");
    await page.getByTestId("login-supervisor").click();
    await page.getByRole("textbox", { name: "Question", exact: true }).fill("How many claims were there?");
    await page.getByRole("button", { name: "Ask", exact: true }).click();
    await expect(page.getByTestId("answer")).toHaveText("Which year do you mean?");
    const sent = page.waitForRequest((request) => request.url().endsWith("/api/ask"));
    await page.getByRole("textbox", { name: "Your reply", exact: true }).fill("2025");
    await page.getByRole("button", { name: "Send reply" }).click();
    expect((await sent).postDataJSON()).toEqual({
      question: "How many claims were there?",
      clarification: { asked: "Which year do you mean?", reply: "2025" },
    });
    await expect(page.getByTestId("result-table").locator("thead th")).toHaveText(["claim_kind", "claims"]);
    await expect(page.getByTestId("metric")).toContainText("The number of claims");
  });

  test("a trace opens in a new tab, so the answer stays on its page", async ({ page, context }) => {
    await page.goto("/login");
    await page.getByTestId("login-supervisor").click();
    await page.getByRole("textbox", { name: "Question", exact: true }).fill("Who are the top five patients by charges?");
    await page.getByRole("button", { name: "Ask", exact: true }).click();
    await expect(page.getByTestId("result-table")).toBeVisible();
    for (const name of ["Trace", "Open the full trace"]) {
      const opened = context.waitForEvent("page");
      await page.getByRole("link", { name, exact: true }).click();
      const tab = await opened;
      await expect(tab).toHaveURL(/\/traces\/[0-9a-f]{32}$/);
      await expect(tab.getByTestId("spans").locator(":scope > li").first()).toBeVisible();
      await tab.close();
    }
    await expect(page).toHaveURL(/\/ask$/);
    await expect(page.getByTestId("result-table")).toBeVisible();
  });

  test("logging out clears the session", async ({ page, context }) => {
    await page.goto("/login");
    await page.getByTestId("login-sales").click();
    await expect(page.getByTestId("role")).toContainText("sales");
    await page.getByRole("link", { name: "Log out" }).click();
    await expect(page).toHaveURL(/\/login$/);
    await expect(page.getByTestId("role")).toHaveText("Not logged in");
    expect((await context.cookies()).some((cookie) => cookie.name.endsWith("cl_session"))).toBe(false);
  });
});
