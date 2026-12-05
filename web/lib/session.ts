import "server-only";

import { hkdfSync } from "node:crypto";

import { EncryptJWT, jwtDecrypt } from "jose";
import type { NextRequest, NextResponse } from "next/server";

import type { AuthMode, WebConfig } from "./config";
import { parseRole, type Role } from "./roles";

// The session is a cookie the browser keeps but cannot read: a JWE ("dir", A256GCM) under
// a key derived from SESSION_SECRET. It holds the access token, its expiry, the subject,
// the role and the login mode, and it expires with the token. The cookie is httpOnly,
// SameSite=Lax, and on https Secure with the __Host- prefix (host-only, path /).
//
// A pending Cognito login (PKCE verifier, state, nonce) is sealed the same way under a
// second key, so neither cookie can stand in for the other.

export interface Session {
  token: string;
  /** When the token expires, in seconds since the epoch. */
  expiresAt: number;
  subject: string;
  role: Role;
  mode: AuthMode;
}

export interface PendingLogin {
  verifier: string;
  state: string;
  nonce: string;
}

/** How long a login at Cognito may take before its pending cookie is gone. */
export const PENDING_SECONDS = 600;

const SESSION_TYPE = "claimlens-session";
const PENDING_TYPE = "claimlens-login";
const ALGORITHMS = { keyManagementAlgorithms: ["dir"], contentEncryptionAlgorithms: ["A256GCM"] };

export function sessionCookieName(secure: boolean): string {
  return secure ? "__Host-cl_session" : "cl_session";
}

export function pendingCookieName(secure: boolean): string {
  return secure ? "__Host-cl_login" : "cl_login";
}

const keys = new Map<string, Uint8Array>();

/** A 256-bit key for one purpose, derived from the secret with HKDF-SHA256. */
function key(secret: string, purpose: string): Uint8Array {
  const id = `${purpose}\u0000${secret}`;
  let found = keys.get(id);
  if (found === undefined) {
    found = new Uint8Array(hkdfSync("sha256", secret, "claimlens-web", purpose, 32));
    keys.set(id, found);
  }
  return found;
}

async function seal(payload: Record<string, string>, type: string, expiresAt: number, secret: string): Promise<string> {
  return new EncryptJWT(payload)
    .setProtectedHeader({ alg: "dir", enc: "A256GCM", typ: type })
    .setIssuedAt()
    .setExpirationTime(expiresAt)
    .encrypt(key(secret, type));
}

async function open(
  value: string | undefined,
  type: string,
  secret: string,
  now: number | undefined,
): Promise<Record<string, unknown> | null> {
  if (value === undefined || value === "") {
    return null;
  }
  try {
    const { payload } = await jwtDecrypt(value, key(secret, type), {
      ...ALGORITHMS,
      typ: type,
      requiredClaims: ["exp"],
      ...(now === undefined ? {} : { currentDate: new Date(now * 1000) }),
    });
    return payload;
  } catch {
    return null;
  }
}

export async function sealSession(session: Session, secret: string): Promise<string> {
  const { token, subject, role, mode } = session;
  return seal({ token, subject, role, mode }, SESSION_TYPE, session.expiresAt, secret);
}

/** The session sealed in `value`, or null if it is missing, forged, changed or expired. */
export async function openSession(
  value: string | undefined,
  secret: string,
  now?: number,
): Promise<Session | null> {
  const payload = await open(value, SESSION_TYPE, secret, now);
  if (payload === null) {
    return null;
  }
  const { token, subject, mode, exp } = payload;
  const role = parseRole(payload["role"]);
  if (
    typeof token !== "string" ||
    token === "" ||
    typeof subject !== "string" ||
    (mode !== "dev" && mode !== "cognito") ||
    typeof exp !== "number" ||
    role === null
  ) {
    return null;
  }
  return { token, expiresAt: exp, subject, role, mode };
}

/** The request's session, if it holds and was made in the mode the app now runs in. */
export async function readSession(request: Pick<NextRequest, "cookies">, config: WebConfig): Promise<Session | null> {
  return sessionFromCookie(request.cookies.get(sessionCookieName(config.secure))?.value, config);
}

/** The session in a cookie value, if it holds and was made in the app's current mode. */
export async function sessionFromCookie(value: string | undefined, config: WebConfig): Promise<Session | null> {
  const session = await openSession(value, config.sessionSecret);
  return session !== null && session.mode === config.authMode ? session : null;
}

function cookieOptions(config: WebConfig, maxAge: number) {
  return {
    httpOnly: true,
    secure: config.secure,
    sameSite: "lax" as const,
    path: "/",
    maxAge,
  };
}

export async function setSessionCookie(response: NextResponse, session: Session, config: WebConfig): Promise<void> {
  const maxAge = Math.max(0, session.expiresAt - Math.floor(Date.now() / 1000));
  response.cookies.set(
    sessionCookieName(config.secure),
    await sealSession(session, config.sessionSecret),
    cookieOptions(config, maxAge),
  );
}

export function clearSessionCookie(response: NextResponse, config: WebConfig): void {
  response.cookies.set(sessionCookieName(config.secure), "", cookieOptions(config, 0));
}

export async function sealPending(pending: PendingLogin, secret: string): Promise<string> {
  const expiresAt = Math.floor(Date.now() / 1000) + PENDING_SECONDS;
  return seal({ verifier: pending.verifier, state: pending.state, nonce: pending.nonce }, PENDING_TYPE, expiresAt, secret);
}

export async function openPending(value: string | undefined, secret: string): Promise<PendingLogin | null> {
  const payload = await open(value, PENDING_TYPE, secret, undefined);
  if (payload === null) {
    return null;
  }
  const { verifier, state, nonce } = payload;
  if (typeof verifier !== "string" || typeof state !== "string" || typeof nonce !== "string") {
    return null;
  }
  return { verifier, state, nonce };
}

export async function setPendingCookie(response: NextResponse, pending: PendingLogin, config: WebConfig): Promise<void> {
  response.cookies.set(
    pendingCookieName(config.secure),
    await sealPending(pending, config.sessionSecret),
    cookieOptions(config, PENDING_SECONDS),
  );
}

export function clearPendingCookie(response: NextResponse, config: WebConfig): void {
  response.cookies.set(pendingCookieName(config.secure), "", cookieOptions(config, 0));
}
