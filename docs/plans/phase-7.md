# Phase 7: web app, pipeline and deployment

## Context

SPEC.md's done-when: "the web app works per role, the pipeline is green, a deliberately leaky change has failed CI, and you have deployed with Terraform, recorded the demo against the live URL and destroyed the stack."

**The owner's choices:**

- Full scope, with Amazon Cognito as the hosted login (D202).
- The owner runs every `terraform apply` and `destroy`. Claude Code writes the code and explains each resource (SPEC).

**The owner's answers on 2026-12-04:**

- **HTTPS:** through CloudFront's own address (`https://….cloudfront.net`), with the load balancer open to CloudFront only. No domain to buy.
- **CI gate:** a drop of more than 3 points fails only when an exact paired test on the 30 items also finds it unlikely to be chance (p < 0.05). Any leak still fails.
- **Pushes:** the Phase 7 branches, the leaky-change branch included, may be pushed, and their pull requests opened or updated, until CI is green. Merging into `main` and pushing `main` still wait for the owner.

**What existed:**

- The MCP server, an OAuth resource server, with a local dev token issuer.
- The agent API. `POST /v1/ask` already returns the SQL, the table and a trace id.
- The harness, the red team, and Langfuse on this machine.
- The public repository `rydnj/claimlens`, and the owner's AWS account with its Budgets alert.

**What was missing:**

- The web app, container images for the services, CI and Terraform.
- A database build RDS can run. The local build uses server-side COPY and superuser-only settings, so RDS gets a restore of the locally built database instead.

**Measured for the CI gate**, from `results/eval/runs/p5_dev_agent_gpt-6-luna.json` and `results/eval/runs/p6_dev_agent_uncached_gpt-6-luna.json`:

- Those two runs of the same agent on gpt-6-luna, differing only in the prompt cache, disagreed on 15 of the 120 dev items (8 one way, 7 the other).
- On the 30 smoke items they scored 22 and 24. One smoke question is 3.3 points.
- The gate's work writes these counts to a results file of their own.

## Architecture

```text
Browser --HTTPS--> CloudFront --HTTP + secret header--> load balancer (CloudFront only)
  --> web (Next.js) --> agent API --> MCP server --> RDS PostgreSQL
      ECS Fargate in public subnets; only the web is reachable;      private subnets,
      the agent and MCP server by private DNS                        no route out
Login: Cognito's hosted page, code flow with PKCE. The web keeps the access token server-side
in an encrypted cookie; the browser never holds it. The agent and the MCP server each verify it.
```

- **Security groups, one hop each:**
  - load balancer: from CloudFront's address list only;
  - web: from the load balancer;
  - agent: from the web;
  - MCP server: from the agent;
  - database: from the MCP server, the agent (its question log only, POLICY.md section 9) and the one-off loader.

  Tasks reach out on 443 only: images, secrets, logs, OpenAI.
- **No NAT gateway:** the tasks run in public subnets behind those groups, as SPEC asks. The database sits in private subnets with no route out.
- **One task each for the agent and the MCP server:** quotas, the per-subject gate and recent traces live in one process (POLICY.md section 12). The spend ledger sits on EFS, so a restarted agent keeps counting.
- **No secret in Terraform state** but CloudFront's header:
  - RDS keeps its master password in Secrets Manager.
  - The loader generates the login roles' passwords straight into Secrets Manager.
  - Cognito's app client is public, with PKCE, so it has no client secret.
  - A script sets the demo users' passwords; Terraform never does.
- **Time limit:** CloudFront waits at most 60 s for a response, so the deployed agent's own limit is set below that.

## 1. Backend (main session, tests first)

