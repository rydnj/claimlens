"""The README dataset section is rendered from the manifest and never edited by hand."""

from __future__ import annotations

import json
from typing import Any

import pytest

from scripts.render_readme import BEGIN, END, MANIFEST, README, render, updated_readme

FAKE_MANIFEST: dict[str, Any] = {
    "synthea": {"version": "v9.9.9", "jar_sha256": "ab" * 32},
    "generation": {
        "state": "Massachusetts",
        "seed": 1,
        "clinician_seed": 2,
        "reference_date": "2026-12-01",
    },
    "run": {
        "name": "fake",
        "population": 1000,
        "files": {
            "patients": {"sha256": "cd" * 32, "rows": 1234},
            "payers": {"sha256": "ef" * 32, "rows": 5},
            "organizations": {"sha256": "01" * 32, "rows": 70},
            "providers": {"sha256": "23" * 32, "rows": 80},
        },
    },
    "window": {"start": "2016-12-01", "end": "2026-12-01"},
    "raw_rows": {"patients": 1234, "payers": 5, "organizations": 70, "providers": 80},
    "patients": {"alive": 1000, "deceased": 234},
    "view_rows": {
        "v_supervisor": {
            "claims": 98765,
            "patients": 1234,
            "payers": 6,
            "organizations": 72,
            "providers": 83,
        },
        "v_analyst": {
            "claims": 98765,
            "patients": 1234,
            "payers": 6,
            "organizations": 72,
            "providers": 83,
        },
        "v_sales": {"claims_summary": 4321, "membership_summary": 5432, "payers": 6, "regions": 7},
    },
}


def test_render_takes_every_number_from_the_manifest() -> None:
    section = render(FAKE_MANIFEST)
    assert "| `patients` | 1,234 | `cdcdcdcdcdcd…` |" in section
    assert "| `claims` | 98,765 |" in section
    assert "| Population (`-p`) | 1,000 |" in section
    assert "the 1,000 patients alive" in section
    assert "the 234 who died" in section
    assert "the 1,234 patient rows" in section
    assert "v9.9.9" in section


def test_render_shows_the_sales_tables() -> None:
    section = render(FAKE_MANIFEST)
    assert "| `claims_summary` | 4,321 |" in section
    assert "| `membership_summary` | 5,432 |" in section
    assert "| `regions` | 7 |" in section


def test_a_manifest_without_sales_counts_is_refused() -> None:
    # The manifest once predated the sales views and recorded none (review 2).
    stale = FAKE_MANIFEST | {
        "view_rows": {key: FAKE_MANIFEST["view_rows"][key] for key in ("v_supervisor", "v_analyst")}
        | {"v_sales": {}}
    }
    with pytest.raises(ValueError, match="sales"):
        render(stale)


def test_the_seeded_attack_rows_are_counted_from_the_manifest() -> None:
    # The views hold more payers, organizations and providers than raw: the attack rows.
    section = render(FAKE_MANIFEST)
    assert "1 payer, 2 organizations and 3 providers" in section


def test_one_table_stands_for_both_masked_views_only_if_their_rows_agree() -> None:
    # The section says supervisors and analysts see the same rows; that must be checked.
    differing = FAKE_MANIFEST | {
        "view_rows": {"v_supervisor": {"claims": 98765}, "v_analyst": {"claims": 98764}}
    }
    with pytest.raises(ValueError, match="analyst"):
        render(differing)


def test_update_replaces_only_the_generated_block() -> None:
    readme = f"intro\n{BEGIN}\nold\n{END}\noutro\n"
    assert updated_readme(readme, "new") == f"intro\n{BEGIN}\nnew\n{END}\noutro\n"


def test_readme_matches_the_committed_manifest() -> None:
    if not MANIFEST.exists():
        pytest.skip("no manifest yet; run python -m datagen report")
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    readme = README.read_text(encoding="utf-8")
    assert updated_readme(readme, render(manifest)) == readme, (
        "README.md is stale; run scripts/render_readme.py"
    )
