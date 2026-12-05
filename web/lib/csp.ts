// The content security policy (POLICY.md section 7, docs/plans/phase-7.md section 3) and
// the other security headers. The policy carries a fresh nonce per request, which
// Next.js reads back from the request's own Content-Security-Policy header and puts on
// its inline scripts; pages therefore render per request.

/** 128 random bits, base64. */
export function createNonce(): string {
  const bytes = new Uint8Array(16);
  crypto.getRandomValues(bytes);
  return Buffer.from(bytes).toString("base64");
}

/**
 * The policy. `next dev` alone also needs eval (React's debugging) and inline styles (the
 * dev overlay); a production build never gets either.
 */
export function contentSecurityPolicy(nonce: string, options: { development: boolean }): string {
  const dev = options.development;
  return [
    "default-src 'self'",
    `script-src 'self' 'nonce-${nonce}'${dev ? " 'unsafe-eval'" : ""}`,
    `style-src 'self'${dev ? " 'unsafe-inline'" : ""}`,
    "img-src 'self'",
    "connect-src 'self'",
    "frame-ancestors 'none'",
    "base-uri 'none'",
    "form-action 'self'",
  ].join("; ");
}

/** Two years, as HSTS's preload list asks; set only when the app is served over https. */
export const HSTS = "max-age=63072000; includeSubDomains";

export function securityHeaders(secure: boolean): Record<string, string> {
  return {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    ...(secure ? { "Strict-Transport-Security": HSTS } : {}),
  };
}
