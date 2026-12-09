# Deploying ClaimLens to AWS

The runbook for the owner's deploys (SPEC, "Deployment and CI/CD"; docs/plans/phase-7.md, sections 4 and 8). Claude Code wrote the Terraform and the scripts; **the owner runs every `terraform apply` and `destroy`**, and reads each resource before applying it. Every file in `infra/` opens with a comment saying what it makes and why.

```text
Browser --HTTPS--> CloudFront --HTTP + secret header--> load balancer (CloudFront only)
  --> web (Next.js) --> agent API --> MCP server --> RDS PostgreSQL
      ECS Fargate in public subnets; only the web is reachable;      private subnets,
      the agent and MCP server by private DNS                        no route out
```

- **What bills by the hour while it is up:** the load balancer, the RDS instance and its storage, each running Fargate task, each public IPv4 address (one per task and per load balancer zone), and CloudFront, Secrets Manager, EFS and CloudWatch Logs by use. Check the AWS pricing pages, keep the stack up only for the demo, and destroy it right after (step 8).
- **What stays after destroy, on purpose:** the bootstrap (step 2): the state bucket, GitHub's OIDC provider and CI's read-only role.
- **Commands** are PowerShell, run from the repository's root.

## 1. Install the tools and sign in

1. Install the AWS CLI v2 (a version that has `aws login`), Terraform 1.10 or later, Docker Desktop and GitHub's CLI, with winget or from each maker's page:

   ```powershell
   winget install --exact --id Amazon.AWSCLI
   ```

   ```powershell
   winget install --exact --id Hashicorp.Terraform
   ```

   ```powershell
   winget install --exact --id Docker.DockerDesktop
   ```

   ```powershell
   winget install --exact --id GitHub.cli
   ```

2. Know your account. An account made through AWS's sign-up since September 2026 comes as a *project*: one AWS account in an organization AWS sets up, tied to one Region chosen from your contact address (`us-east-2` in the US). You sign in with Google, Apple, GitHub or Amazon, and the console and the CLI act through a role in the project's account. The stack deploys to the project's Region, `us-east-2` (D338).
3. Keep the free plan's credits: check the balance and expiry in AWS Settings or Billing and Cost Management, and do not add a payment method, upgrade the plan or activate advanced features until you mean to. Check that an AWS Budgets alert exists at a limit you chose (SPEC asks for it before anything else).
4. Never create access keys. For an older account without projects, sign in as an IAM administrator user with MFA instead, and never join AWS Organizations: a free plan account that joins is upgraded to the paid plan and can no longer use its credits (AWS Free Tier terms).
5. Sign the CLI in to the project with `aws login` (AWS CLI 2.32.0 or later), into a profile named `claimlens-login`. A browser tab opens for the sign-in:

   ```powershell
   aws configure set region us-east-2 --profile claimlens-login
   ```

   ```powershell
   aws login --profile claimlens-login
   ```

   Its credentials are short-lived and renew themselves for up to 12 hours (AWS SDKs and Tools Reference Guide, "Login with console credentials"). After that, run `aws login --profile claimlens-login` again.
6. Terraform's AWS provider is built on the AWS SDK for Go v2, which that guide lists as not reading these credentials. So a second profile, `claimlens`, hands them over through `credential_process`, and every later command, Terraform's included, uses it:

   ```powershell
   aws configure set region us-east-2 --profile claimlens
   ```

   ```powershell
   aws configure set credential_process "aws configure export-credentials --profile claimlens-login --format process" --profile claimlens
   ```

   ```powershell
   $env:AWS_PROFILE = "claimlens"
   ```

   ```powershell
   aws sts get-caller-identity
   ```

   It shows an assumed role in the project's account. Set `AWS_PROFILE` again in every new shell.

## 2. Apply the bootstrap and initialise the backend

The bootstrap (`infra/bootstrap/`) is applied once and kept. It makes the stack's state bucket (versioned, encrypted, private, locked with S3's own lock file), GitHub's OIDC provider, and the role CI assumes to run `terraform plan`, which only this repository's pull requests and `main` may assume, and which can only read.

