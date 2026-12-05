# Phase 7 review

- **Change reviewed:** `main...phase-7` at `bf1c4de`. The review read the diff path by path, as SPEC.md's working pattern asks: as a senior engineer at a health insurer would before it ships.
- **Read first:** CLAUDE.md; docs/SPEC.md (Phase 7 and the safety section); docs/plans/phase-7.md; docs/POLICY.md; docs/DEPLOY.md; docs/DECISIONS.md D224 to D308.
- **Ran:** the unit tests (`.venv/Scripts/python.exe -m pytest tests/unit -m unit -q`). Result: 2238 passed, 5 skipped. The five skips are the POSIX permission-bit tests, which don't run on Windows.
- **Not run:** `terraform` or anything that calls AWS; the Compose stack; the web's npm and Playwright tests. See "What this review could not verify" at the end.

| Severity | Count | Findings |
|---|---|---|
| Critical | 0 | |
| High | 1 | H1 |
| Medium | 3 | M1, M2, M3 |
| Low | 9 | L1 to L9 |

**Worst finding:** H1. The Terraform plan job fails on every CI run once `AWS_ROLE_ARN` is set, in three independent ways, and no test catches it.

Nothing in the change gives one role another role's data, or one user another user's data. The token checks, the session, trace access and the network path all held up. They are listed under "Checked and found sound" below.

---

## Critical

None.

---

## High

### H1. The Terraform plan job fails on every run once `AWS_ROLE_ARN` is set

**Where:**
- `.github/workflows/ci.yml:271`: the job's condition.
- `.github/workflows/ci.yml:297-298`: the init and plan commands.
- `infra/main.tf:30`: `backend "s3" {}`.
- `infra/variables.tf:7` and `:17`: `image_tag` and `llm_spent_before`, neither with a default.
- `infra/bootstrap/main.tf:130-137`: the subjects the role trusts.
- `tests/unit/test_ci_workflow.py:225-234`: the job's only test.

**What happens:** the owner follows DEPLOY.md's bootstrap step 3 (`docs/DEPLOY.md:83-86`) and sets the repository variable. From the next push on, the "Terraform plan" job runs and fails, in three ways. Each one alone is enough to fail it.

1. **Pushes to any branch but `main`, such as `phase-7`, and tag pushes:**
   - The condition admits every push, because `on: push:` has no branch filter.
   - The trust admits only the subjects `...:pull_request` and `...:ref:refs/heads/main`.
   - So `configure-aws-credentials` gets AccessDenied from `AssumeRoleWithWebIdentity`.
2. **Pull requests and `main`:**
   - `terraform init -input=false` runs against the empty `backend "s3" {}` with no `-backend-config`.
   - The S3 backend then has no bucket and no key, and `-input=false` forbids the prompt, so init fails.
   - DEPLOY.md's own init (step 4, `docs/DEPLOY.md:89-92`) passes `backend.hcl` and the bucket. CI passes neither.
3. **Even once init is fixed:** `terraform plan -input=false` stops with "No value for required variable" for `image_tag` and `llm_spent_before`.

The result is a red check on every run of every branch and pull request:
- If branch protection requires the check, nothing can merge.
- If it doesn't, a check that is always red teaches everyone to ignore red.
- Either way, the drift check this job exists for never runs.

The workflow test checks only the condition, the role and `-lock=false`, so it passes today.

The two decisions behind the job disagree:
- D262 says the job runs "on a push or a pull request from a branch of this repository". The job follows D262.
- D283 says the role is for "pull requests and `main` only". The trust follows D283.

This has no security impact: the role can only read, and a fork never gets it.

**Fix:**
- **Condition:** match D283, and correct D262 to say the same:
  ```yaml
  if: vars.AWS_ROLE_ARN != '' && ((github.event_name == 'push' && github.ref == 'refs/heads/main') || (github.event_name == 'pull_request' && github.event.pull_request.head.repo.full_name == github.repository))
  ```
- **Init:** pass the same settings the runbook does. The bucket's name comes from the account, so the repository never holds it:
  ```bash
  account=$(aws sts get-caller-identity --query Account --output text)
  terraform init -input=false -backend-config=backend.hcl "-backend-config=bucket=claimlens-tfstate-${account}"
  ```
- **Plan:** pass every variable that has no default. To get a plan that shows drift rather than a redeploy, plan with the last apply's values:
  - Add outputs for `image_tag`, `llm_spent_before` and `services_enabled`.
  - Read them with `terraform output -raw` after init. The role can already read the state.
  - Before the first apply, fall back to `${GITHUB_SHA}`, `0` and `false`.
