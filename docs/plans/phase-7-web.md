# Phase 7: the web app's decisions

The web app in `web/`, built in its own session against `docs/plans/phase-7.md` (section 3 and "The contract"). Each decision gives the choice, the alternatives and why, as `docs/DECISIONS.md` does; the main session folds them in there (D224 onwards). They are numbered W1 to W18 here only.

## What was built

- **Pages:** `/login` (the three roles in dev mode, one link to Cognito in cognito mode), `/` (ask: the question, a reply box when the agent asks to clarify, the answer as text, the table, the SQL, the metric and the trace links) and `/traces/<trace id>` (the spans). The role shows in the header of every page.
- **Routes:** `/api/ask` (POST), `/api/traces/[id]`, `/api/session`, `/api/healthz`, and `/api/auth/login`, `/callback`, `/dev-login` and `/logout`.
- **Checks:** `npm run lint`, `typecheck`, `test` (123 Vitest tests), `build` and `e2e` (9 Playwright tests against a mock agent) all pass. The red and green records are `results/tdd/web-*-red.txt` and `web-*-green.txt`; the e2e's record is `results/web/e2e_roles_mock.json`.
- **Image:** `web/Dockerfile`, checked by a build and a run on a read-only root file system with every capability dropped.

## Decisions

Each decision below is also in [docs/DECISIONS.md](../DECISIONS.md), numbered D244 to D261 (W1 to W18).

### W1. Next.js 16.5, its `proxy.ts` for the headers
- **Choice:** Next.js 16.5.0 (App Router, Turbopack builds), React 19.3, strict TypeScript. The per-request policy is set in `web/proxy.ts`, which is what Next.js 16 calls middleware: the file convention was renamed, and its own CSP guide (`node_modules/next/dist/docs/app/guides/content-security-policy.md`) now uses it.
- **Alternatives:** `middleware.ts`, deprecated in 16 and warned about at every build; Next.js 15.
- **Why:** the plan names Next.js; 16.5 is current, and the renamed file is its documented way. It runs on the Node.js runtime, as the routes do.

