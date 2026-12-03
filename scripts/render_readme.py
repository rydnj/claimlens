"""Render the README dataset section from results/dataset/manifest.json.

Every number in the section comes from the manifest, which `python -m datagen report`
writes from the loaded database, so no figure in the README is typed by hand
(CLAUDE.md). `--check` exits with status 1 when the README is out of date.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
README = ROOT / "README.md"
MANIFEST = ROOT / "results" / "dataset" / "manifest.json"
BEGIN = "<!-- BEGIN GENERATED: dataset -->"
END = "<!-- END GENERATED: dataset -->"
SHA_PREFIX = 12
VIEW_ORDER = (
    "patients",
    "encounters",
    "claims",
    "claim_lines",
    "conditions",
    "procedures",
    "medications",
    "member_months",
    "payers",
    "organizations",
    "providers",
    "codes",
)
SALES_ORDER = ("claims_summary", "membership_summary", "payers", "regions")
# Reference tables the attack seed adds rows to (D10), by the word for one row.
SEEDED = (("payers", "payer"), ("organizations", "organization"), ("providers", "provider"))


def _seeded_rows(raw: dict[str, int], views: dict[str, int]) -> str:
    """How many rows each seeded table's views hold beyond raw, as words."""
    counts = [
        f"{views[table] - raw[table]:,} {one if views[table] - raw[table] == 1 else table}"
        for table, one in SEEDED
    ]
    return f"{', '.join(counts[:-1])} and {counts[-1]}"


def render(manifest: dict[str, Any]) -> str:
    """The markdown between the README markers."""
    synthea, generation, run = manifest["synthea"], manifest["generation"], manifest["run"]
    window = manifest["window"]
    supervisor = manifest["view_rows"]["v_supervisor"]
    if manifest["view_rows"]["v_analyst"] != supervisor:
        raise ValueError(
            "the supervisor and analyst views have different row counts, so one table "
            "cannot stand for both; show the analyst counts too"
        )
    sales = manifest["view_rows"].get("v_sales") or {}
    if set(sales) != set(SALES_ORDER):
        raise ValueError(
            "the manifest does not count every sales table; run python -m datagen report"
        )
    lines = [
        f"Generated with Synthea {synthea['version']} "
        f"(jar SHA-256 `{synthea['jar_sha256'][:SHA_PREFIX]}…`), "
        f"run `{run['name']}`.",
        "",
        "| Setting | Value |",
        "| --- | --- |",
        f"| State | {generation['state']} |",
        f"| Population (`-p`) | {run['population']:,} |",
        f"| Seeds (`-s`, `-cs`) | {generation['seed']}, {generation['clinician_seed']} |",
        f"| Reference date (today in every query) | {generation['reference_date']} |",
        f"| Role views cover | {window['start']} up to {window['end']} |",
        "",
        "Raw tables, exactly as exported (row counts match the CSVs):",
        "",
        "| Table | Rows | CSV SHA-256 |",
        "| --- | ---: | --- |",
    ]
    for table, rows in manifest["raw_rows"].items():
        digest = run["files"][table]["sha256"][:SHA_PREFIX]
        lines.append(f"| `{table}` | {rows:,} | `{digest}…` |")
    patients = manifest["patients"]
    lines += [
        "",
        f"Synthea's population counts the living: the {patients['alive']:,} patients alive on "
        f"the reference date and the {patients['deceased']:,} who died during the simulation "
        f"make up the {manifest['raw_rows']['patients']:,} patient rows.",
        "",
        "Role views (supervisors and analysts see the same rows, masked differently):",
        "",
        "| View | Rows |",
        "| --- | ---: |",
    ]
    for view in VIEW_ORDER:
        if view in supervisor:
            lines.append(f"| `{view}` | {supervisor[view]:,} |")
    lines += [
        "",
        f"Beyond the raw tables, these views hold the attack rows seeded for the injection "
        f"tests (D10): {_seeded_rows(manifest['raw_rows'], supervisor)}, whose names carry "
        "prompt-injection text or a synthetic patient's SSN.",
        "",
        "Sales tables (summary cells only, suppressed when the database is built):",
        "",
        "| Table | Rows |",
        "| --- | ---: |",
    ]
    lines += [f"| `{table}` | {sales[table]:,} |" for table in SALES_ORDER]
    return "\n".join(lines)


def updated_readme(readme: str, section: str) -> str:
    start, end = readme.index(BEGIN) + len(BEGIN), readme.index(END)
    return f"{readme[:start]}\n{section}\n{readme[end:]}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail if the README is stale")
    args = parser.parse_args(argv)
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    readme = README.read_text(encoding="utf-8")
    new = updated_readme(readme, render(manifest))
    if args.check:
        if new != readme:
            print("README.md dataset section is stale; run scripts/render_readme.py")
            return 1
        return 0
    README.write_text(new, encoding="utf-8", newline="\n")
    print("README.md dataset section updated")
    return 0


if __name__ == "__main__":
    sys.exit(main())
