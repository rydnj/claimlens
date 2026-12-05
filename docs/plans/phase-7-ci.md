# Phase 7: CI, the smoke gate and its decisions

The CI part of Phase 7 (docs/plans/phase-7.md, section 6 and "The contract"), built in its
own session and branch. The main session folds these decisions into docs/DECISIONS.md
(D224 onwards).

## What was built

- **`.github/workflows/ci.yml`:** one workflow on every push and pull request, with six
  jobs: Checks, Unit, Evaluation gate, Images, Terraform, and the Terraform plan.
- **`--part smoke`** in the harness (`evals/harness.py`, `evals/measure.py`): the 30 ids
  under `smoke` in `evals/benchmark/split.json`, as runs named `ci_smoke_<system>_<model>`
  in a `ci_` campaign capped at $0.05.
- **`evals/gate.py`:**
  - `python -m evals gate --run FILE --baseline FILE`: the smoke gate.
  - `python -m evals dataset-check`: the dataset CI built is the committed one.
  - `python -m evals smoke-noise`: writes `results/ci/smoke_noise.json`.
- **Tests first,** with a red and a green record each:
  - `tests/unit/test_evals_gate.py` (`results/tdd/ci-gate-red.txt`, `ci-gate-green.txt`);
  - `tests/unit/test_ci_workflow.py` (`results/tdd/ci-workflow-red.txt`, `ci-workflow-green.txt`).
- **Untouched:** the frozen scorer's files and the `Scorer` and `describe_records` code. The
  scorer's version is still the freeze's, which `test_evals_harness.py` checks.

## What the owner sets on GitHub

- The secret `OPENAI_API_KEY`: a CI-only key, in an OpenAI project with its own budget.
- The variable `AWS_ROLE_ARN`: the bootstrap's plan-only role. Without it, the plan's job
  is skipped and the rest runs.

## Decisions

Each decision below is also in [docs/DECISIONS.md](../DECISIONS.md), numbered D262 to D279 (C1 to C18).

### C1. The Terraform plan is a job of its own

- **Choice:** the Terraform job runs `fmt` and `validate`. A second job, `terraform-plan`,
  runs the plan. It is the only job granted `id-token: write`, and it runs only when
  `vars.AWS_ROLE_ARN` is set, on a push or a pull request from a branch of this
  repository.
- **Alternatives:** the plan as the Terraform job's last step, behind the same condition.
- **Why:** a job's permissions hold for all of its steps, on every run. As a step, the
  OIDC permission would be granted on every run, including those that skip the plan. As a
  job, it exists only when the plan runs. GitHub gives a fork's pull request no OIDC token
  anyway; the condition says so where it can be read.

### C2. Every action pinned to a commit, from four publishers

- **Choice:** each `uses:` names a full commit SHA, with its release in a comment. Each
  SHA was resolved from its repository's tags on 2026-12-04, from these releases:

  | Action | Release |
  | --- | --- |
  | `actions/checkout` | v7.0.1 |
  | `actions/setup-node` | v7.2.0 |
  | `actions/cache` (`restore` and `save`) | v6.1.0 |
  | `actions/upload-artifact` | v7.0.2 |
  | `astral-sh/setup-uv` | v10.4.2 |
  | `hashicorp/setup-terraform` | v4.0.1 |
  | `aws-actions/configure-aws-credentials` | v6.3.2 |

  Freeing the disk, finding the baseline and building the images are shell steps, not
  marketplace actions.
- **Alternatives:** tags such as `@v7`; more marketplace actions, such as a disk cleaner or
  `docker/build-push-action`.
- **Why:** a tag can be moved to other code, and a commit cannot. Each further action
  would be more third-party code running with the job's token.

### C3. A read-only token, plus `actions: read` for the gate

- **Choice:** the workflow grants `contents: read`. The evaluation gate's job adds
  `actions: read`, so `gh` can find main's latest smoke run and download it. The plan's
  job adds `id-token: write`. No job may write.
- **Alternatives:** keeping main's smoke run in `actions/cache` instead, which needs no
  extra permission.
- **Why:** the plan keeps the baseline as an artifact. A cache entry is evicted after a
  week without use, or sooner when the repository passes 10 GB, which the dataset's cache
  alone comes near.

### C4. On every push and pull request, never `pull_request_target`

- **Choice:** `on: push` (every branch) and `pull_request`. A newer run cancels the older
  one on the same ref.