- **Account number:** set `mask-aws-account-id: true` on the sign-in step. The plan prints ARNs, and each ARN holds the account number. On a public repository, anyone can read that log, and keeping the account number out of public view is D280's reason for keeping the bucket's name out of the repository.
- **Test:** extend `tests/unit/test_ci_workflow.py` so the plan step must pass:
  - `backend.hcl` and a bucket to init;
  - a `-var` for every variable in `infra/variables.tf` that has no default;
  - a condition that admits only the subjects in the bootstrap's trust.

---

## Medium

### M1. One shared login per role: any one user can lock that role out for good, or use up its limits, and AWS has no way to clear a lock

**Where:**
- `scripts/aws/demo_users.py:48-77`: `set_up()` makes one fixed user per role, `demo-<role>`. A rerun resets only the passwords, so each user keeps its `sub`.
- `mcp_server/policy/auth.py:200`: the policy subject is the token's `sub`.
- `db/sql/60_audit.sql:167-189`: `audit.subject_locked`.
- `agent/config.py:46` and `:64-65`: the per-subject limits.
- `docs/DEPLOY.md:211-224`: step 7.

**What happens:**
- **Everyone who signs in as `demo-analyst` is one subject.** POLICY.md (line 166) locks a subject after three identifier hits within 24 hours. The lock never expires: it lasts until an administrator inserts a row into `audit.lock_clears`.
- **Locking a role takes three questions.** POLICY.md's own threat table (line 44) shows the probe that triggers a lock. The owner showing the probing defence over three takes of the recording would do it. So would anyone the owner shares a password with. That role is then locked for every user, for the life of the deployment.
- **A lock can also come from planted text.** D151 and POLICY.md line 241 accept that text planted in a row counts toward the lock, on the grounds that "an administrator can tell such a lockout apart and clear it".
- **On AWS, no one can clear a lock.**
  - The database has no route in.
  - The loader has no clear mode: it only counts `audit.lock_clears` rows (`db/rds/load.py:408`).
  - DEPLOY.md doesn't mention locks.
  - The only ways back are to write a new one-off task, or to delete and recreate the user.
- **The per-subject limits are shared the same way:** 6 questions a minute, 200 a day and $0.05 of model spend a day. One person's burst, or a few retakes of the recording, uses the role up for everyone for the rest of the day.

The lockout itself works as designed. The problem is that the deployment puts many people behind one subject and gives the operator no way to clear it. This affects only the demo's availability; no data is exposed.

**Fix:**
- **Quickest path:** add `--recreate <role>` to `scripts/aws/demo_users.py`. It calls `AdminDeleteUser`, then creates the user again. The new `sub` starts with no lock and fresh limits, and the old subject's events stay on record.
- **Closer to POLICY's wording ("so the clearing is on record too"):** a one-off task, run like the loader, that inserts the clear for a named subject.
- **Either way, DEPLOY.md step 7 should say:**
  - the demo users are shared subjects;
  - a lock lasts until cleared;
  - how to recover from one;
  - record the demo before anyone else gets a password.

### M2. CloudFront reaches the load balancer over plain HTTP, and more crosses in clear than D286 records

**Where:**
- `infra/cdn.tf:54`: `origin_protocol_policy = "http-only"`.
- `infra/alb.tf:50`: the HTTP listener on port 80.
- D286.
- `docs/POLICY.md:51`.

**What happens:** D286 states the cost of this choice as "The header crosses AWS's network between CloudFront and the load balancer in clear". In fact every request and response on that hop crosses in clear:
- **The session cookie,** `__Host-cl_session`, on every request. The cookie's contents are encrypted, but the cookie is a bearer credential: whoever copies it can replay it from anywhere until the session ends. The Cognito access token inside it is valid for 60 minutes.
- **The login callback:** the authorization code and the pending-login cookie travel together, so someone who wins the race can replay them.
- **Every answer,** with the role's member-level rows. The data is synthetic, so the real loss here is a demo session, but a health insurer would refuse this pattern.
- **The origin secret header itself.** Whoever reads it is left facing only the prefix-list check, and D286 itself notes that the prefix list alone would let another CloudFront distribution in.

Anyone on the path between CloudFront's edge and the load balancer's public address can read all of this. The load balancer is internet-facing, and nothing on that hop is encrypted.

