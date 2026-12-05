import "server-only";

import { NextResponse } from "next/server";

import { ConfigError, loadConfig, type WebConfig } from "./config";
import { plainMessage } from "./messages";
import type { ErrorBody } from "./types";

// Small helpers the API routes share: every answer is JSON, never cached, and every
// refusal is the agent's envelope with the web's own plain message.

const NO_STORE = { "Cache-Control": "no-store" };

export function jsonResponse(body: unknown, status = 200): NextResponse {
  return NextResponse.json(body, { status, headers: NO_STORE });
}

export function errorResponse(
  status: number,
  code: string,
  extra: { requestId?: string | null; login?: string } = {},
): NextResponse {
  const body: ErrorBody = {
    error: { code, message: plainMessage(code) },
    request_id: extra.requestId ?? null,
    ...(extra.login === undefined ? {} : { login: extra.login }),
  };
  return jsonResponse(body, status);
}

export function loginNeeded(login = "/login"): NextResponse {
  return errorResponse(401, "unauthorized", { login });
}

/** A redirect the browser follows with GET, to a path on APP_URL (never the request's host). */
export function redirectTo(config: WebConfig, target: string): NextResponse {
  const url = target.startsWith("https://") || target.startsWith("http://") ? target : `${config.appOrigin}${target}`;
  return NextResponse.redirect(url, { status: 303, headers: NO_STORE });
}

/** The settings, or a 500 that names nothing: the settings at fault go to the server log. */
export function configOrError(): WebConfig | NextResponse {
  try {
    return loadConfig();
  } catch (error) {
    if (error instanceof ConfigError) {
      console.error(error.message);
      return errorResponse(500, "misconfigured");
    }
    throw error;
  }
}