### W2. The content security policy, exactly, with a nonce
- **Choice:** every response the proxy sees (pages and API routes; not the hashed static files) carries `default-src 'self'; script-src 'self' 'nonce-<random>'; style-src 'self'; img-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'`. The nonce is 128 random bits, fresh per request. The proxy sets the policy on the request too, which is where Next.js reads the nonce for its own inline scripts, and replaces whatever policy or `x-nonce` the client sent. `next dev` alone adds `'unsafe-eval'` and inline styles (React's debugging and the dev overlay need them); a production build never does, and a test checks it.
- **Alternatives:** `'strict-dynamic'`, as Next.js's example has; Subresource Integrity hashes, which allow static pages; `'unsafe-inline'`.
- **Why:** this is POLICY.md's policy plus the nonce and `frame-ancestors 'none'` (plan, section 3). `'strict-dynamic'` is not needed: Next.js's chunks load from `'self'`. SRI is still experimental in Next.js. The e2e shows the policy holds: no violation on any page, while an injected inline script is blocked.

### W3. Every page renders per request
- **Choice:** the root layout awaits `connection()` and reads the session, so every page, the 404 page included, renders per request and gets the nonce. Cache Components (with its partial prerendering) and partial prefetching, which `create-next-app` 16.5 turns on, are left off.
- **Alternatives:** static pages with a hash-based policy.
- **Why:** a nonce exists only per request, and Next.js's guide says prerendered shells cannot carry one. The pages show the user's role anyway, so none could be static.

### W4. The session: a sealed cookie, nothing in clear
- **Choice:**
  - The session is a JWE (`dir`, A256GCM, `jose`), holding the access token, its expiry, the subject, the role and the login mode, and expiring with the token.
  - The key comes from `SESSION_SECRET` by HKDF-SHA256 (at least 32 characters, else the app reports itself unconfigured). A pending Cognito login is sealed under a second derived key, so neither cookie stands in for the other.
  - The cookie is httpOnly, SameSite=Lax, path `/`, and on https Secure with the `__Host-` prefix (`__Host-cl_session`), so no other host or path can set or read it. On http://localhost it is `cl_session`, without Secure.
  - A session made in dev mode is no session in cognito mode. No refresh token is kept: when the token expires, the user logs in again.
- **Alternatives:** a server-side session store; `iron-session`; a signed but readable cookie; keeping Cognito's refresh token.
- **Why:** one container per service and no shared store (plan, Architecture); a JWE keeps the token unreadable in the browser with one small dependency the login library already needs. A refresh token would add a long-lived secret to the cookie for a demo whose sessions last an hour.

### W5. Cognito: the code flow with PKCE, from a public client
- **Choice:**
  - `openid-client` 6 discovers the pool from `COGNITO_ISSUER` once per process (retried if it fails), and sends the browser to the authorize endpoint with S256 PKCE, `state`, a `nonce`, scope `openid claimlens/query` and redirect URI `<APP_URL>/api/auth/callback`. The client has no secret (`None()`), so the token request carries `client_id` and the verifier only.
  - The callback URL is built from `APP_URL`, never from the request: the request reaches the web through CloudFront and the load balancer, with another host.
  - After the exchange (state and ID-token nonce checked by `openid-client`), the access token's claims are checked as the agent will check them: `token_use` access, this `client_id`, this issuer, the `claimlens/query` scope, the ID token's subject. The role comes from its `cognito:groups`: exactly one group, one of the three, or the login is refused (`/login?error=role`).
  - Logout clears the cookie and goes to `<COGNITO_DOMAIN>/logout?client_id=…&logout_uri=<APP_URL>/`.
- **Alternatives:** Auth.js (NextAuth); Amplify; verifying the access token's signature in the web too.
- **Why:** the plan names `openid-client` and PKCE. The token comes straight from Cognito's token endpoint over TLS, and the agent and the MCP server verify its signature on every call (plan, section 1); the web reads its claims to refuse a login early and to show the role, never to grant anything. Checking the signature here would need the pool's keys at run time, which the services deliberately avoid (`CL_JWKS_JSON`).

### W6. Dev login: local only, decided from `APP_URL`
- **Choice:** `/api/auth/dev-login?role=<role>` gets a token from `DEV_ISSUER_URL` (`POST /token`, `{"role"}`) only when `AUTH_MODE=dev` and `APP_URL` is `http:` on `localhost` or `127.0.0.1`. Otherwise it answers 403 before the issuer is asked, and the login page offers no roles. The session's subject and expiry come from the token's own claims, read without verification, since the agent verifies it.
- **Alternatives:** trusting `AUTH_MODE` alone; checking the request's Host header; also allowing `[::1]` or https on localhost.
- **Why:** the issuer mints a token for any role, so a deployed app must refuse it even if `AUTH_MODE=dev` were set by mistake; `APP_URL` is configuration, not something a request can claim. The task's rule names http on localhost or 127.0.0.1, and nothing wider is needed.

### W7. Login and logout are links
- **Choice:** both are GET links (`<a>`, never prefetched), not forms.
- **Alternatives:** POST forms; a server action.
- **Why:** `form-action 'self'` would block a form whose response redirects to Cognito. The cost is that another site could log a user out with a link (logout CSRF); a login cannot be forced the same way in cognito mode, since the callback checks the state kept in the user's own pending cookie.

### W8. `/api/ask`: JSON in, the agent's fields out
- **Choice:**
  - Only `application/json` is accepted (415 otherwise), at most 16 KiB, and only `question` and `clarification` (1 to 1,000 characters each) are passed on, as `AskRequest`.
  - The agent's answer is copied field by field into `lib/types.ts`'s shapes, without `usage`: nothing else it sends reaches the browser.
  - Errors keep the agent's envelope and status, but the message is the web's own for that code (`lib/messages.ts`), and unknown codes get a general one. The agent's 401 clears the session and answers 401 with `login: "/login?error=expired"`; the page goes there.
  - The call times out after 58 s.
- **Alternatives:** passing the agent's body and messages through; a CSRF token.
- **Why:** a cross-site page cannot send JSON without a preflight this app never allows, and the cookie is SameSite=Lax, so a token adds nothing. Copying by field means a token, a stack trace or a provider's text cannot leak through a field the web did not expect (a test sends one). CloudFront waits at most 60 s (plan, Architecture).

### W9. The viewer's address, from CloudFront only
- **Choice:** in cognito mode the routes and the trace page read `CloudFront-Viewer-Address` (IP, colon, port; IPv6 unbracketed), split at the last colon, check the address with `net.isIP` and the port as a number, and send the address alone as `X-Forwarded-For`. In dev mode, or when the header is missing or malformed, no `X-Forwarded-For` is sent. The browser's own `X-Forwarded-For` is never passed on.
- **Alternatives:** passing the incoming `X-Forwarded-For` along; sending it in dev mode as well.
- **Why:** a viewer cannot set CloudFront's header, but can set `X-Forwarded-For` (D95). Locally there is no proxy to vouch for an address.

### W10. Everything from the agent is text
- **Choice:** answers, column names, cells, SQL, metric definitions and span names and attributes are React text children, shown with `white-space: pre-wrap`. ESLint makes `react/no-danger` an error, forbids `style` props (`react/forbid-dom-props`, `react/forbid-component-props`) and `next/font` imports. Styles are CSS modules and one stylesheet.
- **Alternatives:** a markdown renderer with sanitizing.
- **Why:** the agent's answers hold no markup (D139), and text needs no sanitizer. Tests render `<img src=x onerror=alert(1)>`, markdown images and links, and script tags in each place, and find no element; the e2e repeats it in Chromium.

### W11. The trace page fetches on the server
- **Choice:** `/traces/<id>` calls the agent from the server with the session's token, after checking the id is 32 hex digits (otherwise 404 without a call), and shows the spans in tree order, indented by depth with classes. A span whose kind is not one of the contract's four makes the whole trace unreadable (502), rather than half shown. The Langfuse link appears only when `LANGFUSE_TRACE_URL` is set, an http(s) prefix the id is appended to.
- **Alternatives:** the browser calling `/api/traces/[id]`; showing spans as raw JSON.
- **Why:** a server render needs no client code and keeps the token on the server. `/api/traces/[id]` serves the same data for scripts.

### W12. The health check reports bad settings
- **Choice:** `/api/healthz` answers 200 `{"status":"ok"}` without a login while the settings load, and 503 `{"status":"misconfigured"}` otherwise, naming nothing; the settings at fault go to the server's log.
- **Alternatives:** always 200.
- **Why:** a task started without, say, `SESSION_SECRET` would otherwise pass the load balancer's check and serve errors; failing it lets ECS replace the task, and a deployment circuit breaker, if one is set, roll back.

### W13. Vitest calls the routes directly
- **Choice:** the tests call the route handlers and the proxy as functions with `NextRequest`s, with `fetch` stubbed to stand in for the agent, the dev issuer and a fake Cognito pool (a key made per test run); components render in jsdom. `web/scripts/tdd-record.mts` writes the records in `scripts/tdd_record.py`'s layout (title, command, each failing test with its first error line, the counts), with local paths stripped. The red records ran against stubs that threw, so each test failed on its own.
- **Alternatives:** testing through a running server; `next/experimental/testmode`.
- **Why:** direct calls need no server and no network, and run in about a second. Pages, which are async server components Vitest cannot render, are covered by the e2e.

### W14. The e2e runs against a mock, and can run against the stack
- **Choice:**
  - `web/e2e/mock/server.mts`, run by Node 24 as TypeScript, is both the dev issuer and the agent: canned per-role answers shaped like `AskResponse`, after `tests/integration/test_agent_e2e.py`'s question asked by every role, "Who are the top five patients by charges?" (supervisor: `initials`, `charges`; analyst: `patient_key`, `charges`; sales: declined, no table). Its tokens are JWT-shaped but unsigned, known by value. Its rows are made up.
  - Playwright starts the mock and the production build's standalone server (as the image runs it), in dev mode on 127.0.0.1.
  - Each role logs in, asks, and the test checks the status, the columns, that the answer's text is exactly the agent's with no element inside, the trace page's spans, the httpOnly cookie, that no response the browser got holds a JWT, and that no policy violation was reported (console messages and `securitypolicyviolation` events). A control test proves the detection works: an injected inline script is blocked and reported.
  - With `E2E_BASE_URL` set (for Compose, `http://localhost:3001`, which must equal the web's `APP_URL`), nothing is started, the mock-only tests are skipped, and the record goes to `results/web/e2e_roles.json` instead of `e2e_roles_mock.json`. Against a real model the checks are on the identifying columns only, and sales may also get a summary answer without patient columns.
- **Alternatives:** intercepting requests inside Playwright; the real agent with a scripted model.
- **Why:** the mock makes the e2e runnable now, with no model and no spend, and in CI. Checking the identifying columns, not exact names, keeps the same test valid against a model that names its columns its own way.

### W15. The image
- **Choice:** `node:24.23.0-trixie-slim`, pinned by its multi-platform index digest; `npm ci --ignore-scripts` in a dependency stage; `next build` with standalone output; a runtime stage with only the standalone server and the static files, owned by root and run as the image's `node` user (uid 1000), with npm and yarn removed, port 3000, and a `HEALTHCHECK` on `/api/healthz`. The build context is `web/` alone, and `web/.dockerignore` keeps `.env` files, local builds and tests out of it.
- **Alternatives:** Alpine; distroless Node; `next start` with the full `node_modules`.
- **Why:** slim Debian matches the glibc builds of Next.js's native packages, and the standalone output is a fraction of `node_modules`. The image was built, then run with `--read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges`: health, headers, dev login and a question all worked, as uid 1000. ECS can therefore run it with a read-only root file system.

### W16. Versions
- **Choice:** exact pins in `package.json` and a committed `package-lock.json` (lockfile 3, with the Linux and macOS native packages): Next.js 16.5.0, React 19.3.1, `openid-client` 6.9.1, `jose` 6.2.19, TypeScript 5.9.3, ESLint 10.16.0 with `eslint-config-next` 16.5.0, Vitest 5.1.2, Playwright 1.65.2, `@types/node` 24. `engines` asks for Node 24.15 or later.
- **Alternatives:** TypeScript 6 or 7; ESLint 9.
- **Why:** `eslint-config-next` and typescript-eslint both declare TypeScript below 6.1, and `create-next-app` 16.5 itself installs TypeScript 5. ESLint 9 is out of support (npm says so on install); `create-next-app` 16.5 itself pairs ESLint 10 with these plugins. Three of them (`react`, `jsx-a11y`, `import`) still declare ESLint 9 as their peer, so npm warns; the rules this app relies on were checked to run under ESLint 10.

### W17. No telemetry
- **Choice:** the image sets `NEXT_TELEMETRY_DISABLED=1`; CI should set it too, and the e2e's web server has it.
- **Alternatives:** `next telemetry disable`, which writes to the user's global settings.
- **Why:** as with Langfuse's telemetry (D209), nothing about this project leaves the machine unasked.

### W18. Small choices
- **Choice:** the session route returns the role and expiry only, not the subject; the Ask button stays disabled until the page has hydrated, so a click before the script runs cannot submit a GET with the question in the URL; `poweredByHeader` is off; the client follows a 401's `login` only to a path on this site.
- **Why:** each removes a way for information to leave the page or the server without a reason to.

## For the other parts of Phase 7

- **Compose (main session):** build context `./web`. Settings: `AUTH_MODE=dev`, `APP_URL=http://localhost:3001`, `SESSION_SECRET` (from `.env`, 32 characters or more), `AGENT_URL=http://agent:8100`, `DEV_ISSUER_URL=http://dev-issuer:8200`, and optionally `LANGFUSE_TRACE_URL=http://localhost:3000/project/<project id>/traces/`. Publish `127.0.0.1:3001:3000`. Then `cd web && E2E_BASE_URL=http://localhost:3001 npm run e2e` (after `npx playwright install chromium`) writes `results/web/e2e_roles.json`; each role's question is one real question's model calls.
- **CI:** in `web/`: `npm ci`, then `npm run lint`, `typecheck`, `test`, `build`; for `e2e`, `npx playwright install --with-deps chromium` after the build. Node 24; set `NEXT_TELEMETRY_DISABLED=1`. npm's peer warning about ESLint 10 is expected (W16).
- **Terraform:**
  - Cognito's app client: public (no secret), code flow only, scopes `openid` and `claimlens/query`, callback `<APP_URL>/api/auth/callback`, sign-out URL `<APP_URL>/`. `COGNITO_DOMAIN` is the hosted domain's origin (`https://<prefix>.auth.us-east-1.amazoncognito.com`); `COGNITO_ISSUER` is `https://cognito-idp.us-east-1.amazonaws.com/<pool id>`.
  - CloudFront: the default behavior must not cache and must forward cookies, query strings and the `CloudFront-Viewer-Address` header (an origin request policy that adds it); `/_next/static/*` may be cached.
  - The load balancer's health check: `GET /api/healthz` on port 3000.
  - The web task needs outbound 443 to Cognito (discovery and the token endpoint), and `SESSION_SECRET` from `claimlens/session`. It runs with a read-only root file system if given a writable `/tmp`.
