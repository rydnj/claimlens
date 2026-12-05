import { decodeJwt, decodeProtectedHeader } from "jose";
import { NextResponse } from "next/server";
import { describe, expect, it } from "vitest";

import { ConfigError, loadConfig } from "@/lib/config";
import {
  openPending,
  openSession,
  readSession,
  sealPending,
  sealSession,
  setSessionCookie,
  clearSessionCookie,
  sessionCookieName,
  type Session,
} from "@/lib/session";

import { cognitoEnv, devEnv, OTHER_SECRET, SECRET } from "./support/env";
import { request, TOKEN } from "./support/http";

// The session is an encrypted cookie the browser cannot read (docs/plans/phase-7.md,
// section 3): httpOnly, Secure on https, SameSite=Lax, and only valid until the token
// inside it expires.

const NOW = 1_800_000_000;

function session(overrides: Partial<Session> = {}): Session {
  return {
    token: TOKEN,
    expiresAt: NOW + 1800,
    subject: "3f6b2c9e-test-subject",
    role: "supervisor",
    mode: "cognito",
    ...overrides,
  };
}

function setCookieHeader(response: Response): string {
  const header = response.headers.get("set-cookie");
  expect(header).not.toBeNull();
  return header ?? "";
}

describe("the sealed session", () => {
  it("is a JWE encrypted with a key from SESSION_SECRET, not a readable token", async () => {
    const sealed = await sealSession(session(), SECRET);
    expect(sealed.split(".")).toHaveLength(5);
    expect(decodeProtectedHeader(sealed)).toMatchObject({ alg: "dir", enc: "A256GCM" });
    expect(() => decodeJwt(sealed)).toThrow();
  });

  it("holds no part of the token, the subject or the role in clear", async () => {
    const sealed = await sealSession(session(), SECRET);
    for (const secret of [TOKEN, ...TOKEN.split("."), "3f6b2c9e-test-subject", "supervisor"]) {
      expect(sealed).not.toContain(secret);
      expect(sealed).not.toContain(Buffer.from(secret).toString("base64url"));
    }
  });

  it("opens with the same secret to the same session", async () => {
    const sealed = await sealSession(session(), SECRET);
    expect(await openSession(sealed, SECRET, NOW)).toEqual(session());
  });

  it("is sealed afresh each time, so two seals of one session differ", async () => {
    expect(await sealSession(session(), SECRET)).not.toBe(await sealSession(session(), SECRET));
  });

  it("does not open with another secret", async () => {
    const sealed = await sealSession(session(), SECRET);
    expect(await openSession(sealed, OTHER_SECRET, NOW)).toBeNull();
  });

  it("does not open once changed", async () => {
    const sealed = await sealSession(session(), SECRET);
    const parts = sealed.split(".");
    const ciphertext = parts[3] ?? "";
    const flipped = (ciphertext[0] === "A" ? "B" : "A") + ciphertext.slice(1);
    parts[3] = flipped;
    expect(await openSession(parts.join("."), SECRET, NOW)).toBeNull();
    expect(await openSession(`${sealed}x`, SECRET, NOW)).toBeNull();
  });

  it("does not open once the token inside it has expired", async () => {
    const sealed = await sealSession(session({ expiresAt: NOW + 60 }), SECRET);
    expect(await openSession(sealed, SECRET, NOW + 59)).not.toBeNull();
    expect(await openSession(sealed, SECRET, NOW + 61)).toBeNull();
  });

  it("does not open from nothing or from junk", async () => {
    expect(await openSession(undefined, SECRET, NOW)).toBeNull();
    expect(await openSession("", SECRET, NOW)).toBeNull();
    expect(await openSession("not.a.sealed.session.value", SECRET, NOW)).toBeNull();
  });

  it("is not accepted as a pending login, nor a pending login as a session", async () => {
    const sealed = await sealSession(session(), SECRET);
    expect(await openPending(sealed, SECRET)).toBeNull();
    const pending = await sealPending({ verifier: "v".repeat(43), state: "s", nonce: "n" }, SECRET);
    expect(await openSession(pending, SECRET)).toBeNull();
  });

  it("refuses a short SESSION_SECRET", () => {
    devEnv({ SESSION_SECRET: "too-short" });
    expect(() => loadConfig()).toThrow(ConfigError);
  });
});

describe("the session cookie", () => {
  it("is httpOnly, Secure, SameSite=Lax, host-only and lasts as long as the token, on https", async () => {
    cognitoEnv();
    const config = loadConfig();
    const response = NextResponse.json({});
    const expiresAt = Math.floor(Date.now() / 1000) + 1800;
    await setSessionCookie(response, session({ expiresAt }), config);
    const cookie = setCookieHeader(response);
    expect(cookie).toMatch(/^__Host-cl_session=/);
    expect(cookie).toMatch(/;\s*HttpOnly/i);
    expect(cookie).toMatch(/;\s*Secure/i);
    expect(cookie).toMatch(/;\s*SameSite=Lax/i);
    expect(cookie).toMatch(/;\s*Path=\/(;|$)/);
    expect(cookie).not.toMatch(/;\s*Domain=/i);
    const maxAge = Number(/Max-Age=(\d+)/i.exec(cookie)?.[1]);
    expect(maxAge).toBeGreaterThan(1790);
    expect(maxAge).toBeLessThanOrEqual(1800);
    expect(cookie).not.toContain(TOKEN);
  });

  it("is httpOnly and SameSite=Lax but not Secure on http://localhost", async () => {
    devEnv();
    const config = loadConfig();
    const response = NextResponse.json({});
    await setSessionCookie(response, session({ mode: "dev", expiresAt: Math.floor(Date.now() / 1000) + 600 }), config);
    const cookie = setCookieHeader(response);
    expect(cookie).toMatch(/^cl_session=/);
    expect(cookie).toMatch(/;\s*HttpOnly/i);
    expect(cookie).toMatch(/;\s*SameSite=Lax/i);
    expect(cookie).not.toMatch(/;\s*Secure/i);
  });

  it("is named for the scheme", () => {
    expect(sessionCookieName(true)).toBe("__Host-cl_session");
    expect(sessionCookieName(false)).toBe("cl_session");
  });

  it("reads back from a request, and only in the mode that wrote it", async () => {
    cognitoEnv();
    const config = loadConfig();
    const expiresAt = Math.floor(Date.now() / 1000) + 1800;
    const cookie = `__Host-cl_session=${await sealSession(session({ expiresAt }), SECRET)}`;
    const found = await readSession(request("https://d111111abcdef8.cloudfront.net/", { cookie }), config);
    expect(found?.role).toBe("supervisor");
    const devSession = `__Host-cl_session=${await sealSession(session({ expiresAt, mode: "dev" }), SECRET)}`;
    expect(await readSession(request("https://d111111abcdef8.cloudfront.net/", { cookie: devSession }), config)).toBeNull();
  });

  it("is cleared with an expired cookie of the same name and flags", () => {
    cognitoEnv();
    const response = NextResponse.json({});
    clearSessionCookie(response, loadConfig());
    const cookie = setCookieHeader(response);
    expect(cookie).toMatch(/^__Host-cl_session=;/);
    expect(cookie).toMatch(/Max-Age=0|Expires=Thu, 01 Jan 1970/i);
    expect(cookie).toMatch(/;\s*Secure/i);
    expect(cookie).toMatch(/;\s*Path=\//);
  });
});