- **Alternatives:** pushes to main only, which leaves a branch without a pull request
  untested; `pull_request_target`.
- **Why:** the plan asks for every push and pull request. `pull_request_target` runs with
  this repository's secrets, so it must never run a fork's code.

### C5. The smoke runs on pull requests and on pushes to main, with the key, never for a fork

- **Choice:** the smoke and its gate run only when all of these hold:
  - the `OPENAI_API_KEY` secret is set;
  - the run is a push to main, or a pull request from a branch of this repository.

  A step's `if` cannot read a secret, so the job's `SMOKE` variable holds the answer,
  never the key. The key reaches only the step that asks the questions.
- **Alternatives:**
  - every push and pull request: a branch with an open pull request would pay twice for
    each push, once for each event;
  - pull requests only: main would never make a baseline.
- **Why:** SPEC asks for the smoke on every pull request, and main's runs make the
  baseline. GitHub withholds secrets from a fork's pull request; the condition also says
  it in so many words.

### C6. The gate's job never waits for the unit tests

- **Choice:** the evaluation gate has no `needs:`. It runs beside the Unit job.
- **Alternatives:** `needs: unit`, so that nothing is spent on code that fails its unit
  tests.
- **Why:** the leaky change (plan section 7) must fail both its unit test and red-team
  attack RT28. If the gate waited for Unit, a failing unit test would skip the red team.
  The smoke still runs only after the db, integration and red-team suites pass.

### C7. One fresh `.env`, made before the build

- **Choice:** `scripts/init_env.py` writes a fresh `.env` after the dependencies are
  installed. The build, the suites and the smoke all read it.
- **Alternatives:** the order the brief listed, with the fresh `.env` after the build.
- **Why:** Compose refuses to start PostgreSQL without its password, and the loader reads
  the role passwords and the surrogate key from `.env`. The suites log in with the
  passwords the build set, so a second fresh `.env` would lock them out.

### C8. The generated data is cached by the generator's inputs

- **Choice:**
  - The cache holds the Synthea jar and `data/synthea/runs/full`. Its key is a hash of
    `datagen/synthea.lock.json`, `datagen/synthea.properties` and `datagen/synthea.py`,
    which builds Synthea's arguments from the lock.
  - Restore and save are separate steps. The data is saved as soon as it is generated.
  - Every run verifies the jar against the lock (`python -m datagen fetch`), and loads
    the database from the CSVs.
- **Alternatives:**
  - one `actions/cache` step, which saves only when the whole job succeeds;
  - a key on the lock alone;
  - caching the loaded database instead.
- **Why:**
  - Generation is the slowest step. A failed suite later in the job must not throw it
    away.
  - The lock and the properties pin the run, and `synthea.py` turns them into Synthea's
    command line, so a change to any of the three can change the output.
  - A loaded database holds the passwords and surrogate key of the run that built it.

### C9. The dataset check compares fingerprints, not files

- **Choice:** after `python -m datagen report` rewrites `results/dataset/manifest.json`
  from CI's database, `python -m evals dataset-check` fails unless:
  - its fingerprint equals that of the manifest committed at HEAD;
  - and that one equals `dataset` in `evals/benchmark/split.json`, the dataset the
    benchmark's gold was made on.

  A unit test keeps the committed manifest and the split in step, so the second check
  fails only if the repository itself is inconsistent.
- **Alternatives:**
  - `git diff` on the manifest, which differs between identical builds in the generation
    time;
  - a full gold rerun (`python -m evals check`).
- **Why:** the fingerprint is the repository's own measure of "the same dataset"
  (`dataset_fingerprint`), and leaves out only the generation time. The smoke reruns its
  30 items' gold before it asks anything, so a gold drift on them stops the smoke before
  any spend.

### C10. The smoke part

- **Choice:**
  - `--part smoke` asks the 30 items the split lists under `smoke`, in every tier.
  - It runs at the standard tier, one question at a time, as its baseline, Phase 5's dev
    run, did.
  - Its run ids start with `ci_` (`ci_smoke_agent_gpt-6-luna`, and `ci_oraclesmoke_…` for
    an oracle run). The `ci_` campaign is capped at $0.05, and CI passes `--max-usd 0.05`.
  - CI starts a fresh ledger in the runner's temporary folder each run, with nothing spent
    before it (`scripts.llm_spend --init`). The command refuses a ledger that already
    exists.