1. Plan it, read the plan, then apply that plan:

   ```powershell
   terraform -chdir=infra/bootstrap init
   ```

   ```powershell
   terraform -chdir=infra/bootstrap plan -out bootstrap.tfplan
   ```

   ```powershell
   terraform -chdir=infra/bootstrap apply bootstrap.tfplan
   ```

   If the account already has GitHub's OIDC provider, the apply fails on it: import it, then plan again.

   ```powershell
   terraform -chdir=infra/bootstrap import aws_iam_openid_connect_provider.github "arn:aws:iam::$((aws sts get-caller-identity --query Account --output text)):oidc-provider/token.actions.githubusercontent.com"
   ```

2. Keep `infra/bootstrap/terraform.tfstate`. It is gitignored and holds no secret; copy it somewhere private, as it is the only record of the bootstrap.
3. Give CI its role, as the repository variable `AWS_ROLE_ARN`:

   ```powershell
   gh variable set AWS_ROLE_ARN --body (terraform -chdir=infra/bootstrap output -raw plan_role_arn)
   ```

4. Initialise the stack's backend. `infra/backend.hcl` holds every setting but the bucket, whose name holds the account's number and so stays out of this public repository:

   ```powershell
   terraform -chdir=infra init -backend-config=backend.hcl "-backend-config=bucket=$(terraform -chdir=infra/bootstrap output -raw state_bucket)"
   ```

5. Record the providers' checksums for Windows and for CI's Linux runners, and commit both lock files:

   ```powershell
   terraform -chdir=infra/bootstrap providers lock -platform=windows_amd64 -platform=linux_amd64
   ```

   ```powershell
   terraform -chdir=infra providers lock -platform=windows_amd64 -platform=linux_amd64
   ```

## 3. Push the images

Every apply needs two values. Set them in the shell first:

- `$tag`: the commit the images are built from. Commit everything first: the push refuses a tree with uncommitted changes.
- `$spent`: what was spent before this deployment. That is the local spend ledger's total (before it and through it), plus $0.25 for each UTC day on which an earlier deployment was up. $0.25 is the deployed agent's daily cap (`cl_llm_daily_budget_usd` in `agent/config.py`, which the stack leaves at its default), so it bounds what an earlier deployment's ledger spent; that ledger went with its destroy. The deployed agent's new ledger starts from `$spent`, so the overall spending cap holds across this machine and every deployment.

```powershell
$tag = git rev-parse HEAD
```

Set `$earlierDays` to 0 on the first deploy. After that, count every UTC day on which any earlier deployment was up: one that ran from 22:00 to 02:00 UTC counts two.

```powershell
$earlierDays = 0
```

```powershell
$spend = uv run python -m scripts.llm_spend --json | Out-String | ConvertFrom-Json
$spent = ([decimal]$spend.caps.spent_before_ledger_usd + [decimal]$spend.total.usd + [decimal]'0.25' * $earlierDays).ToString([cultureinfo]::InvariantCulture)
```

The image repositories belong to the stack, so make them alone first. Terraform warns that `-target` is for exceptional cases; this is one, as the full apply comes next:

```powershell
terraform -chdir=infra apply -target=aws_ecr_repository.this -var "image_tag=$tag" -var "llm_spent_before=$spent"
```

Then, with Docker Desktop running, build and push the four images, tagged `$tag`. The script shows what it will push and asks first; an image whose tag is already there is skipped, as tags are immutable:

```powershell
uv run python -m scripts.aws.push_images
```

## 4. Apply with the services off

```powershell
terraform -chdir=infra plan -var "image_tag=$tag" -var "llm_spent_before=$spent" -out stack.tfplan
```

Read the plan before applying it. On a first deploy nothing is destroyed or replaced. Check, among the rest:

- `aws_db_instance.main`: `publicly_accessible = false`, `storage_encrypted = true`, `manage_master_user_password = true`, and no password;
- the security group rules: each admits one group or CloudFront's prefix list, and the only `0.0.0.0/0` rules are outbound on 443;
- the three `aws_ecs_service` resources: `desired_count = 0`.

```powershell
terraform -chdir=infra apply stack.tfplan
```

CloudFront and RDS take the longest. Then delete `stack.tfplan`: a plan file holds CloudFront's secret header in clear.

## 5. Upload the secrets and the dump, and run the loader

1. The app's three secrets: `OPENAI_API_KEY` and `CL_FINGERPRINT_KEY` from `.env`, never printed, and a new random `SESSION_SECRET` (kept if one exists, unless `--rotate-session`):

   ```powershell
   uv run python -m scripts.aws.upload_secrets
   ```

