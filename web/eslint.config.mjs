import { defineConfig, globalIgnores } from "eslint/config";
import nextVitals from "eslint-config-next/core-web-vitals";
import nextTs from "eslint-config-next/typescript";

// POLICY.md section 7 and docs/plans/phase-7.md section 3: answers, cells, column names
// and SQL always render as text, so no markup may be injected; the content security
// policy allows no inline styles; and no font is fetched from anywhere.
export default defineConfig([
  ...nextVitals,
  ...nextTs,
  {
    rules: {
      "react/no-danger": "error",
      "react/forbid-dom-props": ["error", { forbid: ["style"] }],
      "react/forbid-component-props": ["error", { forbid: ["style"] }],
      "no-restricted-imports": [
        "error",
        {
          patterns: [
            { group: ["next/font", "next/font/*"], message: "No web fonts: the CSP allows none." },
          ],
        },
      ],
    },
  },
  {
    // The link-preview image only: ImageResponse lays out with inline styles, which become
    // pixels in a PNG at build time, never markup a browser runs, so the CSP is not involved.
    files: ["app/opengraph-image.tsx"],
    rules: {
      "react/forbid-dom-props": "off",
    },
  },
  globalIgnores([
    ".next/**",
    "out/**",
    "build/**",
    "next-env.d.ts",
    "test-results/**",
    "playwright-report/**",
  ]),
]);
