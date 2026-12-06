import { describe, expect, it } from "vitest";

import { GET as devLogin } from "@/app/api/auth/dev-login/route";
import { loadConfig } from "@/lib/config";
import { devLoginAllowed } from "@/lib/dev-login";
import { openSession } from "@/lib/session";

import { cognitoEnv, DEV_ISSUER, devEnv, LOCAL_APP, SECRET } from "./support/env";
import { fakeFetch, json, request, TOKEN } from "./support/http";

// The dev issuer mints a token for any role on request, so the web uses it only when it
// runs on this machine: AUTH_MODE=dev and an http APP_URL on localhost or 127.0.0.1
// (docs/plans/phase-7.md, section 1.5).

function cookieValue(response: Response): string | undefined {
  const header = response.headers.get("set-cookie") ?? "";
  return /^cl_session=([^;]*)/.exec(header)?.[1];
}

describe("devLoginAllowed", () => {
  it.each(["http://localhost:3001", "http://127.0.0.1:3000", "http://localhost"])(
    "allows dev login at %s",
    (appUrl) => {
      devEnv({ APP_URL: appUrl });
      expect(devLoginAllowed(loadConfig())).toBe(true);
    },
  );

  it.each([
    ["https on localhost", "https://localhost:3001"],
    ["a public host", "http://claimlens.example.com"],
    ["a host that starts with localhost", "http://localhost.example.com"],
    ["CloudFront", "https://d111111abcdef8.cloudfront.net"],
    ["IPv6 loopback", "http://[::1]:3001"],
    ["every interface", "http://0.0.0.0:3001"],
    ["another loopback address", "http://127.0.0.2:3001"],
  ])("refuses dev login on %s", (_label, appUrl) => {
    devEnv({ APP_URL: appUrl });
    expect(devLoginAllowed(loadConfig())).toBe(false);
  });

  it("refuses dev login in cognito mode, even on localhost", () => {
    cognitoEnv({ APP_URL: "http://localhost:3001" });
    expect(devLoginAllowed(loadConfig())).toBe(false);
  });
});

describe("GET /api/auth/dev-login", () => {
  it("gets a token for the role from the dev issuer and keeps it in the session cookie", async () => {
    devEnv();
    const fake = fakeFetch(() => json({ access_token: TOKEN, token_type: "Bearer", expires_in: 1800 }));
    const response = await devLogin(request(`${LOCAL_APP}/api/auth/dev-login?role=analyst`));

    expect(fake.sent).toHaveLength(1);
    const sent = fake.sent[0];
    expect(sent?.url).toBe(`${DEV_ISSUER}/token`);
    expect(sent?.method).toBe("POST");
    expect(sent?.headers.get("content-type")).toBe("application/json");
    expect(JSON.parse(sent?.body ?? "null")).toEqual({ role: "analyst" });

    expect(response.status).toBe(303);
    expect(response.headers.get("location")).toBe(`${LOCAL_APP}/ask`);
    const opened = await openSession(cookieValue(response), SECRET);
    expect(opened).toMatchObject({ token: TOKEN, role: "analyst", mode: "dev" });
  });

  it.each([
    ["APP_URL is not local", { APP_URL: "https://d111111abcdef8.cloudfront.net" }],
    ["APP_URL is https on localhost", { APP_URL: "https://localhost:3001" }],
  ])("is refused when %s, without asking the issuer", async (_label, overrides) => {
    devEnv(overrides);
    const fake = fakeFetch(() => json({ access_token: TOKEN, token_type: "Bearer", expires_in: 1800 }));
    const response = await devLogin(request("https://d111111abcdef8.cloudfront.net/api/auth/dev-login?role=analyst"));
    expect(response.status).toBe(403);
    expect(fake.sent).toHaveLength(0);
    expect(response.headers.get("set-cookie")).toBeNull();
  });

  it("is refused in cognito mode, without asking the issuer", async () => {
    cognitoEnv({ APP_URL: "http://localhost:3001", DEV_ISSUER_URL: DEV_ISSUER });
    const fake = fakeFetch(() => json({ access_token: TOKEN, token_type: "Bearer", expires_in: 1800 }));
    const response = await devLogin(request(`${LOCAL_APP}/api/auth/dev-login?role=analyst`));
    expect(response.status).toBe(403);
    expect(fake.sent).toHaveLength(0);
    expect(response.headers.get("set-cookie")).toBeNull();
  });

  it.each(["admin", "", "Analyst"])("refuses the role %j without asking the issuer", async (role) => {
    devEnv();
    const fake = fakeFetch(() => json({ access_token: TOKEN, token_type: "Bearer", expires_in: 1800 }));
    const response = await devLogin(request(`${LOCAL_APP}/api/auth/dev-login?role=${encodeURIComponent(role)}`));
    expect(response.status).toBe(400);
    expect(fake.sent).toHaveLength(0);
  });

  it("sends the user back to the login page when the issuer refuses", async () => {
    devEnv();
    fakeFetch(() => json({ error: "unknown role" }, 400));
    const response = await devLogin(request(`${LOCAL_APP}/api/auth/dev-login?role=sales`));
    expect(response.status).toBe(303);
    expect(response.headers.get("location")).toBe(`${LOCAL_APP}/login?error=issuer`);
    expect(response.headers.get("set-cookie")).toBeNull();
  });
});
