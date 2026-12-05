import type { Page } from "@playwright/test";

// What the e2e watches in the browser: content security policy violations, reported both
// as the document's securitypolicyviolation events and as Chromium's console messages.

export const JWT_SHAPE = /eyJ[A-Za-z0-9_-]{2,}\.eyJ[A-Za-z0-9_-]{2,}\.[A-Za-z0-9_-]+/;

export const MOCK = process.env["E2E_BASE_URL"] === undefined;

declare global {
  interface Window {
    __cspViolations?: string[];
  }
}

export interface CspWatch {
  /** Every violation seen so far: console messages, then the current document's events. */
  violations: () => Promise<string[]>;
}

export async function watchCsp(page: Page): Promise<CspWatch> {
  const fromConsole: string[] = [];
  page.on("console", (message) => {
    if (/content security policy/i.test(message.text())) {
      fromConsole.push(message.text());
    }
  });
  // Added before any of the page's own scripts run, through the DevTools protocol, which
  // the page's policy does not govern.
  await page.addInitScript(() => {
    window.__cspViolations = [];
    document.addEventListener("securitypolicyviolation", (event) => {
      window.__cspViolations?.push(`${event.effectiveDirective} blocked ${event.blockedURI || "inline"}`);
    });
  });
  return {
    violations: async () => [...fromConsole, ...(await page.evaluate(() => window.__cspViolations ?? []))],
  };
}
