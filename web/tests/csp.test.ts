import { describe, expect, it, vi } from "vitest";

import { proxy } from "@/proxy";

import { CLOUD_APP, cognitoEnv, devEnv, LOCAL_APP } from "./support/env";
import { request } from "./support/http";

// POLICY.md's content security policy plus a per-request nonce for Next.js's own inline
// scripts, frame-ancestors 'none' (docs/plans/phase-7.md, section 3), set before any page
// renders, with the nonce handed to the render.

function policy(nonce: string): string {
  return [
    "default-src 'self'",
    `script-src 'self' 'nonce-${nonce}'`,
    "style-src 'self'",
    "img-src 'self'",
    "connect-src 'self'",
    "frame-ancestors 'none'",
    "base-uri 'none'",
    "form-action 'self'",
  ].join("; ");
}

function nonceOf(response: Response): string {
  const header = response.headers.get("content-security-policy") ?? "";
  const nonce = /'nonce-([^']+)'/.exec(header)?.[1];
  expect(nonce).toBeDefined();
  return nonce ?? "";
}

describe("the proxy's content security policy", () => {
  it("is exactly the policy, with a nonce, on a page", () => {
    devEnv();
    const response = proxy(request(`${LOCAL_APP}/`));
    const nonce = nonceOf(response);
    expect(response.headers.get("content-security-policy")).toBe(policy(nonce));
  });

  it("carries a fresh, unguessable nonce on every request", () => {
    devEnv();
    const nonces = new Set<string>();
    for (let i = 0; i < 20; i += 1) {
      nonces.add(nonceOf(proxy(request(`${LOCAL_APP}/`))));
    }
    expect(nonces.size).toBe(20);
    for (const nonce of nonces) {
      // At least 128 bits, base64.
      expect(nonce).toMatch(/^[A-Za-z0-9+/]{22,}={0,2}$/);
    }
  });

  it("hands the same nonce and policy to the render, replacing any the client sent", () => {
    devEnv();
    const response = proxy(
      request(`${LOCAL_APP}/`, {
        headers: { "x-nonce": "chosen-by-the-client", "content-security-policy": "script-src *" },
      }),
    );
    const nonce = nonceOf(response);
    expect(nonce).not.toBe("chosen-by-the-client");
    expect(response.headers.get("x-middleware-request-x-nonce")).toBe(nonce);
    expect(response.headers.get("x-middleware-request-content-security-policy")).toBe(policy(nonce));
  });

  it("is also set on API routes", () => {
    devEnv();
    const response = proxy(request(`${LOCAL_APP}/api/ask`, { method: "POST" }));
    expect(response.headers.get("content-security-policy")).toBe(policy(nonceOf(response)));
  });

  it("allows eval and inline styles only under next dev, never in production", () => {
    devEnv();
    vi.stubEnv("NODE_ENV", "production");
    const production = proxy(request(`${LOCAL_APP}/`)).headers.get("content-security-policy") ?? "";
    expect(production).not.toContain("unsafe");
    vi.stubEnv("NODE_ENV", "development");
    const development = proxy(request(`${LOCAL_APP}/`)).headers.get("content-security-policy") ?? "";
    expect(development).toContain("'unsafe-eval'");
  });
});

describe("the proxy's other security headers", () => {
  it("sets nosniff and no referrer, and HSTS on https", () => {
    cognitoEnv();
    const response = proxy(request(`${CLOUD_APP}/`));
    expect(response.headers.get("x-content-type-options")).toBe("nosniff");
    expect(response.headers.get("referrer-policy")).toBe("no-referrer");
    expect(response.headers.get("strict-transport-security")).toBe("max-age=63072000; includeSubDomains");
  });

  it("sets no HSTS on http://localhost", () => {
    devEnv();
    const response = proxy(request(`${LOCAL_APP}/`));
    expect(response.headers.get("x-content-type-options")).toBe("nosniff");
    expect(response.headers.get("strict-transport-security")).toBeNull();
  });
});
