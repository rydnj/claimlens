import "server-only";

import { decodeJwt } from "jose";

import type { WebConfig } from "./config";
import type { Role } from "./roles";
import type { Session } from "./session";

// Local login through the dev issuer (docs/plans/phase-7.md, section 1.5). The issuer
// mints a token for any role it is asked for, so the web uses it only when AUTH_MODE is
// dev and APP_URL is http on localhost or 127.0.0.1: a deployed app, on https or on any
// other host, refuses it whatever AUTH_MODE says.

const LOCAL_HOSTS = new Set(["localhost", "127.0.0.1"]);
const ISSUER_TIMEOUT_MS = 10_000;

export function devLoginAllowed(config: WebConfig): boolean {
  return config.authMode === "dev" && config.appUrl.protocol === "http:" && LOCAL_HOSTS.has(config.appUrl.hostname);
}

export class DevIssuerError extends Error {
  constructor(reason: string) {
    super(`the dev issuer gave no token: ${reason}`);
    this.name = "DevIssuerError";
  }
}

/** A session for `role` from the dev issuer's POST /token. Call only when devLoginAllowed. */
export async function devSession(config: WebConfig, role: Role): Promise<Session> {
  if (!devLoginAllowed(config) || config.devIssuerUrl === null) {
    throw new DevIssuerError("dev login is not allowed here");
  }
  let response: Response;
  try {
    response = await fetch(`${config.devIssuerUrl}/token`, {
      method: "POST",
      headers: { "content-type": "application/json", accept: "application/json" },
      body: JSON.stringify({ role }),
      cache: "no-store",
      redirect: "error",
      signal: AbortSignal.timeout(ISSUER_TIMEOUT_MS),
    });
  } catch {
    throw new DevIssuerError("unreachable");
  }
  if (!response.ok) {
    throw new DevIssuerError(`status ${response.status}`);
  }
  const body = (await response.json().catch(() => null)) as Record<string, unknown> | null;
  const token = body?.["access_token"];
  const expiresIn = body?.["expires_in"];
  if (typeof token !== "string" || token === "" || typeof expiresIn !== "number" || expiresIn <= 0) {
    throw new DevIssuerError("malformed response");
  }
  const now = Math.floor(Date.now() / 1000);
  let expiresAt = now + Math.floor(expiresIn);
  let subject = `dev-${role}`;
  try {
    // The token came straight from the issuer; the agent verifies it on every call. Its
    // claims are read here only for the session's subject and expiry.
    const claims = decodeJwt(token);
    if (typeof claims.sub === "string" && claims.sub !== "") {
      subject = claims.sub;
    }
    if (typeof claims.exp === "number") {
      expiresAt = Math.min(expiresAt, claims.exp);
    }
  } catch {
    // An opaque token: keep the defaults.
  }
  return { token, expiresAt, subject, role, mode: "dev" };
}
