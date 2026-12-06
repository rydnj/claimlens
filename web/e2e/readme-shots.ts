import { join } from "node:path";

import { expect, type Locator, type Page, test } from "@playwright/test";

// Not a test: the README's screenshots, run only by playwright.shots.config.ts, against the
// mock agent. The overview, evaluation and how-it's-built pages show committed results; the
// answer is the mock's canned one, which the README says.

const OUT = join(__dirname, "..", "..", "docs", "images");

/** Scrolls so the element sits just under the sticky header. */
async function scrollUnderHeader(page: Page, element: Locator): Promise<void> {
  await element.evaluate((node) => {
    const header = document.querySelector("header")?.getBoundingClientRect().height ?? 0;
    window.scrollTo(0, node.getBoundingClientRect().top + window.scrollY - header - 16);
  });
}

test("the overview", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("list", { name: "Key figures" })).toBeVisible();
  await page.screenshot({ path: join(OUT, "overview.png") });
});

test("an answer, with its chart, checks and trace", async ({ page }) => {
  await page.goto("/login");
  await page.getByTestId("login-supervisor").click();
  await expect(page).toHaveURL(/\/ask$/);
  await page.getByRole("textbox", { name: "Question", exact: true }).fill("Who are the top five patients by charges?");
  await page.getByRole("button", { name: "Ask", exact: true }).click();
  await expect(page.getByTestId("result-table")).toBeVisible();
  await scrollUnderHeader(page, page.getByRole("heading", { name: "Your question" }));
  await page.screenshot({ path: join(OUT, "answer.png") });
});

test("the evaluation", async ({ page }) => {
  await page.goto("/evaluation");
  await expect(page.getByRole("table")).toBeVisible();
  await page.screenshot({ path: join(OUT, "evaluation.png") });
});

test("how it's built: the architecture", async ({ page }) => {
  await page.goto("/how-its-built");
  const drawing = page.getByRole("img", { name: /^Architecture:/ });
  await expect(drawing).toBeVisible();
  // A still image cannot be hovered, so its hint goes.
  await page.locator("#architecture [class*='hoverHint']").evaluateAll((hints) => hints.forEach((hint) => hint.remove()));
  const section = page.locator("#architecture");
  await scrollUnderHeader(page, section);
  const top = await section.boundingBox();
  const list = await page.getByRole("list", { name: "Components" }).boundingBox();
  if (top === null || list === null) {
    throw new Error("the architecture section is not laid out");
  }
  // The section's heading and its drawing, down to just above the component list.
  await page.screenshot({
    path: join(OUT, "how-its-built.png"),
    clip: { x: top.x, y: top.y, width: top.width, height: list.y - 4 - top.y },
  });
});
