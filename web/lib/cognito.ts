import "server-only";

import { decodeJwt } from "jose";
import * as oidc from "openid-client";

import type { CognitoSettings, WebConfig } from "./config";
import { roleFromGroups } from "./roles";
import type { PendingLogin, Session } from "./session";

// Cognito's hosted login (docs/plans/phase-7.md, sections 1 and 3): the authorization code
// flow with PKCE (S256), from a public app client with no secret, for the scopes "openid"
// and "claimlens/query". The callback is <APP_URL>/api/auth/callback, built from APP_URL
// and never from the request, which reaches the web through CloudFront and the load
// balancer. Logout goes through <COGNITO_DOMAIN>/logout, back to <APP_URL>/.

export const SCOPE = "openid claimlens/query";
export const QUERY_SCOPE = "claimlens/query";

export type LoginRefusal = "role" | "login_failed";

export class LoginRefused extends Error {
  readonly reason: LoginRefusal;

  constructor(reason: LoginRefusal, detail: string) {
    super(detail);
    this.name = "LoginRefused";
    this.reason = reason;
  }
}

export function redirectUri(config: WebConfig): string {
  return `${config.appOrigin}/api/auth/callback`;
}

export function logoutUrl(config: WebConfig, cognito: CognitoSettings): string {
  const url = new URL("/logout", cognito.domain);
  url.searchParams.set("client_id", cognito.clientId);
  url.searchParams.set("logout_uri", `${config.appOrigin}/`);
  return url.href;
}

const configurations = new Map<string, Promise<oidc.Configuration>>();

/** The pool's discovery document, fetched once per process; a failure is retried next time. */
async function configuration(cognito: CognitoSettings): Promise<oidc.Configuration> {
  const id = `${cognito.issuer} ${cognito.clientId}`;
  let found = configurations.get(id);
  if (found === undefined) {
    found = oidc.discovery(new URL(cognito.issuer), cognito.clientId, undefined, oidc.None());
    configurations.set(id, found);
    found.catch(() => configurations.delete(id));
  }
  return found;
}

/** Where to send the browser to log in, and what to keep until it comes back. */
export async function startLogin(config: WebConfig, cognito: CognitoSettings): Promise<{ url: URL; pending: PendingLogin }> {
  const server = await configuration(cognito);
  const pending: PendingLogin = {
    verifier: oidc.randomPKCECodeVerifier(),
    state: oidc.randomState(),
    nonce: oidc.randomNonce(),
  };
  const url = oidc.buildAuthorizationUrl(server, {
    redirect_uri: redirectUri(config),
    scope: SCOPE,
    code_challenge: await oidc.calculatePKCECodeChallenge(pending.verifier),
    code_challenge_method: "S256",
    state: pending.state,
    nonce: pending.nonce,
  });
  return { url, pending };
}

/**
 * The session from Cognito's callback: the code exchanged with the PKCE verifier, the
 * state and the ID token's nonce checked by openid-client, then the access token's own
 * claims checked as the agent will check them. The token came straight from Cognito's
 * token endpoint over TLS; the agent and the MCP server verify its signature on every call.
 */
export async function finishLogin(
  config: WebConfig,
  cognito: CognitoSettings,
  search: URLSearchParams,
  pending: PendingLogin,
): Promise<Session> {
  if (search.get("state") !== pending.state) {
    throw new LoginRefused("login_failed", "the state is not the one sent");
  }
  const server = await configuration(cognito);
  const callbackUrl = new URL(redirectUri(config));
  callbackUrl.search = search.toString();
  let tokens: Awaited<ReturnType<typeof oidc.authorizationCodeGrant>>;
  try {
    tokens = await oidc.authorizationCodeGrant(server, callbackUrl, {
      pkceCodeVerifier: pending.verifier,
      expectedState: pending.state,
      expectedNonce: pending.nonce,
      idTokenExpected: true,
    });
  } catch (error) {
    throw new LoginRefused("login_failed", `the code exchange failed: ${(error as Error).name}`);
  }
  const idClaims = tokens.claims();
  let access: ReturnType<typeof decodeJwt>;
  try {
    access = decodeJwt(tokens.access_token);
  } catch {
    throw new LoginRefused("login_failed", "the access token is not a JWT");
  }
  const scopes = typeof access["scope"] === "string" ? access["scope"].split(" ") : [];
  if (
    access["token_use"] !== "access" ||
    access["client_id"] !== cognito.clientId ||
    access.iss !== cognito.issuer ||
    !scopes.includes(QUERY_SCOPE) ||
    typeof access.sub !== "string" ||
    access.sub !== idClaims?.sub ||
    typeof access.exp !== "number"
  ) {
    throw new LoginRefused("login_failed", "the access token is not this app's");
  }
  const role = roleFromGroups(access["cognito:groups"]);
  if (role === null) {
    throw new LoginRefused("role", "the user is not in exactly one of the three groups");
  }
  const now = Math.floor(Date.now() / 1000);
  const expiresAt = Math.min(access.exp, now + (tokens.expires_in ?? access.exp - now));
  return { token: tokens.access_token, expiresAt, subject: access.sub, role, mode: "cognito" };
}
