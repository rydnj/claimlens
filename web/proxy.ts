import { NextResponse, type NextRequest } from "next/server";

import { contentSecurityPolicy, createNonce, securityHeaders } from "./lib/csp";

// Next.js 16's proxy (formerly middleware) runs before every route renders. It sets the
// content security policy with a fresh nonce, by the approach Next.js documents
// (node_modules/next/dist/docs/app/guides/content-security-policy.md): the policy goes on
// the request, where the render reads the nonce, and on the response. Whatever nonce or
// policy the client sent is replaced. It also sets nosniff, no-referrer and, when APP_URL
// is https, HSTS. Logins are checked by the pages and routes themselves, not here.

export function proxy(request: NextRequest): NextResponse {
  const nonce = createNonce();
  const policy = contentSecurityPolicy(nonce, { development: process.env.NODE_ENV === "development" });

  const headers = new Headers(request.headers);
  headers.set("x-nonce", nonce);
  headers.set("Content-Security-Policy", policy);

  const response = NextResponse.next({ request: { headers } });
  response.headers.set("Content-Security-Policy", policy);
  const secure = (process.env["APP_URL"] ?? "").startsWith("https://");
  for (const [name, value] of Object.entries(securityHeaders(secure))) {
    response.headers.set(name, value);
  }
  return response;
}

export const config = {
  // Everything but Next.js's hashed static files, which next.config.ts gives nosniff and
  // no-referrer; the API routes get the headers too.
  matcher: ["/((?!_next/static|_next/image|favicon.ico).*)"],
};
