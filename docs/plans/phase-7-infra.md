# Phase 7: Terraform, the deploy scripts and the runbook

The Terraform part of docs/plans/phase-7.md (section 4 and "The contract"), built in its own worktree. Its decisions follow, numbered I1 onwards; the main session folds them into docs/DECISIONS.md (D224 onwards).

**What it adds:**

- `infra/bootstrap/`: the state bucket, GitHub's OIDC provider and CI's read-only plan role, applied once and kept.
- `infra/`: the stack, in the files the plan's table names, plus `main.tf`, `variables.tf`, `outputs.tf` and `backend.hcl`.
- `scripts/aws/`: four scripts the owner runs (images, secrets, the dump and the loader, the demo users).
- `docs/DEPLOY.md`: the runbook and the explanations SPEC asks for.
- **Tests, first:** `tests/unit/test_infra.py` reads the HCL; `tests/unit/test_aws_scripts.py` fakes every command the scripts run. Records: `results/tdd/infra-*` and `results/tdd/aws-scripts-*`.

**Not run here:** Terraform is not installed in this worktree, and no AWS call was made. The HCL is checked by parsing (python-hcl2) and by the tests. The provider attributes in doubt were checked against the AWS provider's and AWS's own documentation (I22). `terraform fmt` and `validate` run first in CI, and `plan` when the owner applies.

## Decisions

Each decision below is also in [docs/DECISIONS.md](../DECISIONS.md), numbered D280 to D303 (I1 to I24).

### I1. The state lives in S3 with S3's own lock file, and the bucket's name stays out of the repository
- **Choice:** a versioned, encrypted, private S3 bucket, reachable over TLS only, named `claimlens-tfstate-<account>`. It is locked with `use_lockfile` (Terraform 1.10 or later). `infra/backend.hcl` holds the key, region and lock settings; the bucket is passed at `terraform init`.
- **Alternatives:** a DynamoDB lock table; HCP Terraform; committing the bucket's name.
- **Why:** S3's lock file needs no second resource, and Terraform 1.11 deprecated the DynamoDB lock. HCP Terraform would be another account to hold. The bucket's name holds the account's number, which this public repository has no need to show.

### I2. The bootstrap keeps its own state on the owner's machine
- **Choice:** `infra/bootstrap/` has a local state (gitignored), applied once and kept; destroy refuses the state bucket (`prevent_destroy`).
- **Alternatives:** moving the bootstrap's state into the bucket it creates.
- **Why:** it is applied once, holds no secret, and outlives every deploy. Moving it would add a second init and nothing a demo needs. The runbook tells the owner to keep a copy.

### I3. CI's role can only read, its own state lock included
- **Choice:** the plan role reads the state object, the stack's buckets' settings, its roles, its secrets' metadata, its repositories and the rest of the stack's configuration. It cannot write anything, the lock file included, so CI plans with `-lock=false`. Wildcards appear only where every matching action reads configuration (`ec2:Describe*` and the like); S3, Secrets Manager, Cognito, logs and ECR are listed action by action.
- **Alternatives:** letting CI write the lock file; AWS's `ReadOnlyAccess`; AWS's `ViewOnlyAccess`.
- **Why:** a plan never writes the state, and a CI role that could write the lock could also hold it. `ReadOnlyAccess` reads data, such as every object, log and user; `ViewOnlyAccess` misses reads that Terraform's refresh needs. The cost: a permission the plan turns out to need fails the plan with AccessDenied, and the fix is a line in the bootstrap.

### I4. Only this repository's pull requests and `main` can assume CI's role
- **Choice:** the trust requires the audience `sts.amazonaws.com` and a subject exactly `repo:rydnj/claimlens:pull_request` or `repo:rydnj/claimlens:ref:refs/heads/main` (`StringEquals`). The OIDC provider pins no thumbprint.
- **Alternatives:** `StringLike` with `repo:rydnj/claimlens:*`; a GitHub environment; a pinned thumbprint.
- **Why:** the plan asks for pull requests and `main` only; a wildcard would admit every branch and tag. An environment changes the token's subject, so the plan job must not use one. AWS checks GitHub's certificate against its own trusted authorities, so a pinned thumbprint adds nothing and goes stale.

