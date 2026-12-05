import { NextResponse, type NextRequest } from "next/server";

import { configOrError, jsonResponse, loginNeeded } from "@/lib/http";
import { readSession } from "@/lib/session";

// Who is logged in, for the browser: the role and when the session ends. Never the token,
// and not the subject either.
export async function GET(request: NextRequest): Promise<Response> {
  const config = configOrError();
  if (config instanceof NextResponse) {
    return config;
  }
  const session = await readSession(request, config);
  if (session === null) {
    return loginNeeded();
  }
  return jsonResponse({ role: session.role, expires_at: new Date(session.expiresAt * 1000).toISOString() });
}