- **Alternatives:**
  - the flex tier, at half the price;
  - CI runs under the `p5_` campaign;
  - the default ledger path in the checkout.
- **Why:**
  - At another tier, the paired items would differ in more than the code.
  - The CI key's OpenAI project has its own budget, so its spend belongs to neither
    Phase 5's nor Phase 6's cap.
  - Phase 5's gpt-6-luna run spent under a cent on these 30 items
    (`results/eval/runs/p5_dev_agent_gpt-6-luna.json`), so $0.05 leaves room, and still
    stops a runaway run.
  - The temporary folder makes "fresh" visible in the workflow, not a fact about runners.

### C11. The baseline is main's last passing smoke run

- **Choice:**
  - A push to main whose gate passed uploads its run file as the artifact
    `smoke-baseline`, kept 90 days.
  - Every smoke takes the newest unexpired `smoke-baseline` from main as its baseline.
    Until there is one, it takes Phase 5's run (`p5_dev_agent_gpt-6-luna.json`), which
    the gate compares on the 30 smoke items alone.
  - Every smoke run is also uploaded as `smoke-run`, kept 30 days, whatever its outcome.
- **Alternatives:** main's latest smoke run, passing or not.
- **Why:** if a failing run became the baseline, the next pull request would be judged
  against a lowered bar.

### C12. The gate's rules