2. The database. Make the dump from the local database (docs/plans/phase-7.md, section 5). It writes `data/rds/claimlens.dump`, without the raw and seed schemas or the local audit log's rows, and records what it holds in `results/deploy/rds_dump.json`:

   ```powershell
   uv run python -m scripts.rds_dump
   ```

   Optionally, rehearse the load first. This restores the dump into a throwaway PostgreSQL 17 on this machine, as a master that is no superuser, and writes `results/deploy/rds_rehearsal.json`:

   ```powershell
   uv run python -m scripts.rds_rehearsal
   ```

   Then upload the dump and run the loader once. The loader generates each login role's password straight into Secrets Manager, restores the dump and sets the roles up. The script waits for it, says where its log is, and keeps the loader's report in `results/deploy/rds_load.json`:

   ```powershell
   uv run python -m scripts.aws.load_database
   ```

   If it fails, read its log:

   ```powershell
   aws logs tail /claimlens/loader --since 1h
   ```

   Run the loader once per database. On a database that is already loaded, it stops before it changes anything, since a second run would rotate the live passwords and then fail its restore. To load again, replace the database first (add `-var services_enabled=true` if the services are on), then run the loader:

   ```powershell
   terraform -chdir=infra apply -replace=aws_db_instance.main -var "image_tag=$tag" -var "llm_spent_before=$spent"
   ```

   If the services were on, start their tasks again so that they read the new passwords:

   ```powershell
   aws ecs update-service --cluster claimlens --service mcp --force-new-deployment
   ```

   ```powershell
   aws ecs update-service --cluster claimlens --service agent --force-new-deployment
   ```

## 6. Apply with the services on

```powershell
terraform -chdir=infra plan -var "image_tag=$tag" -var "llm_spent_before=$spent" -var services_enabled=true -out stack.tfplan
```

```powershell
terraform -chdir=infra apply stack.tfplan
```

Delete `stack.tfplan` again. Each service starts one task. Watch them come up, and follow a service's log:

```powershell
aws ecs describe-services --cluster claimlens --services web agent mcp --query "services[].[serviceName,desiredCount,runningCount]" --output table
```

```powershell
aws logs tail /claimlens/web --follow
```

The site is at `terraform -chdir=infra output -raw app_url`. `llm_spent_before` counts once: the agent seeds a ledger that does not exist yet and never seeds one twice, so a later apply with another value changes nothing until the ledger is new again (a destroy removes it).

## 7. Create the demo users, run the live check and record the demo

1. One user per role, `demo-sales`, `demo-supervisor` and `demo-analyst`, each with a new random password printed once to this terminal. Run it again to replace all three passwords.

   ```powershell
   uv run python -m scripts.aws.demo_users
   ```

   Each demo user is one subject to the policy, however many people sign in as it. Three identifier hits lock that role for all of them, and a lock lasts until it is cleared, which nothing deployed can do; the per-subject limits are shared the same way. Record the demo before anyone else gets a password. If a role is locked or out of questions, make its user again: a new subject, with no lock and fresh limits, while the old subject's events stay in the audit log:

   ```powershell
   uv run python -m scripts.aws.demo_users --recreate analyst
   ```

   A demo password also signs in through Cognito's own API with the public client id. That token cannot ask anything, but it can change the user's password or delete the user (POLICY.md section 12); `--recreate` is the way back from that too.

2. Run the live check (docs/plans/phase-7.md, section 8) against the site's address. It asks the site as a visitor with no login would, and makes no AWS call. It checks that plain HTTP is redirected to HTTPS; that pages carry the content security policy with a fresh nonce, HSTS, nosniff and no referrer; that the health check answers; that a question or a trace without a login gets 401; and that the agent's and the MCP server's own paths are not served. It writes `results/deploy/live_check.json`:

   ```powershell
   uv run python -m scripts.live_check (terraform -chdir=infra output -raw app_url)
   ```
3. Record the demo against the live URL: log in as each role, ask the same question, and show that each sees its own columns, the SQL, the result table and the trace.

## 8. Destroy, and check Billing the next day

```powershell
terraform -chdir=infra destroy -var "image_tag=$tag" -var "llm_spent_before=$spent"
```

