import { NextResponse } from "next/server";

import { ConfigError, loadConfig } from "@/lib/config";

// The load balancer's health check: 200 without a login while the settings hold, 503
// otherwise, so a task started without its settings is replaced rather than served.
export async function GET(): Promise<Response> {
  try {
    loadConfig();
  } catch (error) {
    if (error instanceof ConfigError) {
      console.error(error.message);
      return NextResponse.json({ status: "misconfigured" }, { status: 503, headers: { "Cache-Control": "no-store" } });
    }
    throw error;
  }
  return NextResponse.json({ status: "ok" }, { headers: { "Cache-Control": "no-store" } });
}