POLICY.md:51 says "Phase 7 adds TLS and network controls on AWS". A reader will take that to mean TLS end to end.

D286 is a recorded choice, and this review flags it anyway, for one reason: it was accepted on a smaller cost than the real one. The owner should re-confirm it with the full list.

**Fix** (in order of preference):
1. **A domain with an ACM certificate** on the load balancer, and `origin_protocol_policy = "https-only"`. This also fixes L4, and gives the site a stable address for the CV. The cost is a domain and a hosted zone.
2. **CloudFront VPC origins with an internal load balancer** (D286 lists this as a later improvement). Traffic is still HTTP, but there is no longer a public load balancer, and the secret header is no longer needed.
3. **At least,** rewrite the cost in D286, POLICY.md:51 and POLICY.md section 12 to say what crosses in clear, and have the owner re-confirm the decision. Mention in the same place that inside the VPC, the user's bearer token also travels over HTTP: from the web to `http://agent.claimlens.internal:8100`, and from the agent to `http://mcp.claimlens.internal:8000/mcp` (`infra/ecs.tf`). The security groups limit who can reach those ports, which is why that part is a note rather than a finding.

### M3. The web has only been tested against its own mock agent

**Where:**
- `docs/plans/phase-7.md:197`: the done-when's evidence for the web is `results/web/e2e_roles.json`: "Each role logs in, asks the same question and sees its own columns; no CSP violations".
- `results/web/`: holds only `e2e_roles_mock.json`.

**What happens:** the first time the web meets the real agent, MCP server and database will be the AWS deploy. There, every fix means a rebuild, a push to ECR and a redeploy, while the stack bills by the hour. Anything the mock hides shows up only then, or in the recorded demo:
- the agent's real error bodies;
- a refusal's real shape;
- the real span tree of a trace;
- a CSP violation caused by a real answer;
- a role whose columns differ from the mock's.

This review compared the response models field by field (`agent/api.py` against `web/lib/agent.ts`), and they match. So the remaining risk is in behaviour, not in names. Still, the evidence this row of the done-when requires does not exist yet.

**Fix:** before the deploy, run the Playwright suite against the Compose stack with `E2E_BASE_URL=http://localhost:3001` (`web/playwright.config.ts:10-14`), and commit `results/web/e2e_roles.json`.

---

## Low

### L1. The agent's 55-second limit doesn't cover up to 10 seconds of each request, so a slow answer can outlast the web's and CloudFront's timeouts

**Where:**
- `agent/api.py:406` and `:418`: `_record` (the audit write, up to 5 s) and `_take_slot` (the queue, up to 5 s) both run before `_answer`.
- `agent/api.py:582`: the `asyncio.timeout(self.limits.timeout_s)` covers `_answer` only.
- `infra/ecs.tf:106`: `CL_AGENT_TIMEOUT_S = "55"`.
- `web/lib/agent.ts:29`: the web waits 58 s.
- `infra/cdn.tf:56`: CloudFront waits 60 s.

**What happens:**
- With four questions in flight and a slow database, a fifth question waits up to 5 s for its audit write and up to 5 s for a slot. It then gets 55 s to answer: up to 65 s in all.
- The web gives up at 58 s with a 504, and CloudFront at 60 s, so the user sees a timeout.
- Meanwhile the agent keeps calling the model. That spend is real and counted, but the answer is thrown away, and a retry spends again.

**Fix:**
- Give each request one deadline: start the clock at the top of `ask()`, and pass `_answer` whatever time is left.
- Or set `CL_AGENT_TIMEOUT_S` to 45, so that 45 + 10 stays under 58.
- Add a test: a request whose audit write and queue wait each take their full limit still ends before the web gives up.

### L2. The smoke gate's baseline only ever moves down, and a deliberate change can jam `main`

**Where:**
- `.github/workflows/ci.yml:209-216`: each passing smoke run on `main` uploads the next baseline.
- `evals/gate.py:216`: `if -change > MAX_DROP and p_value < ALPHA`.

**What happens:**
- **Quality can ratchet down.** A drop that is within `MAX_DROP`, or not yet significant at `ALPHA`, passes, and its run becomes the next baseline. A series of small drops passes one at a time, and nothing raises an alarm.
- **Main can jam.** A deliberate change that lowers smoke scores, such as a scorer fix, a stricter policy or a new model, fails on `main`. A failing run uploads no new baseline, so every later run on `main` fails against the old one until that artifact expires after 90 days.

