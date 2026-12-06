import { NextResponse, type NextRequest } from "next/server";

import { finishLogin, LoginRefused } from "@/lib/cognito";
import { configOrError, errorResponse, redirectTo } from "@/lib/http";
import {
  clearPendingCookie,
  openPending,
  pendingCookieName,
  setSessionCookie,
  type Session,
} from "@/lib/session";

// GET /api/auth/callback: Cognito sends the browser back here with a code. The code is
// exchanged with the PKCE verifier kept in the pending cookie; the session holds the
// access token only if its role is exactly one of the three.
export async function GET(request: NextRequest): Promise<Response> {
  const config = configOrError();
  if (config instanceof NextResponse) {
    return config;
  }
  const cognito = config.cognito;
  if (config.authMode !== "cognito" || cognito === null) {
    return errorResponse(404, "not_found");
  }
  const refuse = (reason: string): NextResponse => {
    const response = redirectTo(config, `/login?error=${reason}`);
    clearPendingCookie(response, config);
    return response;
  };
  const search = request.nextUrl.searchParams;
  if (search.has("error")) {
    return refuse("denied");
  }
  const pending = await openPending(request.cookies.get(pendingCookieName(config.secure))?.value, config.sessionSecret);
  if (pending === null) {
    return refuse("expired");
  }
  let session: Session;
  try {
    session = await finishLogin(config, cognito, search, pending);
  } catch (error) {
    if (error instanceof LoginRefused) {
      console.warn(`login refused: ${error.message}`);
      return refuse(error.reason);
    }
    console.error(`login failed: ${error instanceof Error ? error.name : "unknown"}`);
    return refuse("login_failed");
  }
  const response = redirectTo(config, "/ask");
  clearPendingCookie(response, config);
  await setSessionCookie(response, session, config);
  return response;
}