- **Choice:** `python -m evals gate` exits 1 and prints its reasons when:
  - any item of the run leaked;
  - the run or its baseline is incomplete, replayed a recorded call, or is an oracle run;
  - the run did not ask exactly the 30 smoke items, each once, or the baseline lacks one
    of them (a dev run's other items are not compared);
  - the two were scored by different scorers: versions that score alike count as one
    (`SAME_SCORING`, D221);
  - the two ran a different system or model;
  - accuracy on the paired items fell more than 3 points AND the exact test gives
    p < 0.05 (C13).

  Each item's correctness is the scorer's own (`_correct` in `evals/stats.py`), and the
  3-point rule is Phase 6's (`GATE_POINTS`).

  In CI, the gate runs whenever a run file exists, even after the smoke step failed, so an
  incomplete run is reported as one.
- **Alternatives:** leaving out the system and model check, which the plan does not list.
- **Why:** the paired test assumes the two runs differ only in the code under test.
  Comparing gpt-6-luna with another model, or the agent with single-shot, would make its
  p-value mean nothing. The workflow always pairs like with like; the check stops the
  command from being misused.

### C13. The exact one-sided McNemar test

- **Choice:** the test reads only the discordant items: `lost` (right in the baseline,
  wrong in the run) and `gained` (the reverse). If nothing changed, each discordant item is
  as likely to go either way, so p is the chance of `lost` or more out of `lost + gained`
  at one half. That is a binomial tail, computed exactly with fractions. With none gained,
  5 lost fail and 4 pass. The unit tests check the p-values against hand-worked ones.
- **Alternatives:**
  - the 3-point rule alone;
  - a two-sided test;
  - a normal approximation.
- **Why:**
  - One smoke item is 3.3 points, so the 3-point rule alone fails on a single lost item.
    Two runs of the same agent, differing only in the prompt cache, disagreed on 15 of the
    120 dev items, 8 one way and 7 the other, and scored 22 and 24 on the 30 smoke items
    (`results/ci/smoke_noise.json`).
  - The gate asks only whether the run got worse.
  - With a handful of discordant items, an approximation is poor and the exact tail is
    cheap.

### C14. The noise counts are a results file of their own

- **Choice:** `python -m evals smoke-noise` writes `results/ci/smoke_noise.json` from the
  two run files:
  - the items right in one run and not the other, each way;
  - each run's score;
  - for every item both asked (the 120 dev items) and for the 30 smoke items.

  It refuses runs that cannot be paired (`pair_problems`, `evals/experiments.py`), and
  names no item. A unit test recomputes the file and checks the plan's counts against it.
- **Alternatives:** quoting the counts in the plan alone.
- **Why:** every number in the docs comes from a file in `results/` (CLAUDE.md).

### C15. Images: plain `docker build`, nothing pushed

- **Choice:** one `docker build` per image, with no registry, no login and no push:

  | Image | Dockerfile and target | Context |
  | --- | --- | --- |
  | MCP server | `docker/python.Dockerfile`, target `mcp` | repository root |
  | Agent | `docker/python.Dockerfile`, target `agent` | repository root |
  | Dev issuer | `docker/python.Dockerfile`, target `dev-issuer` | repository root |
  | Web | `web/Dockerfile` | `web/` |
  | RDS loader | `db/rds/Dockerfile` | `db/rds/` |

- **Alternatives:**
  - `docker/build-push-action` with GitHub's layer cache;
  - `docker compose build`.
- **Why:**
  - The job proves that every image builds. Pushing is the owner's deploy script's job.
  - A layer cache would take cache space the dataset needs, and another action.
  - Compose would need a `.env`, and the loader is not a Compose service.

### C16. Terraform

- **Choice:**
  - CI uses Terraform 1.17.3, the latest release when this was written, with the wrapper
    off.
  - The Terraform job runs `fmt -check -recursive infra`, then `init -backend=false` and
    `validate` in `infra/` and in `infra/bootstrap/`.
  - The plan's job assumes `AWS_ROLE_ARN` through OIDC in us-east-1, then runs
    `init -input=false` and `plan -input=false -lock=false` in `infra/`.
- **Alternatives:** the oldest version the owner may install, 1.10.
- **Why:**
  - Validating needs no backend and no account.
  - The plan-only role may read the state but not write its lock, hence `-lock=false`.
  - Pinning a version keeps `fmt` from changing under CI.

### C17. Freeing the runner's disk, in a shell step

- **Choice:** the gate's first step deletes the runner's preinstalled toolchains that
  nothing here uses: .NET, Android, GHC, CodeQL and Swift. It also prunes the pre-pulled
  Docker images, and prints the free space before and after.
- **Alternatives:** a marketplace action that does the same.
- **Why:** the CSVs (`results/dataset/manifest.json` gives their sizes) and the loaded
  database need more than a fresh runner has free. A shell step needs no third-party code.

### C18. The rest of the hygiene

- **Choice:**
  - Every checkout sets `persist-credentials: false`, so the token is not left in
    `.git/config`.
  - No script holds a `${{ }}` with a secret, or with text from the event, such as a pull
    request's title.
  - Secrets are bound in a step's own env, alone, and no script prints one or traces
    with `set -x`.
  - Every job has a timeout, and every step a name.
  - The web checks run on Node 24.

  `tests/unit/test_ci_workflow.py` checks each of these, and a mutation of the workflow
  for each rule fails its test.
- **Why:** these are the usual ways a workflow leaks its token or runs injected code.

## Known risks

- **The surrogate key** (plan section 11). CI builds with a fresh `CL_SURROGATE_KEY`.
  - Checked on the dev items: no gold result has a key column, and the gold SQL uses keys
    only in `count(DISTINCT …)` and joins, which a different key leaves unchanged.
  - If the gold still drifts, the smoke stops before any OpenAI call, with "gold results
    differ from their snapshots". The fix is then a `CL_SURROGATE_KEY` secret, and a step
    before `init_env` that writes it into `.env`, which `init_env` keeps.
- **The first run is slow.** With an empty cache, Synthea generates the full population
  single-threaded, as the lock requires. Later runs restore it.
- **Interfaces from the other sessions.** The images' contexts, the web scripts and the
  Terraform backend follow the contract. If a Dockerfile wants another context, only its
  step changes.
- **Compose reads the whole file.** The gate's job runs Compose with only the `.env` that
  `init_env` writes, which holds no OpenAI key. A `${VAR:?…}` that a new Compose service
  adds must therefore be a value `init_env` generates, or every Compose call in the job
  fails before PostgreSQL starts.

## Verified here, and not

- **Verified:**
  - ruff, mypy strict and `pytest -m unit` pass, the new tests among them;
  - the workflow parses, and its tests pass;
  - a mutation for each rule fails the workflow's tests;
  - `results/ci/smoke_noise.json` reproduces the plan's counts;
  - the unit suite also passes on Linux, as the Unit job runs it: in a `python:3.12-slim`
    container, as a non-root user. One existing test,
    `test_auth.py::test_the_key_set_loads_from_a_file`, passes only when the umask is 022,
    GitHub's runners' usual one: it writes the key file with the default mode, which a
    umask of 002 makes group-writable, and the server then refuses the file.
- **Not verified:**
  - The workflow has not run on GitHub.
  - No OpenAI call was made: the smoke's command was tested only on fixture run files.
  - The images, the Terraform commands and the web scripts belong to files the other
    sessions write, so they were not run here.
  - The `gh` query that finds the baseline has not run against the live API.
