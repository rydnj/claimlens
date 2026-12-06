import { defineConfig } from "@playwright/test";

import base from "./playwright.config";

// The README's screenshots (docs/images), taken by e2e/readme-shots.ts from the mock agent
// only, so nothing is spent: `npm run build`, then `npm run shots`. The pages are shot by
// night at a laptop's width, at twice the pixels so their text stays sharp.

if (process.env["E2E_BASE_URL"] !== undefined) {
  throw new Error("The screenshots come from the mock agent only: unset E2E_BASE_URL.");
}

export default defineConfig({
  ...base,
  testMatch: "readme-shots.ts",
  projects: [
    {
      name: "shots",
      use: {
        ...base.projects?.[0]?.use,
        viewport: { width: 1280, height: 800 },
        deviceScaleFactor: 2,
        colorScheme: "dark",
      },
    },
  ],
});