### I5. Tasks in public subnets, the database in private ones with no route out, and no NAT gateway
- **Choice:** two zones. Public subnets hold the load balancer and the tasks, each with a public address; the private subnets hold only the database, and their route table has only the VPC's local route. An S3 gateway endpoint serves the public route table, and the VPC's default security group is emptied.
- **Alternatives:** private task subnets behind a NAT gateway; interface endpoints for ECR, Secrets Manager and CloudWatch Logs; IPv6 with an egress-only gateway.
- **Why:** SPEC chooses public subnets behind tight groups, as a NAT gateway bills by the hour even when idle. Interface endpoints also bill hourly, per zone and per service. The tasks reach AWS's APIs and OpenAI on 443 only, and nothing reaches them but the hop before. The zone `use1-az3` is left out, as it lacks capacity for some instance types.

### I6. One security group per hop, each rule its own resource, and egress limited
- **Choice:** groups for the load balancer, web, agent, MCP server, loader, database and EFS. Each admits only the hop before it and leaves only for its next hop, plus 443 for the tasks. Rules are `aws_vpc_security_group_ingress_rule` and `..._egress_rule` resources, never inline.
- **Alternatives:** inline rules; AWS's default allow-all egress.
- **Why:** the plan's one-hop design. Separate rules can be read, changed and tested one at a time, and a group cannot mix inline and separate rules safely. Limited egress means a compromised task cannot reach the database, or anything but its next hop, unless its group allows it.

### I7. The load balancer admits CloudFront only, and forwards only with CloudFront's secret header
- **Choice:** an HTTP listener on 80 whose default answer is 403. One rule forwards to the web when `X-Origin-Verify` matches a random value: 64 lower-case letters and digits, made by `random_password`. The group admits CloudFront's origin-facing prefix list only. Invalid header fields are dropped.
- **Alternatives:** HTTPS on the load balancer; AWS WAF; CloudFront VPC origins with an internal load balancer.
- **Why:**
  - HTTPS on the load balancer needs a certificate for a domain, and the owner chose no domain.
  - CloudFront serves every customer from the same addresses, so the prefix list alone would let another distribution in; the header closes that.
  - The rule reads `*` and `?` as wildcards and compares without regard to case, hence lower-case letters and digits.
  - WAF bills monthly. VPC origins would remove the public load balancer altogether, a change of the approved design rather than of its code, so it is left as a later improvement.
  - The header crosses AWS's network between CloudFront and the load balancer in clear: the accepted cost of no domain.

### I8. CloudFront: the default certificate, caching for the static files only, every viewer header but Host, and HSTS
- **Choice:**
  - CloudFront's default certificate, and viewers on HTTP redirected to HTTPS.
  - By default, the managed `CachingDisabled` cache policy and the managed `AllViewerExceptHostHeader` origin request policy.
  - For `/_next/static/*` alone, the managed `CachingOptimized` cache policy, GET and HEAD only, compressed, with no origin request policy.
  - HSTS for a year on both, through a response headers policy, without `includeSubDomains` or `preload`.
  - A 60 s origin read timeout. The load balancer's idle timeout is 75 s; the agent's own limit (`CL_AGENT_TIMEOUT_S`) is 55 s, and the web waits 58 s for the agent.
- **Alternatives:** a custom origin request policy; no caching at all; caching more paths; leaving HSTS to the web app.
- **Why:**
  - A custom policy cannot both drop Host and add a CloudFront header: `allExcept` takes no CloudFront headers. The managed policy adds `CloudFront-Viewer-Address` and CloudFront's other location and device headers, which the web ignores.
  - Next.js names each file under `/_next/static/` by its content, so a file there is the same for every viewer, and the web's notes allow caching it. With no origin request policy, the origin gets only the cache key (the path and the accepted encoding) and never a viewer's cookie, so nothing per user can be cached there. Every other answer is per user, so nothing else is cached.
  - The `cloudfront.net` domain is not ours to preload, and HSTS set at the edge covers every answer, errors included.
  - 60 s is CloudFront's longest wait without a quota increase. The agent gives up first and the web's call to it next, so a slow question ends with the agent's own answer rather than a 504, and the load balancer outwaits all three.

### I9. RDS: the smallest instance, PostgreSQL 17, its own password, and nothing left after destroy
- **Choice:**
  - db.t4g.micro, PostgreSQL 17 (RDS picks the minor version and upgrades it), 20 GiB of encrypted gp3, in the private subnets, not public.
  - `manage_master_user_password`: RDS keeps the master password in its own secret.
  - A parameter group with `rds.force_ssl = 1`, `temp_file_limit = 1048576` (1 GB in kB) and `log_min_duration_statement` from a variable (off by default).
  - The `postgresql` log exported to a group Terraform makes.
  - No backups, no final snapshot, no deletion protection.
