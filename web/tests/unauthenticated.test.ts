import { describe, expect, it } from "vitest";

import { POST as ask } from "@/app/api/ask/route";
import { GET as healthz } from "@/app/api/healthz/route";
import { GET as currentSession } from "@/app/api/session/route";
import { GET as trace } from "@/app/api/traces/[id]/route";
import { sealSession } from "@/lib/session";

import { CLOUD_APP, cognitoEnv, devEnv, LOCAL_APP, OTHER_SECRET } from "./support/env";
import {
  agentAnswer,
  askRequest,
  fakeFetch,
  json,
  request,
  sessionCookie,
  TOKEN,
  TRACE_ID,
} from "./support/http";

// Nothing but the health check answers without a session, and nothing reaches the agent
// without one (docs/plans/phase-7.md, section 9).

const QUESTION = { question: "Who are the top five patients by charges?" };

function params(id: string): { params: Promise<{ id: string }> } {
  return { params: Promise.resolve({ id }) };
}

async function expectLoginNeeded(response: Response): Promise<void> {
  expect(response.status).toBe(401);
  expect(response.headers.get("content-type")).toContain("application/json");
  expect(response.headers.get("cache-control")).toBe("no-store");
  const body = (await response.json()) as { error: { code: string; message: string }; login: string };
  expect(body.error.code).toBe("unauthorized");
  expect(body.error.message).toMatch(/log in/i);
  expect(body.login).toBe("/login");
}

describe("without a session", () => {
  it("POST /api/ask is 401 and the agent is never called", async () => {
    devEnv();
    const fake = fakeFetch(() => json(agentAnswer()));
    await expectLoginNeeded(await ask(askRequest(LOCAL_APP, QUESTION)));
    expect(fake.sent).toHaveLength(0);
  });

  it("GET /api/traces/[id] is 401 and the agent is never called", async () => {
    devEnv();
    const fake = fakeFetch(() => json({}));
    await expectLoginNeeded(await trace(request(`${LOCAL_APP}/api/traces/${TRACE_ID}`), params(TRACE_ID)));
    expect(fake.sent).toHaveLength(0);
  });

  it("GET /api/session is 401", async () => {
    devEnv();
    await expectLoginNeeded(await currentSession(request(`${LOCAL_APP}/api/session`)));
  });

  it("GET /api/healthz still answers 200", async () => {
    devEnv();
    const response = await healthz();
    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({ status: "ok" });
  });
});

describe("with a session that does not hold", () => {
  it("a cookie sealed with another secret is no session", async () => {
    devEnv();
    const fake = fakeFetch(() => json(agentAnswer()));
    const forged = await sealSession(
      { token: TOKEN, expiresAt: Math.floor(Date.now() / 1000) + 600, subject: "x", role: "analyst", mode: "dev" },
      OTHER_SECRET,
    );
    await expectLoginNeeded(await ask(askRequest(LOCAL_APP, QUESTION, { cookie: `cl_session=${forged}` })));
    expect(fake.sent).toHaveLength(0);
  });

  it("an expired session is no session", async () => {
    devEnv();
    const fake = fakeFetch(() => json(agentAnswer()));
    const cookie = await sessionCookie({ expiresAt: Math.floor(Date.now() / 1000) - 5 });
    await expectLoginNeeded(await ask(askRequest(LOCAL_APP, QUESTION, { cookie })));
    expect(fake.sent).toHaveLength(0);
  });

  it("a session from dev mode is no session in cognito mode", async () => {
    devEnv();
    const devCookie = (await sessionCookie()).replace(/^cl_session=/, "__Host-cl_session=");
    cognitoEnv();
    const fake = fakeFetch(() => json(agentAnswer()));
    await expectLoginNeeded(await ask(askRequest(CLOUD_APP, QUESTION, { cookie: devCookie })));
    expect(fake.sent).toHaveLength(0);
  });

  it("a session cookie under the http name is not read on https", async () => {
    cognitoEnv();
    const cookie = (await sessionCookie()).replace(/^__Host-cl_session=/, "cl_session=");
    const fake = fakeFetch(() => json(agentAnswer()));
    await expectLoginNeeded(await ask(askRequest(CLOUD_APP, QUESTION, { cookie })));
    expect(fake.sent).toHaveLength(0);
  });

  it("when the agent refuses the token, the session is cleared and the user sent to log in", async () => {
    devEnv();
    fakeFetch(() =>
      json({ error: { code: "invalid_token", message: "The bearer token is not valid." }, request_id: "r1" }, 401),
    );
    const response = await ask(askRequest(LOCAL_APP, QUESTION, { cookie: await sessionCookie() }));
    expect(response.status).toBe(401);
    const body = (await response.json()) as { login: string; error: { code: string } };
    expect(body.login).toBe("/login?error=expired");
    expect(body.error.code).toBe("unauthorized");
    expect(response.headers.get("set-cookie") ?? "").toMatch(/^cl_session=;.*(Max-Age=0|Expires=Thu, 01 Jan 1970)/i);
  });
});
