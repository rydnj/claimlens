import { randomBytes } from "node:crypto";

import { defineConfig, devices } from "@playwright/test";

// Two ways to run the e2e (docs/plans/phase-7.md, sections 9 and 12):
//
// - Mock mode (the default): Playwright starts e2e/mock/server.mts, a canned agent and dev
//   issuer with no model, and the production build's standalone server in dev login mode.
//   Run `npm run build` first. Nothing leaves this machine and nothing is spent.
// - Against a running stack: set E2E_BASE_URL (for `docker compose up`,
//   http://localhost:3001). Nothing is started; the web must run with AUTH_MODE=dev.
//   Each role's question then costs one real question's model calls.

const external = process.env["E2E_BASE_URL"];
const WEB_PORT = 3100;
const MOCK_PORT = 8199;
const mockOrigin = `http://127.0.0.1:${MOCK_PORT}`;
const webOrigin = `http://127.0.0.1:${WEB_PORT}`;

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: false,
  workers: 1,
  forbidOnly: process.env["CI"] !== undefined,
  retries: 0,
  reporter: [["list"]],
  timeout: external === undefined ? 30_000 : 150_000,
  expect: { timeout: external === undefined ? 10_000 : 120_000 },
  use: {
    baseURL: external ?? webOrigin,
    trace: "retain-on-failure",
    bypassCSP: false,
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer:
    external !== undefined
      ? undefined
      : [
          {
            command: "node e2e/mock/server.mts",
            url: `${mockOrigin}/healthz`,
            env: { MOCK_PORT: String(MOCK_PORT) },
            reuseExistingServer: false,
            stdout: "ignore",
          },
          {
            command: "node scripts/serve-standalone.mts",
            url: `${webOrigin}/api/healthz`,
            env: {
              PORT: String(WEB_PORT),
              HOSTNAME: "127.0.0.1",
              NEXT_TELEMETRY_DISABLED: "1",
              AUTH_MODE: "dev",
              APP_URL: webOrigin,
              SESSION_SECRET: randomBytes(32).toString("hex"),
              AGENT_URL: mockOrigin,
              DEV_ISSUER_URL: mockOrigin,
              LANGFUSE_TRACE_URL: "http://localhost:3000/project/claimlens/traces/",
            },
            reuseExistingServer: false,
            stdout: "ignore",
          },
        ],
});
