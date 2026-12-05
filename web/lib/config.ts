import "server-only";

// The web's settings (docs/plans/phase-7.md, "The contract"), read from the environment
// on every request so one image serves every deployment. A missing or malformed setting
// is a ConfigError naming the settings, never their values.

export type AuthMode = "cognito" | "dev";

export interface CognitoSettings {
  /** The user pool's URL, the tokens' issuer, e.g. https://cognito-idp.<region>.amazonaws.com/<pool id> */
  issuer: string;
  /** The web's public app client: PKCE, no secret. */
  clientId: string;
  /** The hosted login's origin, e.g. https://<prefix>.auth.<region>.amazoncognito.com */
  domain: string;
}

export interface WebConfig {
  authMode: AuthMode;
  /** APP_URL's origin, without a trailing slash: where the browser reaches the app. */
  appOrigin: string;
  appUrl: URL;
  /** Whether the app is served over https, so its cookies are Secure. */
  secure: boolean;
  sessionSecret: string;
  agentUrl: string;
  cognito: CognitoSettings | null;
  devIssuerUrl: string | null;
  /** A prefix the trace id is appended to, for a link to the trace in Langfuse (local only). */
  langfuseTraceUrl: string | null;
}

export const MIN_SESSION_SECRET_CHARS = 32;

export class ConfigError extends Error {
  readonly settings: string[];

  constructor(settings: string[]) {
    super(`The web app is not configured: check ${settings.join(", ")}.`);
    this.name = "ConfigError";
    this.settings = settings;
  }
}

type Env = Readonly<Record<string, string | undefined>>;

function httpUrl(value: string | undefined, { https = false } = {}): URL | null {
  if (value === undefined || value.trim() === "") {
    return null;
  }
  let url: URL;
  try {
    url = new URL(value.trim());
  } catch {
    return null;
  }
  const allowed = https ? ["https:"] : ["http:", "https:"];
  if (!allowed.includes(url.protocol) || url.username !== "" || url.password !== "") {
    return null;
  }
  return url;
}

function originOnly(url: URL | null): boolean {
  return url !== null && (url.pathname === "/" || url.pathname === "") && url.search === "" && url.hash === "";
}

function withoutTrailingSlash(url: URL): string {
  return url.href.replace(/\/+$/, "");
}

/** The settings, or a ConfigError naming every setting that is missing or malformed. */
export function loadConfig(env: Env = process.env): WebConfig {
  const bad: string[] = [];
  const mode = env["AUTH_MODE"];
  const authMode: AuthMode | null = mode === "cognito" || mode === "dev" ? mode : null;
  if (authMode === null) {
    bad.push("AUTH_MODE");
  }
  const appUrl = httpUrl(env["APP_URL"]);
  if (!originOnly(appUrl)) {
    bad.push("APP_URL");
  }
  const sessionSecret = env["SESSION_SECRET"] ?? "";
  if (sessionSecret.length < MIN_SESSION_SECRET_CHARS) {
    bad.push("SESSION_SECRET");
  }
  const agentUrl = httpUrl(env["AGENT_URL"]);
  if (agentUrl === null) {
    bad.push("AGENT_URL");
  }

  let cognito: CognitoSettings | null = null;
  let devIssuerUrl: string | null = null;
  if (authMode === "cognito") {
    const issuer = httpUrl(env["COGNITO_ISSUER"], { https: true });
    const clientId = (env["COGNITO_CLIENT_ID"] ?? "").trim();
    const domain = httpUrl(env["COGNITO_DOMAIN"], { https: true });
    if (issuer === null) bad.push("COGNITO_ISSUER");
    if (clientId === "") bad.push("COGNITO_CLIENT_ID");
    if (!originOnly(domain)) bad.push("COGNITO_DOMAIN");
    if (issuer !== null && clientId !== "" && domain !== null) {
      cognito = { issuer: withoutTrailingSlash(issuer), clientId, domain: domain.origin };
    }
  } else if (authMode === "dev") {
    const issuer = httpUrl(env["DEV_ISSUER_URL"]);
    if (issuer === null) {
      bad.push("DEV_ISSUER_URL");
    } else {
      devIssuerUrl = withoutTrailingSlash(issuer);
    }
  }

  let langfuseTraceUrl: string | null = null;
  const langfuse = env["LANGFUSE_TRACE_URL"];
  if (langfuse !== undefined && langfuse.trim() !== "") {
    const url = httpUrl(langfuse);
    if (url === null) {
      bad.push("LANGFUSE_TRACE_URL");
    } else {
      langfuseTraceUrl = url.href;
    }
  }

  if (bad.length > 0 || authMode === null || appUrl === null || agentUrl === null) {
    throw new ConfigError(bad);
  }
  return {
    authMode,
    appOrigin: appUrl.origin,
    appUrl,
    secure: appUrl.protocol === "https:",
    sessionSecret,
    agentUrl: withoutTrailingSlash(agentUrl),
    cognito,
    devIssuerUrl,
    langfuseTraceUrl,
  };
}
