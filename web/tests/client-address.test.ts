import { describe, expect, it } from "vitest";

import { POST as ask } from "@/app/api/ask/route";
import { GET as trace } from "@/app/api/traces/[id]/route";
import { addressFromViewerHeader } from "@/lib/client-address";

import { CLOUD_APP, cognitoEnv, devEnv, LOCAL_APP } from "./support/env";
import { agentAnswer, agentTrace, askRequest, fakeFetch, json, request, sessionCookie, TRACE_ID } from "./support/http";

// Behind CloudFront and the load balancer, the agent sees the web as its peer. The web
// passes on the viewer's address from CloudFront-Viewer-Address, which a viewer cannot
// set, alone and without its port, as X-Forwarded-For (D95; docs/plans/phase-7.md,
// "The contract"). Nothing the browser sends as X-Forwarded-For is passed on.

const QUESTION = { question: "Who are the top five patients by charges?" };

describe("addressFromViewerHeader", () => {
  it.each([
    ["IPv4 and port", "198.51.100.10:46532", "198.51.100.10"],
    ["IPv6 and port", "2001:db8:85a3::8a2e:370:7334:46532", "2001:db8:85a3::8a2e:370:7334"],
    ["full IPv6 and port", "2001:0db8:0000:0000:0000:ff00:0042:8329:443", "2001:0db8:0000:0000:0000:ff00:0042:8329"],
    ["surrounding space", " 203.0.113.7:80 ", "203.0.113.7"],
  ])("reads %s", (_label, header, address) => {
    expect(addressFromViewerHeader(header)).toBe(address);
  });

  it.each([
    ["nothing", null],
    ["an empty header", ""],
    ["no port", "198.51.100.10"],
    ["a port that is not a number", "198.51.100.10:http"],
    ["a list, as X-Forwarded-For would be", "198.51.100.10:1, 203.0.113.7:2"],
    ["a name, not an address", "attacker.example:443"],
    ["an IPv4 address out of range", "300.1.2.3:443"],
    ["brackets around IPv6", "[2001:db8::1]:443"],
  ])("ignores %s", (_label, header) => {
    expect(addressFromViewerHeader(header)).toBeNull();
  });
});

describe("the address the agent is told", () => {
  it("in cognito mode is the viewer's, from CloudFront, on /api/ask and /api/traces", async () => {
    cognitoEnv();
    const fake = fakeFetch((sent) => json(sent.url.endsWith("/v1/ask") ? agentAnswer() : agentTrace()));
    const cookie = await sessionCookie();
    const headers = { "cloudfront-viewer-address": "198.51.100.10:46532", "x-forwarded-for": "6.6.6.6" };
    await ask(askRequest(CLOUD_APP, QUESTION, { cookie, headers }));
    await trace(request(`${CLOUD_APP}/api/traces/${TRACE_ID}`, { cookie, headers }), {
      params: Promise.resolve({ id: TRACE_ID }),
    });
    expect(fake.sent.map((sent) => sent.headers.get("x-forwarded-for"))).toEqual([
      "198.51.100.10",
      "198.51.100.10",
    ]);
  });

  it("in cognito mode without CloudFront's header is not given at all", async () => {
    cognitoEnv();
    const fake = fakeFetch(() => json(agentAnswer()));
    await ask(askRequest(CLOUD_APP, QUESTION, { cookie: await sessionCookie(), headers: { "x-forwarded-for": "6.6.6.6" } }));
    expect(fake.sent[0]?.headers.get("x-forwarded-for")).toBeNull();
  });

  it("in cognito mode with a malformed CloudFront header is not given at all", async () => {
    cognitoEnv();
    const fake = fakeFetch(() => json(agentAnswer()));
    const headers = { "cloudfront-viewer-address": "6.6.6.6, 198.51.100.10:1" };
    await ask(askRequest(CLOUD_APP, QUESTION, { cookie: await sessionCookie(), headers }));
    expect(fake.sent[0]?.headers.get("x-forwarded-for")).toBeNull();
  });

  it("in dev mode is never given, whatever the request carries", async () => {
    devEnv();
    const fake = fakeFetch(() => json(agentAnswer()));
    const headers = { "cloudfront-viewer-address": "198.51.100.10:46532", "x-forwarded-for": "6.6.6.6" };
    await ask(askRequest(LOCAL_APP, QUESTION, { cookie: await sessionCookie(), headers }));
    expect(fake.sent[0]?.headers.get("x-forwarded-for")).toBeNull();
  });
});
