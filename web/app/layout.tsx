import type { Metadata } from "next";
import Link from "next/link";
import { connection } from "next/server";

import { ConfigError } from "@/lib/config";
import { devLoginAllowed } from "@/lib/dev-login";
import { pageSession } from "@/lib/page-session";
import { ROLES, type Role } from "@/lib/roles";

import { NavLinks } from "./components/NavLinks";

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
  let switchable = false;
  let configured = true;
  try {
    const { config, session } = await pageSession();
    role = session?.role ?? null;
    switchable = role !== null && devLoginAllowed(config);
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
            <svg className="mark" viewBox="0 0 24 24" aria-hidden="true">
              <circle className="leaf" cx="12" cy="12" r="11" />
              <circle className="rim" cx="12" cy="12" r="11" />
              <circle className="lens" cx="11" cy="11" r="5" />
              <path className="lens" d="M14.6 14.6l4 4" />
            </svg>
            ClaimLens
          </Link>
          <NavLinks />
          <nav className="account" aria-label="Account">
            {role !== null ? (
              <>
                <span className="role" data-testid="role">
                  Role: <span className="role-name">{role}</span>
                </span>
                {switchable && (
                  // The local login only: each link logs in again as that role. Plain links,
                  // never prefetched, since a GET here sets the session.
                  <span className="switch" role="group" aria-label="Switch role (local login)">
                    {ROLES.map((other) =>
                      other === role ? (
                        <span key={other} aria-current="true">
                          {other}
                        </span>
                      ) : (
                        <a key={other} href={`/api/auth/dev-login?role=${other}`}>
                          {other}
                        </a>
                      ),
                    )}
                  </span>
                )}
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
          Synthetic data from Synthea. Answers come from SQL the agent writes and the policy server checks for your role;
          every figure on the overview and evaluation pages is read from the project&apos;s committed results.
        </footer>
      </body>
    </html>
  );
}