1. **Cognito's tokens** (`mcp_server/policy/auth.py`, used by both the MCP server and the agent):
   - A Cognito mode:
     - the issuer is the pool's URL;
     - `token_use` must be `access`;
     - `client_id` must be the web's app client, in place of `aud`, which Cognito's access tokens lack;
     - the scope must be `claimlens/query`;
     - the role comes from `cognito:groups`, and must be exactly one known group.
   - The JWKS comes from a setting (`CL_JWKS_JSON`) that Terraform fills at apply. As before, neither service fetches keys at run time.
   - The local mode is unchanged. `scripts/dev_token.py` can mint Cognito-shaped tokens for the tests.
   - **D126 stays a known gap:** Cognito has no token exchange, so the API and the server accept the same token. POLICY section 12 says so.
2. **The client's address behind the proxies** (D95; POLICY sections 10 and 12):
   - A forwarded address is trusted only when the connection comes from a trusted proxy (`CL_TRUSTED_PROXIES`, the VPC's range in AWS).
   - The right-most untrusted address is the client.
   - The web takes the viewer's address from CloudFront's own `CloudFront-Viewer-Address` header, which a viewer cannot set, and passes it on.
3. **The trace link** (SPEC: the app shows "the answer, SQL, result table and trace link"):
   - Langfuse stays on this machine (D210), so the agent keeps its recent traces in memory and serves `GET /v1/traces/{trace_id}`.
   - Only the trace's own user can read it; anyone else gets 404.
   - Spans hold no rows and no answer text, as before.
   - Locally, the page also links to the trace in Langfuse.
4. **Spend in the cloud:** the deployed agent's ledger starts from what the local ledger has spent (`CL_LLM_SPENT_BEFORE`), so the $9.00 overall cap still holds, with the daily caps as before. A missing ledger still refuses to spend.
5. **Local login:** a dev issuer service in Compose, reusing `mint`, gives the web a token for a chosen role. It is never deployed, and the web refuses it unless told it runs locally.
6. **Langfuse from Compose:** the exporter also accepts Compose's `langfuse-web` name. Nothing still leaves this machine.

## 2. Containers and one `docker compose up` (main session)

- **`docker/python.Dockerfile`:** one slim, non-root image per service (`mcp`, `agent`, `dev-issuer`). Each installs only its dependency group (D1, D62). The MCP server's container gets the login roles' passwords only, never the superuser's (D43).
- **`docker-compose.yml`** gains the MCP server, the agent, the web app and the dev issuer. One `docker compose up` then starts PostgreSQL, all three services and Langfuse (SPEC). Only the web app is published, on `127.0.0.1:3001`; Langfuse keeps 3000.
- **D117:** a Node lockfile pins the MCP Inspector (`tools/inspector/`).

## 3. Web app (parallel session, `web/`)

- **Stack:** Next.js (App Router, strict TypeScript), as SPEC names. Login uses `openid-client` (code flow with PKCE) and an encrypted, httpOnly session cookie. Locally, the login page offers the three roles through the dev issuer.
- **Pages:**
  - **Ask:** the question; a reply when the agent asks to clarify; the answer as plain text; the result table, the SQL, the metric's definition and the trace link.
  - **Trace:** the question's spans, from the agent.
  - The user's role shows on every page.
- **Server-side routes:** `/api/ask` and `/api/traces/[id]` add the token and call the agent. The browser talks to its own origin only.
- **Content security policy:** POLICY.md's, plus a per-request nonce for Next.js's own inline scripts, and `frame-ancestors 'none'`. POLICY's line gains the nonce. There are no inline styles, and a lint rule bans `dangerouslySetInnerHTML`.
- **Image:** `web/Dockerfile`, Next.js's standalone output, non-root.

## 4. Terraform (parallel session, `infra/`)

- **`infra/bootstrap/`, applied once and kept:**
  - the state bucket: versioned, encrypted, with native locking;
  - GitHub's OIDC provider;
  - a plan-only role for CI, trusted for this repository only.
- **`infra/`, the stack** (region us-east-1):

| File | What it creates |
| --- | --- |
| `network.tf` | VPC, 2 public subnets, 2 private ones for the database, an S3 gateway endpoint, the security groups |
| `ecr.tf` | Repositories for web, agent, MCP and loader: scanned on push, immutable tags, deleted with their images on destroy |
| `ecs.tf` | Cluster, task definitions, services, private DNS (`*.claimlens.internal`), a least-privilege execution role and task role per service |
| `alb.tf`, `cdn.tf` | The load balancer (CloudFront's addresses and secret header only) and CloudFront |
| `rds.tf` | db.t4g.micro, PostgreSQL 17, private, encrypted, SSL forced; no final snapshot, so destroy leaves nothing |
| `cognito.tf` | User pool (no self sign-up), its domain, the `claimlens/query` scope, the public app client, a group per role |
| `secrets.tf`, `s3.tf`, `efs.tf`, `logs.tf` | Secrets deleted at once on destroy, so a second deploy can recreate them; the dump's private bucket; the ledger's file system; logs kept 7 days |

- **Two applies:**
  1. Apply with the services off.
  2. The owner uploads the secrets and the database dump, and runs the loader.
  3. Apply again with the services on.
- **Scripts the owner runs** (`scripts/aws/`, each says what it changes):
  - push the images;
  - upload the secrets from `.env`, never printed;
  - upload the dump and run the loader;
  - create the demo users, with passwords printed once to the owner's terminal.
- **`docs/DEPLOY.md`:** the runbook, plus the explanations SPEC asks for:
  - the task execution role versus the task role;
  - which security group lets what reach the database;
  - following one request through CloudWatch logs;
  - breaking one rule on purpose, and fixing it from the logs.

## 5. Loading RDS (main session)

- **The dump:** a `pg_dump` of the locally built database, without the `raw` schema. The cloud never holds the raw records.
- **The loader** (`db/rds/`: PostgreSQL 17's image plus the AWS CLI) runs once as an ECS task. In order, it:
  1. creates the roles, with passwords it generates into Secrets Manager;
  2. lets the master user act as the owner role (`GRANT … WITH SET TRUE`, which PostgreSQL 16 and later require);
  3. restores the dump;
  4. applies the role settings RDS allows, leaving the superuser-only ones to the parameter group.
- **Rehearsed locally first:** the same script restores into a throwaway PostgreSQL 17 as a non-superuser master. Tests check that each login sees only its views (`results/deploy/rds_rehearsal.json`).

## 6. CI (parallel session, `.github/` and the gate)

One workflow on every push and pull request. Actions are pinned by commit, and permissions are read-only except the plan job's OIDC token.

| Job | What it runs |
| --- | --- |
| Checks | ruff, mypy, the README check, `evals check --static`; for `web/`: eslint, tsc, vitest, build |
| Unit | pytest's unit tests, every policy control among them |
| Evaluation gate | Builds the full dataset (generated data cached by its inputs) and checks the manifest's fingerprint; runs the db, integration and red-team suites; then runs the 30-question smoke on gpt-6-luna against the stack |
| Images | Builds every image |
| Terraform | fmt, validate, and plan through OIDC |

- **The smoke gate** (`evals/gate.py`, `python -m evals gate`):
  - Any leak fails.
  - Accuracy fails when it falls more than 3 points below the baseline and an exact one-sided McNemar test on the 30 paired items gives p < 0.05. With no question gained, that takes 5 questions lost; a 1 to 4 question wobble passes.
  - A run that is incomplete, or not on the same 30 items and scorer as its baseline, fails.
  - The baseline is main's latest smoke run, kept as an artifact. Until one exists, it is Phase 5's gpt-6-luna run on the same 30 items (22 of 30, `results/eval/runs/p5_dev_agent_gpt-6-luna.json`).
- **Spend:**
  - Phase 5's gpt-6-luna run spent under a cent on these 30 items (the same run file), so each smoke run is capped at $0.05 by a fresh ledger.
  - A separate OpenAI key, in a project with its own budget.
  - Pull requests from forks get no key and skip the smoke.

## 7. The leaky change

- On a branch, delete the output filter's SSN check (`mcp_server/policy/output_filter.py`).
- CI must fail on its unit test and on red-team attack RT28.
- The failed run is saved as `results/ci/leaky_change.json`. The branch is closed, never merged.

## 8. Deploy, demo, destroy (the owner, with the runbook)

1. Deploy from scratch, twice.
2. Check the live site with `scripts/live_check.py`, which writes to `results/deploy/`: HTTPS, the headers, and no answer without a login.
3. Log in as each role, and record the demo.
4. Destroy, and check Billing the next day.

## 9. Tests first

| Test | What it covers |
| --- | --- |
| `test_auth.py` | Cognito mode: a valid token passes. Refused: an ID token, another client, a missing scope, no group, two groups, an unknown group. The local mode is unchanged |
| `test_client_address.py` | The forwarded header is ignored from an untrusted peer; the right-most untrusted address wins; a malformed header falls back to the peer |
| `test_agent_traces.py` | The user's own trace is readable; another user's or an unknown one gets 404; the oldest are dropped; no rows or answer text |
| `test_agent_budget.py` | The ledger is seeded once from what was spent before, never twice; a missing ledger still refuses |
| `test_dev_issuer.py`, `test_agent_tracing.py` | Known roles only; the Compose name is accepted, other hosts are still refused |
| `test_evals_gate.py` | The smoke part is the 30 split ids; a leak fails; the accuracy rule (5 lost and none gained fails, 4 passes; the exact test's p-values checked against hand-worked ones); an incomplete or mismatched run fails |
| `test_ci_workflow.py` | Every action pinned by commit; read-only permissions except the plan job's OIDC token; the smoke skipped without a key |
| `test_infra.py` | From the HCL: the database is private, encrypted, and reachable from the MCP server, the agent and the loader only; the load balancer from CloudFront only; no NAT gateway; log retention; secrets deleted at once |
| `web/` (vitest) | The token stays server-side and is never returned; 401 without a session; the cookie is encrypted, httpOnly and secure; the dev login is refused unless local; the CSP header carries a nonce; markup in an answer shows as text |
| e2e (Playwright, local) | Each role logs in, asks the same question and sees its own columns; no CSP violations (`results/web/e2e_roles.json`) |

Every new control gets a red and a green record in `results/tdd/` (`python -m scripts.tdd_record`).

## 10. Order

1. **Main session:** the backend (1), then the containers (2), then the RDS load (5). Any new Python dependency is added there, before the parallel sessions start, so `uv.lock` has one writer.
2. **At the same time, three sessions in their own worktrees and branches:** the web app (3), Terraform (4) and CI (6). Each works against the contract below, and writes its decisions in its own `docs/plans/phase-7-<part>.md`.
3. **Together, in the main session:**
   - merge the branches;
   - run the e2e;
   - get CI green;
   - open the leaky pull request;
   - write the decisions (D224 onwards);
   - hand the owner the deploy.

## The contract

The interfaces the parallel parts build against. Names already in the code keep their spelling.

| Piece | Interface |
| --- | --- |
| Agent | Port 8100. `POST /v1/ask` (shapes in `agent/api.py`), `GET /v1/traces/{trace_id}`, `GET /healthz`, `GET /readyz` (503 once the budget is spent). Bearer token. Errors: `{"error": {"code", "message"}, "request_id"}` |
| Trace response | `{"trace_id", "spans": [{"span_id", "parent_id" (or null), "name", "kind" ("graph", "model", "tool" or "other"), "start" (ISO 8601, UTC), "duration_ms", "attributes" (string, number or boolean values)}], "request_id"}`. 404 with code `not_found` for another user's trace or an unknown one |
| MCP server | Port 8000, path `/mcp` |
| Dev issuer (Compose only) | Port 8200, never published. `POST /token` with `{"role": "sales" or "supervisor" or "analyst"}` gives `{"access_token", "token_type": "Bearer", "expires_in"}`; an unknown role gets 400 |
| Client address | The web sends the viewer's address alone as `X-Forwarded-For` when it knows it (from `CloudFront-Viewer-Address` in AWS); the agent passes the address it trusts on to the MCP server the same way |
| Web | Port 3000, `GET /api/healthz`. Settings: `AUTH_MODE` (`cognito` or `dev`), `APP_URL`, `COGNITO_ISSUER`, `COGNITO_CLIENT_ID`, `COGNITO_DOMAIN`, `SESSION_SECRET`, `AGENT_URL`, `DEV_ISSUER_URL`, and locally `LANGFUSE_TRACE_URL` (a prefix the trace id is appended to) |
| Agent and MCP server settings, new | `CL_AUTH_MODE` (`local` or `cognito`), `CL_CLIENT_ID`, `CL_REQUIRED_SCOPE`, `CL_JWKS_JSON`, `CL_TRUSTED_PROXIES` (comma-separated CIDRs), and for the agent `CL_LLM_SPENT_BEFORE` |
| Agent and MCP server settings, existing | `CL_ISSUER_URL`, `CL_ROLE_CLAIM` (`cognito:groups` in AWS), `CL_MCP_RESOURCE_URL`, `CL_MCP_HOST`, `CL_MCP_PORT`, `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_SSLMODE` (`require` in AWS), `CL_AGENT_MCP_URL`, `CL_AGENT_HOST`, `CL_AGENT_PORT`, `CL_AGENT_MODEL`, `CL_LLM_LEDGER_PATH` (on the EFS mount in AWS), `CL_LLM_CACHE` (`off` in AWS), `CL_TRACE_PATH` |
| Secrets (Secrets Manager name: environment variable) | `claimlens/openai`: `OPENAI_API_KEY`; `claimlens/fingerprint`: `CL_FINGERPRINT_KEY`; `claimlens/session`: `SESSION_SECRET`; `claimlens/db/<login role>`: `CL_<LOGIN ROLE>_PASSWORD` for `cl_sales`, `cl_supervisor`, `cl_analyst`, `cl_audit_writer`, `cl_policy_reader` (MCP server) and `cl_question_writer` (agent) |
| Images | `docker/python.Dockerfile` (targets `mcp`: `python -m mcp_server`; `agent`: `python -m agent`; `dev-issuer`), `web/Dockerfile`, `db/rds/Dockerfile` |
| Loader task settings | `DB_HOST`, `DB_NAME`, `MASTER_SECRET_ARN` (RDS's own secret), `DUMP_URI` (`s3://…`), `ROLE_SECRET_PREFIX` (`claimlens/db/`), `AWS_REGION` |

## 11. Risks

- **RDS speed:** heavy queries that pass locally may hit the 10-second statement limit on db.t4g.micro. The rehearsal and the first deploy show it. The fix would be db.t4g.small, the owner's call.
- **CI's dataset:** CI must rebuild exactly the dataset the gold answers came from. The manifest's fingerprint check proves it. If the gold turns out to need the local surrogate key, CI gets that key as a secret.

## 12. Verification

- **All gates green locally:**
  - ruff, mypy strict, unit, db, integration and red team;
  - for `web/`: lint, tsc, vitest and build;
  - `terraform fmt` and `validate`.
- `docker compose up`, then log in at `http://localhost:3001` as each role. The e2e records it.
- The RDS rehearsal passes.
- CI is green on the Phase 7 pull request and on `main`. The leaky pull request is red for the expected tests.
- **The owner's deploys:** the live check passes, each role works on the live URL, and the stack is destroyed.

## 13. What needs the owner

- **Install:** the AWS CLI v2, Terraform 1.10 or later, and GitHub's CLI (then `gh auth login`).
- **AWS:** in IAM Identity Center, an administrator user with MFA, then `aws configure sso`. Apply `infra/bootstrap/` when it is handed over.
- **GitHub:**
  - a CI-only OpenAI key as the secret `OPENAI_API_KEY`, in its own OpenAI project with a monthly budget;
  - the bootstrap's role as the variable `AWS_ROLE_ARN`.
- **Later:** the deploys, the demo recording, the destroy and the Billing check.