- **Alternatives:** Aurora Serverless v2; db.t4g.small; keeping backups.
- **Why:**
  - SPEC asks for the smallest instance. db.t4g.small stays the owner's call if heavy queries hit the 10 s limit (plan, section 11).
  - The local build sets `temp_file_limit` per user role (`db/sql/50_roles_grants.sql`), but only a superuser may, and RDS makes no one superuser. In the parameter group it holds for every session.
  - The exported log, and statement logging switched on for a while, are how a request is followed into the database (docs/DEPLOY.md).
  - A demo stack keeps no data worth backing up, and SPEC asks for a destroy that leaves no snapshots behind.

### I10. Each service has its own execution role, and only the agent and the loader have a task role
- **Choice:**
  - One execution role per service. Each may pull only its own image, write only its own log group, and read only its own secrets; the loader's reads none.
  - Task roles for two tasks only. The agent's mounts and writes its EFS ledger through the access point. The loader's reads the dump object, reads and writes the six `claimlens/db/*` secrets, and reads RDS's master secret.
  - The web and the MCP server have no task role.
- **Alternatives:** AWS's `AmazonECSTaskExecutionRolePolicy`, one execution role for all, or a task role for every service.
- **Why:** AWS's managed policy pulls from every repository and writes to every log group. With one execution role, each task could read every secret. The web's and the MCP server's code calls no AWS API, so they get no credentials to lose.

### I11. The execution roles' trust has no conditions; the task roles' trust has AWS's confused-deputy conditions
- **Choice:** the task roles trust `ecs-tasks.amazonaws.com` only for this account's tasks (`aws:SourceAccount`, and `aws:SourceArn` like `arn:aws:ecs:us-east-1:<account>:*`). The execution roles trust the service with no condition.
- **Alternatives:** the conditions on both; on neither.
- **Why:** AWS documents the conditions for task roles. It shows the execution role's trust without them, and nothing in AWS's documentation says ECS supplies those keys when it starts a task with an execution role; a condition on a missing key would stop every task from starting. What an execution role may do is still limited to its own service (I10).

### I12. The services start at zero, and the agent and MCP server never run two at once
- **Choice:** `services_enabled` (default false) sets each service's count to 0 or 1. The agent and the MCP server deploy at 0 % minimum and 100 % maximum. Each service has a deployment circuit breaker, without rollback. Container Insights and ECS Exec are off.
- **Alternatives:** starting the services in the first apply; rolling deployments for all.
- **Why:**
  - A task cannot start until its secrets hold values and the database is loaded (plan, "Two applies").
  - Quotas, the per-subject gate and the recent traces live in one process (POLICY.md section 12), so two agents at once would split them.
  - The circuit breaker ends a deploy that keeps failing, rather than retrying it forever.
  - Container Insights bills per metric, and ECS Exec would open a shell into a task.

### I13. Fargate sizes, on x86_64
- **Choice:** web 0.25 vCPU and 512 MiB; agent and MCP server 0.5 vCPU and 1 GiB each; the loader 1 vCPU and 2 GiB. Every image is linux/amd64.
- **Alternatives:** arm64 (Graviton); larger tasks.
- **Why:** the owner's machine builds amd64 natively, and an arm64 build there would run under emulation. The sizes are a starting point for one user at a time. A task that runs short of memory stops with `OutOfMemory` in its stopped reason, and a size is one line in `ecs.tf`.

### I14. The settings follow the contract, with the agent's time limit added
- **Choice:** each service's settings are a map in `ecs.tf`, exactly as the contract names them, and the tests check them. The agent also gets `CL_AGENT_TIMEOUT_S = 55`, which the main session's backend adds with a 120 s default. The web also gets Next.js's own `HOSTNAME = 0.0.0.0` and `PORT = 3000`.
- **Alternatives:** leaving the agent's limit to its default; relying on the web image to bind to every interface.
- **Why:** the plan's architecture sets the deployed agent's limit below the web's 58 s wait for it and CloudFront's 60 s (I8), the order the backend's and the web's notes agree on. Next.js's standalone server binds to `HOSTNAME`, which a container would otherwise set to its own name.

### I15. The JWKS is read at apply, by Terraform
- **Choice:** a `data "http"` read of the pool's `/.well-known/jwks.json`, retried, with a postcondition that it answered 200 with keys. It reaches both services as `CL_JWKS_JSON`.
- **Alternatives:** the services fetch the keys at startup; a script copies them into a secret.
- **Why:** the plan keeps both services from fetching keys at run time. A key set is public, so it may sit in a task definition. Cognito does not rotate a pool's keys, and a new pool means a new apply anyway.