Read the list before answering `yes`: everything in the stack goes, and nothing is kept:

- the repositories with their images, and the dump's bucket with the dump;
- every secret at once, with no recovery window, so the next deploy can make them again;
- the database, with no final snapshot and no backups;
- every log group, the user pool and its users, the ledger's file system, the load balancer and the distribution.

The next day:

- **Billing:** Billing and Cost Management, Bills, this month by service. Charges should stop at the destroy's hour.
- **Leftovers:** Resource Groups, Tag Editor, in us-east-2 and global, for the tag `Project = claimlens`: only the bootstrap's resources should remain. Also look for what SPEC names: Elastic IP addresses and RDS snapshots (there should be none), and log groups under `/claimlens/` and `/aws/rds/instance/claimlens/`.
- **Secrets Manager:** the secret RDS made for the master password (`rds!db-...`) goes with the instance; check that it is gone or scheduled for deletion.

The deployed ledger goes with the destroy, and the local ledger never saw what it spent: at most $0.25 for each UTC day the deployment was up. The next deploy counts those days in `$earlierDays` (step 3). Local runs do not, so until the local ledger can take in what a deployment spent, the OpenAI project's own budget is the backstop for that difference.

SPEC asks for two deploys from scratch: repeat steps 3 to 8. The backend (step 2) stays initialised.

## The task execution role and the task role

Each ECS task has two roles, for two different callers (`infra/ecs.tf`):

- **The execution role** is used by ECS itself, before and around the container: it pulls the image from ECR, reads the secrets that become the container's environment variables, and sends the container's output to CloudWatch. The code inside the task never holds its credentials. Here each service has its own, `claimlens-<service>-execution`, and each may pull only its own image, write only its own log group, and read only its own secrets:
  - web: `claimlens/session`;
  - agent: `claimlens/openai` and `claimlens/db/cl_question_writer`;
  - mcp: `claimlens/fingerprint` and the five other `claimlens/db/*` passwords;
  - loader: no secret.
- **The task role** is what the code in the container may call while it runs, through credentials ECS hands the container. Only two tasks have one:
  - the agent: mount and write its spend ledger on EFS, through the ledger's access point only;
  - the loader: read the dump object, read and write the six `claimlens/db/*` passwords, and read RDS's master password.

  The web and the MCP server have none: their code calls no AWS API, so a flaw in either reaches no AWS credentials at all.

To see both on a task: the ECS console, Task definitions, `claimlens-agent`, the JSON tab (`executionRoleArn` and `taskRoleArn`); then each role's policy in IAM, Roles.

## Which security group lets what reach the database

The database's group, `claimlens-rds`, admits PostgreSQL (TCP 5432) from exactly three groups and nothing else: no address range, no prefix list (`infra/network.tf`).

| From | Why |
| --- | --- |
| `claimlens-mcp` | the MCP server's login roles: the user roles' views, the audit writer, the policy reader |
| `claimlens-agent` | the agent's question writer, which records each question (POLICY.md, section 9) |
| `claimlens-loader` | the one-off loader, as RDS's master user |

Around it, every group admits one hop and leaves for the next one, plus 443 for the tasks (images, secrets, logs, Cognito, OpenAI):

| Group | In | Out |
| --- | --- | --- |
| `claimlens-alb` | 80 from CloudFront's origin-facing prefix list | 3000 to web |
| `claimlens-web` | 3000 from alb | 8100 to agent, 443 |
| `claimlens-agent` | 8100 from web | 8000 to mcp, 5432 to rds, 2049 to efs, 443 |
| `claimlens-mcp` | 8000 from agent | 5432 to rds, 443 |
| `claimlens-loader` | nothing | 5432 to rds, 443 |
| `claimlens-rds` | 5432 from mcp, agent, loader | nothing |
| `claimlens-efs` | 2049 from agent | nothing |

The database also sits in private subnets whose route table has no route out, and is not publicly accessible. The web, for one, cannot reach it: its group has no way out on 5432, and the database's group does not admit it. To read the rules live: the VPC console, Security groups, `claimlens-rds`, Inbound rules.

## Following one request through CloudWatch logs

A question goes CloudFront, load balancer, web, agent, MCP server, database. Each service logs to its own group, kept 7 days: `/claimlens/web`, `/claimlens/agent`, `/claimlens/mcp`, and the database's `/aws/rds/instance/claimlens/postgresql`.

