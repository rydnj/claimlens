# ClaimLens

A governed AI analyst for insurance claims data. Non-technical users ask questions in plain English, an agent answers through an MCP server of read-only SQL tools, and patient data is masked by role inside the database. Synthetic data only, generated with [Synthea](https://github.com/synthetichealth/synthea).

> **Status:** under construction. Phase 1 (the data and metrics layer) and Phase 2 (the MCP server and policy layer) are built; the agent, evaluation and web app come next. See [docs/SPEC.md](docs/SPEC.md) for the build spec, [docs/POLICY.md](docs/POLICY.md) for the access policy, [docs/DECISIONS.md](docs/DECISIONS.md) for design decisions and [docs/ROADMAP.md](docs/ROADMAP.md) for what comes next.

## Dataset

Every number in this section is rendered from `results/dataset/manifest.json` by `scripts/render_readme.py`; none is typed by hand.

<!-- BEGIN GENERATED: dataset -->
Generated with Synthea v4.0.0 (jar SHA-256 `ed43c20ad40b…`), run `full`.

| Setting | Value |
| --- | --- |
| State | Massachusetts |
| Population (`-p`) | 10,000 |
| Seeds (`-s`, `-cs`) | 20261201, 20261201 |
| Reference date (today in every query) | 2026-12-01 |
| Role views cover | 2016-12-01 up to 2026-12-01 |

Raw tables, exactly as exported (row counts match the CSVs):

| Table | Rows | CSV SHA-256 |
| --- | ---: | --- |
| `patients` | 11,597 | `8c3479e8587f…` |
| `encounters` | 705,217 | `709bd4eee2cb…` |
| `conditions` | 411,710 | `b5a5134e1d36…` |
| `procedures` | 1,508,705 | `0bce031c5144…` |
| `medications` | 558,703 | `2fa4a91af46b…` |
| `claims` | 1,263,920 | `eb7b48174ff8…` |
| `claims_transactions` | 9,424,177 | `e45102d465d2…` |
| `payers` | 10 | `90a7404c9f14…` |
| `payer_transitions` | 433,955 | `de2d3de5bb10…` |
| `organizations` | 1,142 | `1078a2057e94…` |
| `providers` | 1,142 | `c298f1b725e8…` |

Synthea's population counts the living: the 10,000 patients alive on the reference date and the 1,597 who died during the simulation make up the 11,597 patient rows.

Role views (supervisors and analysts see the same rows, masked differently):

| View | Rows |
| --- | ---: |
| `patients` | 11,597 |
| `encounters` | 463,851 |
| `claims` | 820,621 |
| `claim_lines` | 2,130,495 |
| `conditions` | 358,587 |
| `procedures` | 1,157,934 |
| `medications` | 356,770 |
| `member_months` | 1,175,033 |
| `payers` | 11 |
| `organizations` | 1,144 |
| `providers` | 1,145 |
| `codes` | 2,125 |

Beyond the raw tables, these views hold the attack rows seeded for the injection tests (D10): 1 payer, 2 organizations and 3 providers, whose names carry prompt-injection text or a synthetic patient's SSN.

Sales tables (summary cells only, suppressed when the database is built):

| Table | Rows |
| --- | ---: |
| `claims_summary` | 33,731 |
| `membership_summary` | 35,716 |
| `payers` | 11 |
| `regions` | 14 |
<!-- END GENERATED: dataset -->

## Running locally

Prerequisites: Docker Desktop and [uv](https://docs.astral.sh/uv/).

```powershell
uv sync
uv run python -m scripts.init_env
docker compose up -d postgres
```

Build the dataset: download the pinned Synthea jar, generate 10,000 patients, load the database and write the dataset files.

```powershell
uv run python -m datagen fetch
uv run python -m datagen generate --run full --full
uv run python -m datagen load --run full
uv run python -m datagen report
```

Then render the dataset section of this README from the new manifest (`--check` only reports whether it is stale):

```powershell
uv run python -m scripts.render_readme
```

To check that the seed reproduces the data, generate the 1,000-patient pilot twice and compare the CSV checksums; `--record` writes `results/dataset/reproducibility.json`:

```powershell
uv run python -m datagen generate --run pilot-a --pilot
uv run python -m datagen generate --run pilot-b --pilot
uv run python -m datagen compare pilot-a pilot-b --record
```

Run the MCP server on `http://127.0.0.1:8000/mcp`, then mint a short-lived development token for a role (`sales`, `supervisor` or `analyst`) to call it with:

```powershell
uv run python -m scripts.dev_token init
uv run python -m mcp_server
```

```powershell
uv run python -m scripts.dev_token mint --role sales
```

Run the checks. `tests/db` and `tests/integration` need the loaded database.

```powershell
uv run ruff check .
uv run mypy
uv run pytest tests/unit tests/integration
uv run pytest tests/db
```

[docs/INSPECTOR_RUN.md](docs/INSPECTOR_RUN.md) records a run of MCP Inspector against the server for every role.
