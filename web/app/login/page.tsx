import type { Metadata } from "next";
import Link from "next/link";

import { devLoginAllowed } from "@/lib/dev-login";
import { loginMessage } from "@/lib/messages";
import { pageSession } from "@/lib/page-session";
import { ROLES } from "@/lib/roles";

import { Signal } from "../components/Signal";
import styles from "./login.module.css";

export const metadata: Metadata = { title: "Log in" };

const ROLE_NOTES: Record<(typeof ROLES)[number], string> = {
  sales: "Summary tables only, no patient rows.",
  supervisor: "Patients by initials, claims and encounters.",
  analyst: "Patient keys instead of initials, plus the metrics.",
};

// Login and logout are links (GET), not forms: form-action 'self' would block the form's
// redirect to Cognito.
export default async function LoginPage({ searchParams }: PageProps<"/login">) {
  const { error } = await searchParams;
  const message = loginMessage(typeof error === "string" ? error : undefined);
  const { config, session } = await pageSession();
  const dev = devLoginAllowed(config);

  return (
    <>
      <h1>Log in</h1>
      {message !== null && (
        <p className={styles.notice} role="alert" data-testid="login-error">
          <Signal kind="caution" />
          {message}
        </p>
      )}
      {session !== null && (
        <p>
          You are logged in as <span className="role-name">{session.role}</span>. <Link href="/ask">Ask a question</Link>{" "}
          or <a href="/api/auth/logout">log out</a>.
        </p>
      )}

      {config.authMode === "cognito" && (
        <p>
          <a className={styles.primary} href="/api/auth/login">
            Log in with your ClaimLens account
          </a>
        </p>
      )}

      {config.authMode === "dev" && dev && (
        <>
          <p className="lead">
            Local login: pick a role. The dev issuer on this machine gives the web a token for it; the agent and the MCP
            server check it as they would Cognito&apos;s.
          </p>
          <ul className={styles.roles}>
            {ROLES.map((role) => (
              <li key={role} className={styles.role}>
                <h2 className={styles.roleName}>{role}</h2>
                <p className={styles.note}>{ROLE_NOTES[role]}</p>
                <a className={styles.choose} href={`/api/auth/dev-login?role=${role}`} data-testid={`login-${role}`}>
                  Log in as {role}
                </a>
              </li>
            ))}
          </ul>
        </>
      )}

      {config.authMode === "dev" && !dev && (
        <p className={styles.notice} role="alert">
          <Signal kind="caution" />
          Dev login is off: it works only when the app runs on this machine, on http://localhost or http://127.0.0.1.
        </p>
      )}
    </>
  );
}
