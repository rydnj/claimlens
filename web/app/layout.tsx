import type { Metadata } from "next";
import { cookies } from "next/headers";
import Link from "next/link";
import { connection } from "next/server";

import { REPO_URL, repoUrl } from "@/lib/build-story";
import { CLIMATE_COOKIE, climateFrom } from "@/lib/climate";
import { ConfigError, loadConfig } from "@/lib/config";
import { devLoginAllowed } from "@/lib/dev-login";
import { pageSession } from "@/lib/page-session";
import { ROLES, type Role } from "@/lib/roles";

import { ClimateSwitch } from "./components/ClimateSwitch";
import { NavLinks } from "./components/NavLinks";

import "./fonts";
import "./globals.css";

const DESCRIPTION =
  "A governed text-to-SQL agent for synthetic health-insurance claims: the model writes the SQL, and the database decides what each role may see.";

// A shared link needs absolute URLs for its preview, so the base is the app's own origin
// (APP_URL); the image is app/opengraph-image.tsx. The pages stay out of search indexes.
export async function generateMetadata(): Promise<Metadata> {
  let metadataBase: URL | undefined;
  try {
    metadataBase = loadConfig().appUrl;
  } catch (error) {
    if (!(error instanceof ConfigError)) {
      throw error;
    }
  }
  return {
    metadataBase,
    title: { default: "ClaimLens", template: "%s · ClaimLens" },
    description: DESCRIPTION,
    robots: { index: false, follow: false },
    openGraph: { type: "website", siteName: "ClaimLens", title: "ClaimLens", description: DESCRIPTION },
    twitter: { card: "summary_large_image", title: "ClaimLens", description: DESCRIPTION },
  };
}

// Every page renders per request: the proxy's nonce must reach Next.js's inline scripts
// (node_modules/next/dist/docs/app/guides/content-security-policy.md), and the header shows
// the user's role on every page. A climate chosen with the header's switch comes from its
// cookie, so the page is drawn in it from the first byte (lib/climate.ts).
export default async function RootLayout({ children }: LayoutProps<"/">) {
  await connection();
  const climate = climateFrom((await cookies()).get(CLIMATE_COOKIE)?.value);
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
    <html lang="en" data-climate={climate}>
      <body>
        <a className="skip" href="#main">
          Skip to content
        </a>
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
          <ClimateSwitch />
        </header>
        <main id="main" className="page" tabIndex={-1}>
          {configured ? children : <p role="alert">The web app is not configured. The owner can see why in its logs.</p>}
        </main>
        <footer className="site-footer">
          <p>
            Synthetic data from Synthea. Answers come from SQL the agent writes and the policy server checks for your role;
            every figure on these pages is read from the project&apos;s committed results.
          </p>
          <nav className="footer-links" aria-label="Project">
            <a href={REPO_URL}>Source on GitHub</a>
            <Link href="/how-its-built">How it&apos;s built</Link>
            <a href={repoUrl("docs/DECISIONS.md")}>Decision log</a>
            <a href={repoUrl("docs/POLICY.md")}>Policy</a>
          </nav>
        </footer>
      </body>
    </html>
  );
}
