import { NextResponse, type NextRequest } from "next/server";

import { forwardedFor, traceFromAgent } from "@/lib/agent";
import { configOrError, errorResponse, jsonResponse, loginNeeded } from "@/lib/http";
import { clearSessionCookie, readSession } from "@/lib/session";

// GET /api/traces/<trace id>: the question's spans from the agent's GET /v1/traces/{id},
// which only the trace's own user may read (anyone else gets 404).
export async function GET(request: NextRequest, context: { params: Promise<{ id: string }> }): Promise<Response> {
  const config = configOrError();
  if (config instanceof NextResponse) {
    return config;
  }
  const session = await readSession(request, config);
  if (session === null) {
    return loginNeeded();
  }
  const { id } = await context.params;
  const result = await traceFromAgent(config, session, id, forwardedFor(request.headers, config));
  if (result.ok) {
    return jsonResponse(result.body);
  }
  if (result.status === 401) {
    const response = loginNeeded("/login?error=expired");
    clearSessionCookie(response, config);
    return response;
  }
  return errorResponse(result.status, result.code, { requestId: result.requestId });
}