- **CloudFront and the load balancer** keep no logs here (their access logs are off). CloudFront stamps each request with `X-Amz-Cf-Id`, and the load balancer adds `X-Amzn-Trace-Id` before it reaches the web.
- **The agent** gives every request an id: the `X-Request-Id` header of its answer, and `request_id` in an error's body. It logs a refused or failed question with that id (`ask <id> refused: <code>`).
- **The MCP server** receives the same id as the tool call's correlation id, and writes it into the call's audit event in the database, with the role, the tool and the outcome.
- **The database** logs errors, such as a statement cancelled by its time limit, with the statement's text. To see every statement for a while, apply with `-var db_log_min_duration_ms=0` (it takes effect without a restart), ask the question, then apply again without it. Only do that after the loader has finished.

To follow one question: ask it, note the time, then in CloudWatch, Logs Insights, select the four groups, set the time range to that minute, and run:

```text
fields @timestamp, @log, @message
| sort @timestamp asc
| limit 200
```

Add `| filter @message like /<request id>/` to keep one request's lines once you have its id. A question the agent refuses, such as one asking for a social security number, is the easiest to find, as its id is in the agent's log. To watch live instead:

```powershell
aws logs tail /claimlens/agent --follow --since 10m
```

## Breaking one rule on purpose, and fixing it from the logs

SPEC's exercise: break a security group rule and find the cause from the logs alone. With nobody else using the site:

1. **Break it:** in the VPC console, Security groups, `claimlens-rds`, Inbound rules, delete the rule that admits `claimlens-mcp`. Terraform does not know yet; its state still has the rule.
2. **Make it show:** the MCP server keeps connections it already holds, so start a new task:

   ```powershell
   aws ecs update-service --cluster claimlens --service mcp --force-new-deployment
   ```

3. **Read the symptoms:** a question now fails in the web. `/claimlens/agent` shows the MCP call failing, and `/claimlens/mcp` shows the database connection to the RDS address on 5432 **timing out**. A timeout, not "password authentication failed" and not "connection refused", means packets are dropped on the way: a network rule, not a credential and not a stopped database.
4. **Find the cause:** the path is MCP task to database, so check the two groups on it. `claimlens-mcp` still allows 5432 out to `claimlens-rds`; `claimlens-rds` no longer admits `claimlens-mcp`.
5. **Fix it from the code:** Terraform sees the drift and puts the rule back:

   ```powershell
   terraform -chdir=infra plan -var "image_tag=$tag" -var "llm_spent_before=$spent" -var services_enabled=true
   ```

   The plan shows `aws_vpc_security_group_ingress_rule.rds_from_mcp` to be created. Apply it (as in step 6), then force a new MCP deployment again and watch `/claimlens/mcp` start and serve.

## When something goes wrong

| Symptom | Likely cause | Where to look |
| --- | --- | --- |
| A task stops with `ResourceInitializationError` about secrets | a secret has no value yet (step 5), or the execution role cannot read it | the stopped task's reason in the ECS console; `scripts.aws.upload_secrets` |
| `CannotPullContainerError` | `image_tag` names an image that was not pushed | `scripts.aws.push_images`; the repository in ECR |
| The site answers 403 `Forbidden` | the request did not come through CloudFront with its header, or the distribution is still deploying | the distribution's status in the CloudFront console |
| The site answers 502 or 503 | the web task is not healthy (`GET /api/healthz`) | `/claimlens/web`; the target group's health in EC2, Target groups |
| The site answers 504 | the web gave CloudFront no answer within 60 s, though the agent gives up at 55 s and the web's call to it at 58 s | `/claimlens/web`; `/claimlens/agent` |
| The web task stops at start with `EACCES` or `EROFS` | its root file system is read-only: it wrote somewhere other than `/tmp`, or `/tmp` is not writable by its user `node` | `/claimlens/web`; `VOLUME /tmp` in `web/Dockerfile` |
| Cognito says `redirect_mismatch` | the app client's callback is not `<app_url>/api/auth/callback` | `infra/cognito.tf`; the app client in Cognito |
| The agent's `/readyz` answers 503 | the spend budget is spent | `/claimlens/agent`; `CL_LLM_SPENT_BEFORE` |
