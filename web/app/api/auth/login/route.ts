import { NextResponse } from "next/server";

import { startLogin } from "@/lib/cognito";
import { configOrError, errorResponse, redirectTo } from "@/lib/http";
import { setPendingCookie } from "@/lib/session";

// GET /api/auth/login: off to Cognito's hosted login, with PKCE. A link, not a form, since
// form-action 'self' would block the redirect to Cognito.
export async function GET(): Promise<Response> {
  const config = configOrError();
  if (config instanceof NextResponse) {
    return config;
  }
  if (config.authMode !== "cognito" || config.cognito === null) {
    return errorResponse(404, "not_found");
  }
  let login: Awaited<ReturnType<typeof startLogin>>;
  try {
    login = await startLogin(config, config.cognito);
  } catch (error) {
    console.error(`Cognito's discovery failed: ${error instanceof Error ? error.name : "unknown"}`);
    return redirectTo(config, "/login?error=provider");
  }
  const response = redirectTo(config, login.url.href);
  await setPendingCookie(response, login.pending, config);
  return response;
}
