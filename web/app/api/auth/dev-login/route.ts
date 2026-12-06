import { NextResponse, type NextRequest } from "next/server";

import { devLoginAllowed, devSession } from "@/lib/dev-login";
import { configOrError, errorResponse, redirectTo } from "@/lib/http";
import { parseRole } from "@/lib/roles";
import { setSessionCookie, type Session } from "@/lib/session";

// GET /api/auth/dev-login?role=<role>: local login through the dev issuer. A link, not a
// form: the login page lists the three roles. Refused unless AUTH_MODE=dev and APP_URL is
// http on localhost or 127.0.0.1, before the issuer is asked.
export async function GET(request: NextRequest): Promise<Response> {
  const config = configOrError();
  if (config instanceof NextResponse) {
    return config;
  }
  if (!devLoginAllowed(config)) {
    return errorResponse(403, "dev_login_refused");
  }
  const role = parseRole(request.nextUrl.searchParams.get("role"));
  if (role === null) {
    return errorResponse(400, "invalid_role");
  }
  let session: Session;
  try {
    session = await devSession(config, role);
  } catch (error) {
    console.error(error instanceof Error ? error.message : "dev login failed");
    return redirectTo(config, "/login?error=issuer");
  }
  const response = redirectTo(config, "/ask");
  await setSessionCookie(response, session, config);
  return response;
}