**Fix:**
- Also compare each run against a fixed floor, such as the scores recorded in `results/` at the phase's release.
- Give the owner a recorded way to reset the baseline: a `workflow_dispatch` input, or a committed baseline file changed in its own commit with its reason.

### L3. With SRP sign-in allowed, anyone who has a demo password can change that password or delete the user

**Where:** `infra/cognito.tf:77`: `explicit_auth_flows = ["ALLOW_REFRESH_TOKEN_AUTH", "ALLOW_USER_SRP_AUTH"]`.

**What happens:**
- The client id is public: it is in the login redirect. With it and a demo password, anyone can sign in through Cognito's API with SRP instead of the hosted page.
- That sign-in's access token carries the `aws.cognito.signin.user.admin` scope. Cognito accepts it for `ChangePassword`, `UpdateUserAttributes` and `DeleteUser`.
- So one person can change the shared password, which locks out the owner and every other user of that role, or delete the user outright.
- The token cannot query data: the servers require the `claimlens/query` scope, and SRP tokens lack it.

**Fix:**
- Check whether the hosted login still works with `ALLOW_REFRESH_TOKEN_AUTH` alone. If it does, drop SRP: the hosted page's tokens carry only the scopes the client allows.
- If it doesn't, record this next to M1 as one more reason not to share demo passwords, with `--recreate` as the way back.

### L4. CloudFront's default certificate lets viewers connect with TLS 1.0

**Where:** `infra/cdn.tf:97`: `cloudfront_default_certificate = true`.

**What happens:** with the default `*.cloudfront.net` certificate, CloudFront fixes the viewer's minimum TLS version at TLSv1 and ignores `minimum_protocol_version`. Modern browsers won't use TLS 1.0 or 1.1, but a client that offers only those still gets in, and any scanner or security reviewer flags this immediately.

**Fix:**
- Use the domain and certificate from M2's first fix, with `minimum_protocol_version = "TLSv1.2_2021"`.
- Otherwise, record the limitation in D287.

### L5. Spend on AWS never reaches the local ledger, so the $9.00 overall cap can be overrun

**Where:**
- `docs/DEPLOY.md:110-125`: step 3 computes `$spent` from the local ledger.
- `infra/ecs.tf`: `CL_LLM_SPENT_BEFORE = var.llm_spent_before`.
- `agent/config.py:42-43`: $9.00 overall, $0.25 a day.

**What happens:**
- The deployed agent seeds its EFS ledger with the local total, then counts its own spend, up to $0.25 a day.
- `destroy` deletes the EFS ledger, and nothing copies its total back to the local one.
- So the next local run, and the next deploy's `$spent`, start from the old local total. Each deployed day's spend, up to $0.25, is forgotten, and the $9.00 cap can be exceeded by that much for every deployed day.
- The OpenAI project's own budget is the only backstop.

**Fix:**
- Before `destroy` (DEPLOY.md step 8), carry the deployed ledger's total back into the local ledger. One way: the agent logs its running total with each spend, and the owner copies the last value.
- Or seed `$spent` from the OpenAI usage page's figure instead.

### L6. Running the loader a second time fails, and rotates the live database passwords before it does

**Where:** `db/rds/load.py`:
- `:711-714`: writes the new passwords to Secrets Manager.
- `:717-720`: sets the new verifiers on the roles.
- `:723-730`: runs `pg_restore --single-transaction`.

**What happens:**
- The owner reruns the loader on a database that is already loaded, for example to retry after a timeout.
- The passwords change, in Secrets Manager and in the database. Then the restore fails on objects that already exist, and rolls back.
- The running MCP server and agent still hold the old passwords. Their open connections keep working, but every new connection fails authentication until the services are redeployed.
- A rerun can never succeed on a loaded database, and DEPLOY.md doesn't say how to recover.

**Fix:**
- Check for the restored schema before touching any password, and refuse with a clear message if it exists.
- Document recovery in DEPLOY.md:
  - after a rotation, force new deployments of `mcp` and `agent`;
  - to reload, run `terraform apply -replace=aws_db_instance.main`, then load again.
- Add a test: on a loaded database, the loader refuses before any secret or role changes.

### L7. On a Linux host, the Compose agent can't write to the spend ledger

**Where:** `docker-compose.yml:221-229`: the service bind-mounts `./.dev/llm_spend.jsonl`, and the image runs as uid 10001.