### I16. Cognito: admin-made users, the classic hosted page, a public client and a group per role
- **Choice:**
  - A pool where only an administrator creates users, with no MFA and admin-only recovery.
  - Passwords of 16 or more characters, with a lower-case letter, an upper-case letter and a digit.
  - The classic hosted page (`managed_login_version = 1`) on a prefix domain with a random suffix.
  - The `claimlens` resource server with the `query` scope.
  - A public client: no secret, the code flow, scopes `openid` and `claimlens/query`, callback `<app_url>/api/auth/callback`, sign-out `<app_url>/`, SRP and refresh flows only, tokens valid 60 minutes.
  - Groups `sales`, `supervisor` and `analyst`. No user and no password in Terraform.
- **Alternatives:** managed login (version 2); a confidential client with a secret; MFA; self sign-up.
- **Why:**
  - Managed login needs a branding resource for each client.
  - A client secret would be one more secret in state, and the plan keeps state to CloudFront's header alone. PKCE protects the code instead; Cognito cannot require it, so the web always sends it.
  - The demo logins are shared with whoever tries the site, so MFA would stop them.
  - Prefix domains are global, so a fixed `claimlens` might be taken.

### I17. Secrets: empty in Terraform, filled by a script and by the loader, deleted at once
- **Choice:** Terraform makes the nine secrets under the contract's names, with no value and `recovery_window_in_days = 0`. `scripts/aws/upload_secrets.py` fills the app's three, and the loader fills the six role passwords. The session secret is 32 random bytes in hex, made by the script and kept when it already has a value.
- **Alternatives:** `aws_secretsmanager_secret_version` resources; the default 30-day recovery window; RDS-style managed rotation.
- **Why:** a secret version in Terraform puts its value in state. With a recovery window, the next deploy could not reuse the names for 30 days. Keeping the session secret means rerunning the script logs no one out.

### I18. The ledger is on EFS, behind three locks
- **Choice:** an encrypted file system with mount targets in the public subnets. An access point pins `/ledger` and uid/gid 10001 (0700). The file system's policy admits only the agent's task role, through that access point, and denies any client without TLS. The agent mounts it with IAM authorization and transit encryption, at `/data/ledger`.
- **Alternatives:** the ledger in the database; in S3; on the task's own disk.
- **Why:** a restarted agent must keep counting toward the caps (plan, architecture). A database table would be a backend change, S3 has no appends, and a task's disk dies with it. The private subnets are the database's alone. A file system policy also replaces EFS's default, which lets in any client that can reach a mount target.

### I19. Every log group is Terraform's, kept 7 days
- **Choice:** `/claimlens/web`, `/claimlens/agent`, `/claimlens/mcp`, `/claimlens/loader`, and the database's `/aws/rds/instance/claimlens/postgresql`, which RDS's export would otherwise make itself; each is kept 7 days. No task may create a group.
- **Alternatives:** letting the awslogs driver and RDS make their groups.
- **Why:** a group made outside Terraform survives destroy with no expiry, one of the leftovers SPEC names.

### I20. The repositories come first, by a targeted apply, so the images exist before the full apply
- **Choice:** the runbook's step 3 applies `aws_ecr_repository.this` alone, then pushes the images, so the first full apply (step 4) references images that exist.
- **Alternatives:** the repositories in the bootstrap; pushing after the first full apply.
- **Why:** in the bootstrap, the repositories and their images would outlive every destroy and keep billing for storage. Pushing after the first apply also works, as no task starts with the services off, but the plan's order pushes first.

### I21. The deploy scripts: the standard library only, a yes before any change, and no secret on a command line
- **Choice:**
  - Python's standard library, calling git, terraform, the AWS CLI and docker through `subprocess`, never a shell.
  - Each script prints what it will change and goes ahead only on `y`.
  - A secret reaches the AWS CLI as `--cli-input-json file://...`, in a temporary file only its owner can open (`scripts/private_files.py`), deleted at once; ECR's login token reaches docker on stdin.
  - Names come from Terraform's outputs, and every AWS call names the region.
  - Images are tagged with the full git commit, and the push refuses a tree with uncommitted changes.
  - The demo passwords are printed once, on purpose.
- **Alternatives:** boto3; shell scripts; secrets as arguments (`--secret-string`).
- **Why:** command lines are visible to other processes and land in shell history, and a terminal is often recorded. The standard library needs no new dependency (the plan gives `uv.lock` one writer). The tests fake every command and check both.

