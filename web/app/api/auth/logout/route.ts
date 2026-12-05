import { NextResponse } from "next/server";

import { logoutUrl } from "@/lib/cognito";
import { configOrError, redirectTo } from "@/lib/http";
import { clearSessionCookie } from "@/lib/session";

// GET /api/auth/logout: the session cookie cleared, then, in cognito mode, Cognito's own
// logout, which ends its session and comes back to <APP_URL>/. A link, not a form, for
// the same reason as the login.
export async function GET(): Promise<Response> {
  const config = configOrError();
  if (config instanceof NextResponse) {
    return config;
  }
  const target =
    config.authMode === "cognito" && config.cognito !== null ? logoutUrl(config, config.cognito) : "/login";
  const response = redirectTo(config, target);
  clearSessionCookie(response, config);
  return response;
}
