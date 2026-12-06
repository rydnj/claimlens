import { createHash } from "node:crypto";

import { describe, expect, it } from "vitest";

import { GET as callback } from "@/app/api/auth/callback/route";
import { GET as login } from "@/app/api/auth/login/route";
import { GET as logout } from "@/app/api/auth/logout/route";
import { openPending, openSession, sealPending } from "@/lib/session";

import { discovery, pool, SUBJECT, type Pool } from "./support/cognito";
import { CLIENT_ID, CLOUD_APP, COGNITO_DOMAIN, cognitoEnv, devEnv, LOCAL_APP, SECRET } from "./support/env";
import { fakeFetch, json, request, type FakeFetch } from "./support/http";

// Cognito's hosted login: the code flow with PKCE from a public client (no secret), scope
// "openid claimlens/query", back to <APP_URL>/api/auth/callback; the role from
// cognito:groups, exactly one of the three, or the login is refused
// (docs/plans/phase-7.md, sections 1 and 3).

const VERIFIER = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk";
const STATE = "af0ifjsldkj";
const NONCE = "n-0S6_WzA2Mj";

function setCookies(response: Response): string[] {
  return response.headers.getSetCookie();
}

function cookieValue(response: Response, name: string): string | undefined {
  for (const cookie of setCookies(response)) {
    const match = new RegExp(`^${name.replace(/[$]/g, "\\$&")}=([^;]*)`).exec(cookie);
    if (match) {
      return match[1];
    }
  }
  return undefined;
}

function cognito(fakePool: Pool, tokens: () => Promise<Record<string, unknown>>): FakeFetch {
  return fakeFetch(async (sent) => {
    if (sent.url.endsWith("/.well-known/openid-configuration")) {
      return json(discovery());
    }
    if (sent.url.endsWith("/.well-known/jwks.json")) {
      return json(fakePool.jwks);
    }
    if (sent.url === `${COGNITO_DOMAIN}/oauth2/token`) {
      return json(await tokens());
    }
    return json({ error: "unexpected" }, 500);
  });
}

async function pendingCookie(state = STATE): Promise<string> {
  return `__Host-cl_login=${await sealPending({ verifier: VERIFIER, state, nonce: NONCE }, SECRET)}`;
}

function callbackRequest(query: string, cookie: string): ReturnType<typeof request> {
  return request(`${CLOUD_APP}/api/auth/callback?${query}`, { cookie });
}

describe("GET /api/auth/login (cognito mode)", () => {
  it("redirects to Cognito's authorize endpoint with PKCE, the scope and the callback", async () => {
    cognitoEnv();
    const fakePool = await pool();
    cognito(fakePool, async () => ({}));
    const response = await login();

    expect(response.status).toBe(303);
    const target = new URL(response.headers.get("location") ?? "");
    expect(`${target.origin}${target.pathname}`).toBe(`${COGNITO_DOMAIN}/oauth2/authorize`);
    const query = target.searchParams;
    expect(query.get("response_type")).toBe("code");
    expect(query.get("client_id")).toBe(CLIENT_ID);
    expect(query.get("redirect_uri")).toBe(`${CLOUD_APP}/api/auth/callback`);
    expect(query.get("scope")).toBe("openid claimlens/query");
    expect(query.get("code_challenge_method")).toBe("S256");
    expect(query.get("client_secret")).toBeNull();

    const pending = await openPending(cookieValue(response, "__Host-cl_login"), SECRET);
    expect(pending).not.toBeNull();
    expect(query.get("state")).toBe(pending?.state);
    expect(query.get("nonce")).toBe(pending?.nonce);
    const challenge = createHash("sha256").update(pending?.verifier ?? "").digest("base64url");
    expect(query.get("code_challenge")).toBe(challenge);

    const cookie = setCookies(response).find((c) => c.startsWith("__Host-cl_login=")) ?? "";
    expect(cookie).toMatch(/;\s*HttpOnly/i);
    expect(cookie).toMatch(/;\s*Secure/i);
    expect(cookie).toMatch(/;\s*SameSite=Lax/i);
    expect(Number(/Max-Age=(\d+)/i.exec(cookie)?.[1])).toBeLessThanOrEqual(600);
  });

  it("is not offered in dev mode", async () => {
    devEnv();
    const fake = fakeFetch(() => json({}));
    const response = await login();
    expect(response.status).toBe(404);
    expect(fake.sent).toHaveLength(0);
  });
});