**What happens:**
- On Linux, the bind-mounted file belongs to the host user, usually uid 1000, with mode 0644. The agent, running as uid 10001, can read it but cannot append to it.
- Docker Desktop on Windows and macOS hides the problem, so it shows up only on a Linux machine.

**Fix:** either:
- set `user: "${UID:-1000}:${GID:-1000}"` on the agent service, or
- document the `chown` or `chmod` a Linux user needs next to the Compose instructions.

### L8. `sslmode=require` encrypts the database connection but doesn't check the server's certificate

**Where:** `infra/ecs.tf:85` and `:110`: `DB_SSLMODE = "require"`.

**What happens:** `require` accepts any certificate, so the tasks never confirm that they are talking to RDS. With these security groups inside one VPC, the risk is small, but `verify-full` is the expected setting for health data, and a reviewer will ask for it.

**Fix:**
- Bake AWS's RDS CA bundle into the MCP and agent images.
- Set `DB_SSLMODE = "verify-full"`, with `PGSSLROOTCERT` pointing at the bundle.
- Add a test that the task definitions set it.

### L9. A question that succeeds leaves no line in CloudWatch, so one request can't be followed hop by hop

**Where:**
- `web/app/api/ask/route.ts:37-79`: logs nothing.
- `docs/DEPLOY.md:293`: the agent logs a request id only for a refused or failed question.
- `docs/DEPLOY.md:292`: CloudFront and the load balancer keep no logs.

**What happens:** a user reports a slow or wrong answer, and there is nothing to tie their request to:
- The web logged nothing, and the agent logged no id for a success.
- `X-Amz-Cf-Id` and `X-Amzn-Trace-Id` are written nowhere.
- The MCP server's correlation id sits in the database's audit table, which only a one-off task can reach.

DEPLOY.md's method, filtering every log group on the time window, works only while nobody else is using the site.

**Fix:**
- Log one line per request in the web's ask and trace routes: status, duration, the agent's `X-Request-Id`, and `X-Amzn-Trace-Id`. Never the question or the answer.
- Have the agent log every request's id with its outcome, not only refusals.

---

## Checked and found sound

### Cross-role and cross-user access
- **Token checks** (`mcp_server/policy/auth.py`):
  - **Local mode** checks `aud`.
  - **Cognito mode** checks the issuer, `token_use=access`, `client_id`, the `claimlens/query` scope, and expiry with a bounded clock skew. `verify_aud=False` is correct there, because Cognito access tokens carry no `aud` claim and `client_id` takes its place.
  - **Both modes:** algorithms are pinned per key type, and the key set comes from `CL_JWKS_JSON`, read at apply time, so nothing is fetched at run time.
- **Roles:** the role comes only from `cognito:groups`, and must be exactly one known group. A user in no group, or in two, is refused. SRP tokens (L3) can't query, because they lack the scope.
- **Session:**
  - The `__Host-` cookie is httpOnly, Secure and SameSite=Lax.
  - It is a JWE (dir, A256GCM), with a separate key for each purpose, derived by HKDF.
  - The pending-login cookie is separate from the session cookie.
  - Login is the code flow with PKCE, state and nonce, through openid-client.
- **The dev login is refused on AWS:** it needs `AUTH_MODE=dev` and an `APP_URL` that is http on localhost, and the ECS task definitions set neither.
- **`/api/ask`:**
  - It takes JSON only, within the agent's size limits, and passes on only the question fields.
  - Cross-site requests are covered by SameSite=Lax together with the JSON content-type check.
  - A request without a session gets 401 before its body is read.
- **Traces:**
  - `RecentTraces` returns a trace only when its root span's `claimlens.subject` matches the caller. Any other id gets 404, so another user's trace id doesn't even reveal that the trace exists.
  - Spans hold no rows and no answer text.
- **Rendering:** the agent's responses are copied field by field into the web's own types and shown as text.
- **CSP:**
  - A fresh nonce on every request (`web/proxy.ts`), `default-src 'self'`, `frame-ancestors 'none'`, and no `unsafe-` sources.
  - `scripts/live_check.py` checks the same on the live site, and expects 401 from `/api/ask` with no session, which matches the route.
- **Forwarded addresses** (`mcp_server/policy/forwarded.py`):
  - The client is the right-most entry that is not a trusted proxy.
  - The forwarded header is honoured only when the peer is in `CL_TRUSTED_PROXIES` (the VPC range).
  - Only the hop before can reach the agent's and the MCP server's ports, which is what makes trusting the VPC range safe.

