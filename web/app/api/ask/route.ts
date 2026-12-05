import { NextResponse, type NextRequest } from "next/server";

import { askAgent, forwardedFor } from "@/lib/agent";
import { configOrError, errorResponse, jsonResponse, loginNeeded } from "@/lib/http";
import { clearSessionCookie, readSession } from "@/lib/session";
import type { AskRequest } from "@/lib/types";

// POST /api/ask: the question, as agent/api.py's AskRequest, passed to the agent with the
// user's token. Only JSON is taken (a cross-site form cannot send it, and the session
// cookie is SameSite=Lax), within the agent's own limits.

const MAX_BODY_BYTES = 16_384;
const MAX_CHARS = 1_000;

function text(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  return trimmed.length >= 1 && trimmed.length <= MAX_CHARS ? trimmed : null;
}

/** The question in the agent's shape, or null; nothing else in the body is passed on. */
function parseAsk(body: unknown): AskRequest | null {
  if (typeof body !== "object" || body === null || Array.isArray(body)) return null;
  const record = body as Record<string, unknown>;
  const question = text(record["question"]);
  if (question === null) return null;
  const clarification = record["clarification"];
  if (clarification === undefined || clarification === null) {
    return { question };
  }
  if (typeof clarification !== "object" || Array.isArray(clarification)) return null;
  const asked = text((clarification as Record<string, unknown>)["asked"]);
  const reply = text((clarification as Record<string, unknown>)["reply"]);
  return asked === null || reply === null ? null : { question, clarification: { asked, reply } };
}

export async function POST(request: NextRequest): Promise<Response> {
  const config = configOrError();
  if (config instanceof NextResponse) {
    return config;
  }
  const session = await readSession(request, config);
  if (session === null) {
    return loginNeeded();
  }
  const type = request.headers.get("content-type") ?? "";
  if (!/^application\/json\s*(;|$)/i.test(type)) {
    return errorResponse(415, "unsupported_media_type");
  }
  if (Number(request.headers.get("content-length") ?? "0") > MAX_BODY_BYTES) {
    return errorResponse(413, "too_large");
  }
  const raw = await request.text();
  if (Buffer.byteLength(raw, "utf-8") > MAX_BODY_BYTES) {
    return errorResponse(413, "too_large");
  }
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return errorResponse(422, "invalid_request");
  }
  const asked = parseAsk(parsed);
  if (asked === null) {
    return errorResponse(422, "invalid_request");
  }

  const result = await askAgent(config, session, asked, forwardedFor(request.headers, config));
  if (result.ok) {
    return jsonResponse(result.body);
  }
  if (result.status === 401) {
    // The agent refused the token: the session is over.
    const response = loginNeeded("/login?error=expired");
    clearSessionCookie(response, config);
    return response;
  }
  return errorResponse(result.status, result.code, { requestId: result.requestId });
}