describe("GET /api/auth/callback (cognito mode)", () => {
  it("exchanges the code with the verifier, as a public client, and keeps the session", async () => {
    cognitoEnv();
    const fakePool = await pool();
    const access = await fakePool.access({ "cognito:groups": ["analyst"] });
    const fake = cognito(fakePool, async () => ({
      access_token: access,
      id_token: await fakePool.id({ nonce: NONCE, "cognito:groups": ["analyst"] }),
      token_type: "Bearer",
      expires_in: 3600,
    }));
    const response = await callback(callbackRequest(`code=c-1&state=${STATE}`, await pendingCookie()));

    const exchange = fake.sent.find((sent) => sent.url === `${COGNITO_DOMAIN}/oauth2/token`);
    const form = new URLSearchParams(exchange?.body ?? "");
    expect(form.get("grant_type")).toBe("authorization_code");
    expect(form.get("code")).toBe("c-1");
    expect(form.get("code_verifier")).toBe(VERIFIER);
    expect(form.get("redirect_uri")).toBe(`${CLOUD_APP}/api/auth/callback`);
    expect(form.get("client_id")).toBe(CLIENT_ID);
    expect(form.get("client_secret")).toBeNull();
    expect(exchange?.headers.get("authorization")).toBeNull();

    expect(response.status).toBe(303);
    expect(response.headers.get("location")).toBe(`${CLOUD_APP}/ask`);
    const session = await openSession(cookieValue(response, "__Host-cl_session"), SECRET);
    expect(session).toMatchObject({ token: access, role: "analyst", subject: SUBJECT, mode: "cognito" });
    const cleared = setCookies(response).find((c) => c.startsWith("__Host-cl_login=")) ?? "";
    expect(cleared).toMatch(/^__Host-cl_login=;.*(Max-Age=0|Expires=Thu, 01 Jan 1970)/i);
  });

  it.each([
    ["no group", []],
    ["two groups", ["analyst", "sales"]],
    ["an unknown group", ["admins"]],
  ])("refuses a user with %s", async (_label, groups) => {
    cognitoEnv();
    const fakePool = await pool();
    cognito(fakePool, async () => ({
      access_token: await fakePool.access({ "cognito:groups": groups }),
      id_token: await fakePool.id({ nonce: NONCE, "cognito:groups": groups }),
      token_type: "Bearer",
      expires_in: 3600,
    }));
    const response = await callback(callbackRequest(`code=c-1&state=${STATE}`, await pendingCookie()));
    expect(response.status).toBe(303);
    expect(response.headers.get("location")).toBe(`${CLOUD_APP}/login?error=role`);
    expect(cookieValue(response, "__Host-cl_session")).toBeFalsy();
  });

  it("refuses a user with no groups claim at all", async () => {
    cognitoEnv();
    const fakePool = await pool();
    cognito(fakePool, async () => ({
      access_token: await fakePool.access({ "cognito:groups": undefined }),
      id_token: await fakePool.id({ nonce: NONCE }),
      token_type: "Bearer",
      expires_in: 3600,
    }));
    const response = await callback(callbackRequest(`code=c-1&state=${STATE}`, await pendingCookie()));
    expect(response.headers.get("location")).toBe(`${CLOUD_APP}/login?error=role`);
    expect(cookieValue(response, "__Host-cl_session")).toBeFalsy();
  });

  it.each([
    ["an ID token in place of the access token", { token_use: "id" }],
    ["another app client's token", { client_id: "someone-else" }],
    ["a token without the claimlens/query scope", { scope: "openid" }],
  ])("refuses %s", async (_label, claims) => {
    cognitoEnv();
    const fakePool = await pool();
    cognito(fakePool, async () => ({
      access_token: await fakePool.access(claims),
      id_token: await fakePool.id({ nonce: NONCE }),
      token_type: "Bearer",
      expires_in: 3600,
    }));
    const response = await callback(callbackRequest(`code=c-1&state=${STATE}`, await pendingCookie()));
    expect(response.headers.get("location")).toBe(`${CLOUD_APP}/login?error=login_failed`);
    expect(cookieValue(response, "__Host-cl_session")).toBeFalsy();
  });

  it("refuses a callback whose state is not the one sent, before any exchange", async () => {
    cognitoEnv();
    const fakePool = await pool();
    const fake = cognito(fakePool, async () => ({}));
    const response = await callback(callbackRequest("code=c-1&state=forged", await pendingCookie()));
    expect(response.headers.get("location")).toBe(`${CLOUD_APP}/login?error=login_failed`);
    expect(fake.sent.some((sent) => sent.url.endsWith("/oauth2/token"))).toBe(false);
    expect(cookieValue(response, "__Host-cl_session")).toBeFalsy();
  });

  it("refuses a callback without the pending login cookie", async () => {
    cognitoEnv();
    const fakePool = await pool();
    const fake = cognito(fakePool, async () => ({}));
    const response = await callback(callbackRequest(`code=c-1&state=${STATE}`, ""));
    expect(response.headers.get("location")).toBe(`${CLOUD_APP}/login?error=expired`);
    expect(fake.sent.some((sent) => sent.url.endsWith("/oauth2/token"))).toBe(false);
  });

  it("passes on Cognito's own refusal as a plain error", async () => {
    cognitoEnv();
    const fakePool = await pool();
    cognito(fakePool, async () => ({}));
    const response = await callback(callbackRequest("error=access_denied&state=" + STATE, await pendingCookie()));
    expect(response.headers.get("location")).toBe(`${CLOUD_APP}/login?error=denied`);
  });
});

describe("GET /api/auth/logout", () => {
  it("in cognito mode clears the session and logs out of Cognito, back to <APP_URL>/", async () => {
    cognitoEnv();
    const response = await logout();
    expect(response.status).toBe(303);
    const target = new URL(response.headers.get("location") ?? "");
    expect(`${target.origin}${target.pathname}`).toBe(`${COGNITO_DOMAIN}/logout`);
    expect(target.searchParams.get("client_id")).toBe(CLIENT_ID);
    expect(target.searchParams.get("logout_uri")).toBe(`${CLOUD_APP}/`);
    const cleared = setCookies(response).find((c) => c.startsWith("__Host-cl_session=")) ?? "";
    expect(cleared).toMatch(/^__Host-cl_session=;.*(Max-Age=0|Expires=Thu, 01 Jan 1970)/i);
  });

  it("in dev mode clears the session and goes to the login page", async () => {
    devEnv();
    const response = await logout();
    expect(response.status).toBe(303);
    expect(response.headers.get("location")).toBe(`${LOCAL_APP}/login`);
    expect(response.headers.getSetCookie().some((c) => /^cl_session=;/.test(c))).toBe(true);
  });
});