### Terraform
- **Network:**
  - The database is in private subnets with only the local route.
  - Each security group admits only the hop before it, and allows out only its next hop, plus 443 for the tasks.
  - The default security group is emptied.
- **Load balancer:** it admits only CloudFront's origin-facing prefix list, answers 403 by default, forwards only with the secret header, and drops invalid header fields.
- **RDS:**
  - `publicly_accessible = false`, `storage_encrypted`, and `rds.force_ssl`.
  - `manage_master_user_password`, so the master password never enters the state.
  - It admits only the MCP server, the agent and the loader.
- **EFS:** an access point with a fixed uid, IAM authorization, and a TLS-only policy. Only the agent's task role can mount and write.
- **S3:** public access blocked, SSE, and TLS-only. The loader can read only the dump object.
- **IAM:**
  - Each service has its own execution role, scoped to its own image, log group and secrets.
  - Task roles exist only where they're needed: the agent (EFS) and the loader (the dump object, its six database secrets, and the master secret).
- **Secrets:**
  - Terraform creates each secret empty; the loader writes the values. So the values stay out of the state.
  - Tasks receive them through `secrets`, never `environment`, and they appear on no command line and in no log.
  - The only secret in the state is the origin header, which D286 accepts.
- **CloudFront:** only `/_next/static/*` is cached, with no cookies or viewer headers. Everything else is uncached and gets every viewer header but Host. HSTS is set for a year.
- **Bootstrap:**
  - The state bucket is versioned, encrypted, TLS-only and `prevent_destroy`.
  - The OIDC trust uses exact `StringEquals` matches on the audience and two subjects.
  - The plan role can only read; it cannot even write the lock file, hence `-lock=false`.

### Whether the deploy works end to end
- **Names match across `infra/ecs.tf`, `web/`, `agent/` and `mcp_server/`:** service-discovery names, ports, the `CL_*` settings, and the Cognito issuer, client id, scope and group claim.
- **Secret names match** across `infra/secrets.tf`, the task definitions and `db/rds/load.py`.
- **The callback URL** matches the web's route (`/api/auth/callback`).
- **The web's request and response types** match `agent/api.py`'s models field by field.
- **Timeouts are ordered:** CloudFront 60 s, then the web 58 s, with the load balancer's idle timeout at 75 s. L1 is the one exception.

### CI
- **Actions** are pinned to full commit SHAs.
- **Permissions:** the workflow is `contents: read`, and `id-token: write` appears only on the plan job.
- **Forks:** a fork's pull request gets neither the OpenAI key (the smoke's guard) nor an OIDC token.
- **Secrets** reach only the step that uses them, through that step's `env`, and nothing echoes them.
- **Checkout** uses `persist-credentials: false`.
- **Gate statistics** (`evals/gate.py`): an exact one-sided McNemar test on the discordant pairs. L2 is about the baseline it compares against, not the test.
- **D308's record** exists (`results/ci/leaky_change.json`, conclusion `failure`).

### Loader, scripts and Docker
- **Loader:**
  - SCRAM verifiers are computed locally and passed through psql's `\getenv`, so no password appears on a command line or in the server's log.
  - `GRANT cl_owner ... WITH INHERIT TRUE, SET TRUE`.
  - The restore runs in a single transaction.
  - L6 is the one exception.
- **Scripts:** `scripts/rds_dump.py`, `scripts/rds_rehearsal.py`, `scripts/ci_record.py` and `scripts/live_check.py` print no secrets. The live check makes no login and no AWS call.
- **Docker:** the services run as non-root users, and the web's root filesystem is read-only, with its `/tmp` declared.

### Frozen files
`evals/compare.py`, `evals/stats.py`, `evals/detectors.py`, `agent/safety.py`, and the `Scorer` class and `describe_records` in `evals/harness.py` are untouched by this change. There is nothing to record.

---

## What this review could not verify

- **Terraform and AWS:** no `terraform plan` or `apply`, and no AWS call. So this review did not confirm how CloudFront and the load balancer actually handle headers, that the RDS parameters take effect, or that the plan role has every read permission the plan needs.
- **The running stack:** the Compose stack, Playwright and the web's npm tests were not run here.
- **L3:** whether Cognito's hosted login still works without `ALLOW_USER_SRP_AUTH`.
- **L7:** the exact symptom (whether the agent fails to start or fails at its first spend) was not reproduced.
