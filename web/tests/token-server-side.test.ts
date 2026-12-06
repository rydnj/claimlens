import { describe, expect, it } from "vitest";

import { POST as ask } from "@/app/api/ask/route";
import { GET as callback } from "@/app/api/auth/callback/route";
import { GET as devLogin } from "@/app/api/auth/dev-login/route";
import { GET as logout } from "@/app/api/auth/logout/route";
import { GET as healthz } from "@/app/api/healthz/route";
import { GET as currentSession } from "@/app/api/session/route";
import { GET as trace } from "@/app/api/traces/[id]/route";
import { sealPending } from "@/lib/session";

import { discovery, pool } from "./support/cognito";
import { AGENT, CLOUD_APP, cognitoEnv, devEnv, LOCAL_APP, SECRET } from "./support/env";
import {
  agentAnswer,
  agentTrace,
  askRequest,
  fakeFetch,
  json,
  request,
  sessionCookie,
  TOKEN,
  TRACE_ID,
  visible,
} from "./support/http";

// The access token stays on the server: the browser holds only the sealed cookie, and no
// route returns the token, in a body or a header, whatever the agent sends back
// (docs/plans/phase-7.md, section 3).

const JWT_SHAPE = /eyJ[A-Za-z0-9_-]{2,}\.eyJ[A-Za-z0-9_-]{2,}\.[A-Za-z0-9_-]+/;

function expectNoToken(shown: string, token: string = TOKEN): void {
  for (const piece of [token, ...token.split(".")]) {
    expect(shown).not.toContain(piece);
  }
  expect(shown).not.toMatch(JWT_SHAPE);
}

function params(id: string): { params: Promise<{ id: string }> } {
  return { params: Promise.resolve({ id }) };
}

describe("the token never leaves the server", () => {
  it("POST /api/ask sends the token to the agent and returns the answer without it", async () => {
    devEnv();
    const fake = fakeFetch(() => json(agentAnswer({ debug: TOKEN, token: TOKEN })));
    const response = await ask(
      askRequest(LOCAL_APP, { question: "Who are the top five patients by charges?" }, { cookie: await sessionCookie() }),
    );
    expect(response.status).toBe(200);
    expect(fake.sent[0]?.url).toBe(`${AGENT}/v1/ask`);
    expect(fake.sent[0]?.headers.get("authorization")).toBe(`Bearer ${TOKEN}`);
    const shown = await visible(response);
    expectNoToken(shown);
    const body = JSON.parse(shown.slice(shown.lastIndexOf("\n{") + 1)) as Record<string, unknown>;
    expect(Object.keys(body).sort()).toEqual(
      ["answer", "checks", "metric", "queries", "request_id", "status", "table", "trace_id"].sort(),
    );
  });

  it("POST /api/ask shows the web's own message, not the agent's text, for an error", async () => {
    devEnv();
    fakeFetch(() => json({ error: { code: "internal_error", message: `failed with ${TOKEN}` }, request_id: "r2" }, 500));
    const response = await ask(askRequest(LOCAL_APP, { question: "Anything?" }, { cookie: await sessionCookie() }));
    expect(response.status).toBe(500);
    expectNoToken(await visible(response));
  });

  it("GET /api/traces/[id] sends the token to the agent and returns the spans without it", async () => {
    devEnv();
    const fake = fakeFetch(() => json(agentTrace({ token: TOKEN })));
    const response = await trace(
      request(`${LOCAL_APP}/api/traces/${TRACE_ID}`, { cookie: await sessionCookie() }),
      params(TRACE_ID),
    );
    expect(response.status).toBe(200);
    expect(fake.sent[0]?.url).toBe(`${AGENT}/v1/traces/${TRACE_ID}`);
    expect(fake.sent[0]?.headers.get("authorization")).toBe(`Bearer ${TOKEN}`);
    expectNoToken(await visible(response));
  });

  it("GET /api/session tells the role and expiry, never the token or the subject", async () => {
    devEnv();
    const response = await currentSession(request(`${LOCAL_APP}/api/session`, { cookie: await sessionCookie() }));
    expect(response.status).toBe(200);
    const shown = await visible(response);
    expectNoToken(shown);
    expect(shown).not.toContain("test-user");
    const body = JSON.parse(shown.slice(shown.lastIndexOf("\n{") + 1)) as Record<string, unknown>;
    expect(Object.keys(body).sort()).toEqual(["expires_at", "role"]);
    expect(body["role"]).toBe("analyst");
  });

  it("GET /api/auth/dev-login keeps the issuer's token in the sealed cookie only", async () => {
    devEnv();
    fakeFetch(() => json({ access_token: TOKEN, token_type: "Bearer", expires_in: 1800 }));
    const response = await devLogin(request(`${LOCAL_APP}/api/auth/dev-login?role=sales`));
    expect(response.status).toBe(303);
    expectNoToken(await visible(response));
  });

  it("GET /api/auth/callback keeps Cognito's tokens in the sealed cookie only", async () => {
    cognitoEnv();
    const fakePool = await pool();
    const access = await fakePool.access();
    const id = await fakePool.id({ nonce: "n-123" });
    fakeFetch((sent) => {
      if (sent.url.endsWith("/.well-known/openid-configuration")) {
        return json(discovery());
      }
      if (sent.url.endsWith("/.well-known/jwks.json")) {
        return json(fakePool.jwks);
      }
      return json({ access_token: access, id_token: id, refresh_token: "r".repeat(40), token_type: "Bearer", expires_in: 3600 });
    });
    const pending = await sealPending({ verifier: "v".repeat(43), state: "st-123", nonce: "n-123" }, SECRET);
    const response = await callback(
      request(`${CLOUD_APP}/api/auth/callback?code=c-123&state=st-123`, { cookie: `__Host-cl_login=${pending}` }),
    );
    expect(response.status).toBe(303);
    expect(response.headers.get("location")).toBe(`${CLOUD_APP}/ask`);
    const shown = await visible(response);
    expectNoToken(shown, access);
    expectNoToken(shown, id);
    expect(shown).not.toContain("r".repeat(40));
  });

  it("GET /api/auth/logout and GET /api/healthz show no token", async () => {
    devEnv();
    const out = await logout();
    expectNoToken(await visible(out));
    expectNoToken(await visible(await healthz()));
  });
});