### I22. The provider attributes in doubt were checked against the documentation
- **Choice:** with no Terraform here, the attributes that could be wrong were checked against the AWS provider's documentation (6.x) and AWS's own: `managed_login_version`, `force_destroy` on Cloud Map services, an OIDC provider without a thumbprint, the managed CloudFront policies' names and headers, the `http` data source's `retry`, `engine_version = "17"` and the three parameters (all dynamic), the Cognito client's attributes, the ECS service's deployment settings, the listener rule's wildcards and case, and the EFS policy's deny.
- **Alternatives:** installing Terraform in this worktree to run `validate`.
- **Why:** the plan has Terraform installed by the owner and run in CI. `terraform fmt -check` and `validate` there are the real checks; here a script checked the alignment of every `=` against `fmt`'s rule.

### I23. The web runs on a read-only root file system, with a writable /tmp of its own
- **Choice:** the web container has `readonlyRootFilesystem = true`, and a task volume with no source is mounted writable at `/tmp`. The web image declares `VOLUME /tmp` after its last `RUN`, and a test checks both (`results/tdd/web-tmp-volume-red.txt`, `results/tdd/web-tmp-volume-green.txt`).
- **Alternatives:** a writable root, as the other services have; a tmpfs mount, which would take its room from the web's 512 MiB of memory; an extra container that opens the volume's permissions at start.
- **Why:**
  - The web is the service that faces the internet. With a read-only root, a process taken over there cannot change its own code or leave files anywhere but `/tmp`, which goes when the task stops. The web's notes say it runs this way when `/tmp` is writable.
  - AWS documents such a volume as owned by root with mode 0755 by default, and an image's `VOLUME` for the same path as the way to set the owner and mode. The web runs as `node`, so its image declares `VOLUME /tmp`, and the volume takes the image's `/tmp`. AWS's documentation does not say what a volume gets when the image declares nothing, so the image does not rely on it. The live check (docs/DEPLOY.md, step 7) is the proof on Fargate.
  - The agent and the MCP server keep a writable root: no note says they run without one.

### I24. The dev issuer is never deployed
- **Choice:** no repository, image, task or setting in the stack names the dev issuer (`scripts/dev_issuer.py`, the image target `dev-issuer`). `local.services` and `scripts/aws/push_images.py` list the four services only, and each task runs its own service's image. A test checks all of it.
- **Alternatives:** relying on review alone.
- **Why:** the dev issuer signs a token for any role, so in AWS it would let anyone in as anyone. Nothing deployed it when the test was written, so the test's red run is against a deliberate mutation, a dev-issuer image added to `push_images.py` and then removed (`results/tdd/infra-dev-issuer-red.txt`).

## For the main session

Each item says what became of it on `phase-7` (2026-12-05).

- **Web:** `web/Dockerfile` must declare `VOLUME /tmp` in its runtime stage (I23); on `phase-7` it does not yet. Declare it near the end of the stage, after anything that writes to `/tmp`: Docker's legacy builder drops a later build step's changes to a declared volume. Without it, the web may be unable to write `/tmp` on Fargate. CloudFront sends `/_next/static/*` to the web with no cookie, so those files must be served without a session. *Done:* the image declares the volume after its last `RUN`, with a test (I23); the web's proxy skips `/_next/static`, and logins are checked by its pages and routes, so a static file needs no session (checked on the local stack).
- **Backend:** `CL_TRACE_PATH` is the empty string in AWS, and `CL_AGENT_TIMEOUT_S` is `55`. The loader's image builds from `db/rds/Dockerfile` with `db/rds` as its context, and the loader defaults `DB_SSLMODE` to `require`, so its task gets no `DB_SSLMODE` (the main session's note of 2026-12-05). Its role passwords should never reach the PostgreSQL log, which goes to CloudWatch: a statement that fails is logged with its text. *Done:* the loader sends each password as a SCRAM verifier made in the loader, never in plain text (D237).
- **CI:** the plan job assumes `AWS_ROLE_ARN` without a GitHub environment, and initialises with `-backend-config=backend.hcl -backend-config=bucket=claimlens-tfstate-<account>` (the account from `aws sts get-caller-identity`). It plans with `-lock=false -var image_tag=<sha> -var llm_spent_before=0`. The lock files are committed after the owner's first init (docs/DEPLOY.md, step 2). *Open:* the plan job runs once the owner sets `AWS_ROLE_ARN`.
- **Not on this branch:** `scripts/live_check.py`, which the runbook's step 7 names. *Done:* written with its tests (D306).
