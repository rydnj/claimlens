import { vi } from "vitest";

// Settings for the tests: fixed, fake and local. Nothing here reaches a real service.

export const SECRET = "test-only-session-secret-0123456789abcdef";
export const OTHER_SECRET = "another-test-session-secret-fedcba9876543210";
export const AGENT = "http://agent.test:8100";
export const DEV_ISSUER = "http://issuer.test:8200";
export const LOCAL_APP = "http://localhost:3001";
export const CLOUD_APP = "https://d111111abcdef8.cloudfront.net";
export const COGNITO_ISSUER = "https://cognito-idp.us-east-1.amazonaws.com/us-east-1_TestPool";
export const COGNITO_DOMAIN = "https://claimlens-test.auth.us-east-1.amazoncognito.com";
export const CLIENT_ID = "test-web-client";

const ALL = [
  "AUTH_MODE",
  "APP_URL",
  "SESSION_SECRET",
  "AGENT_URL",
  "DEV_ISSUER_URL",
  "COGNITO_ISSUER",
  "COGNITO_CLIENT_ID",
  "COGNITO_DOMAIN",
  "LANGFUSE_TRACE_URL",
] as const;

type Settings = Partial<Record<(typeof ALL)[number], string | undefined>>;

function stub(settings: Settings): void {
  for (const name of ALL) {
    vi.stubEnv(name, settings[name]);
  }
}

/** Local login through the dev issuer, the app on http://localhost. */
export function devEnv(overrides: Settings = {}): void {
  stub({
    AUTH_MODE: "dev",
    APP_URL: LOCAL_APP,
    SESSION_SECRET: SECRET,
    AGENT_URL: AGENT,
    DEV_ISSUER_URL: DEV_ISSUER,
    ...overrides,
  });
}

/** Cognito's hosted login, the app behind CloudFront on https. */
export function cognitoEnv(overrides: Settings = {}): void {
  stub({
    AUTH_MODE: "cognito",
    APP_URL: CLOUD_APP,
    SESSION_SECRET: SECRET,
    AGENT_URL: AGENT,
    COGNITO_ISSUER,
    COGNITO_CLIENT_ID: CLIENT_ID,
    COGNITO_DOMAIN,
    ...overrides,
  });
}
