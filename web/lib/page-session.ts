import "server-only";

import { cookies } from "next/headers";

import { loadConfig, type WebConfig } from "./config";
import { sessionCookieName, sessionFromCookie, type Session } from "./session";

/** The settings and the session, for a page: read from the request's cookies. */
export async function pageSession(): Promise<{ config: WebConfig; session: Session | null }> {
  const config = loadConfig();
  const jar = await cookies();
  const session = await sessionFromCookie(jar.get(sessionCookieName(config.secure))?.value, config);
  return { config, session };
}
