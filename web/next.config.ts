import type { NextConfig } from "next";

// Headers that never change are set here, on every path, static files included. The
// content security policy (a fresh nonce per request) and HSTS (only when the app is on
// https, which is known at run time) are set in proxy.ts.
const nextConfig: NextConfig = {
  output: "standalone",
  poweredByHeader: false,
  reactStrictMode: true,
  // The web app lives in web/ of a Python repository: trace and bundle from here only.
  outputFileTracingRoot: process.cwd(),
  turbopack: { root: process.cwd() },
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "Referrer-Policy", value: "no-referrer" },
        ],
      },
    ];
  },
};

export default nextConfig;
