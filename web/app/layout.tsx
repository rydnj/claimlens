import type { Metadata } from "next";
import Link from "next/link";
import { connection } from "next/server";

import { ConfigError } from "@/lib/config";
import { pageSession } from "@/lib/page-session";
import type { Role } from "@/lib/roles";

import "./fonts";
import "./globals.css";

export const metadata: Metadata = {
  title: { default: "ClaimLens", template: "%s · ClaimLens" },
  description: "Questions about synthetic claims data, answered with SQL, per role.",
  robots: { index: false, follow: false },
};

// Every page renders per request: the proxy's nonce must reach Next.js's inline scripts
// (node_modules/next/dist/docs/app/guides/content-security-policy.md), and the header shows
// the user's role on every page.
export default async function RootLayout({ children }: LayoutProps<"/">) {
  await connection();
  let role: Role | null = null;
  let configured = true;
  try {
    role = (await pageSession()).session?.role ?? null;
  } catch (error) {
    if (!(error instanceof ConfigError)) {
      throw error;
    }
    console.error(error.message);
    configured = false;
  }
  return (
    <html lang="en">
      <body>
        <header className="site-header">
          <Link href="/" className="brand">
            ClaimLens
          </Link>
          <span className="tagline">synthetic claims data</span>
          <nav className="account" aria-label="Account">
            {role !== null ? (
              <>
                <span className="role" data-testid="role">
                  Role: <span className="role-name">{role}</span>
                </span>
                {/* A plain link, never prefetched: logging out is a GET to a route. */}
                <a href="/api/auth/logout">Log out</a>
              </>
            ) : (
              <span className="role" data-testid="role">
                Not logged in
              </span>
            )}
          </nav>
        </header>
        <main className="page">
          {configured ? children : <p role="alert">The web app is not configured. The owner can see why in its logs.</p>}
        </main>
        <footer className="site-footer">
          Synthetic data from Synthea. Answers come from SQL the agent writes and the server checks for your role.
        </footer>
      </body>
    </html>
  );
}
