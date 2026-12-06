"""The "How it's built" page's curated text (web/lib/build-story.json).

The page summarizes decisions from docs/DECISIONS.md and links to the code and tests behind
each control. These tests keep it honest: every decision it cites is in the log under the
same title, every file it links to exists, and its own text carries no number, since every
number the web shows comes from results/ (CLAUDE.md, D319).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
STORY = ROOT / "web" / "lib" / "build-story.json"
DECISIONS = ROOT / "docs" / "DECISIONS.md"
TEXT_FIELDS = ("short", "chose", "over", "because", "name", "does", "stops", "tech")
PATH_FIELDS = ("where", "proof", "path")


def _story() -> dict[str, Any]:
    story: dict[str, Any] = json.loads(STORY.read_text(encoding="utf-8"))
    return story


def _entries() -> list[dict[str, Any]]:
    story = _story()
    return [*story["decisions"], *story["controls"], *story["components"]]


def test_every_cited_decision_is_in_the_log_under_the_same_title() -> None:
    log = DECISIONS.read_text(encoding="utf-8")
    titles = dict(re.findall(r"^### D(\d+)\. (.+)$", log, flags=re.MULTILINE))
    cited = _story()["decisions"]
    assert cited
    assert len({entry["id"] for entry in cited}) == len(cited)
    for entry in cited:
        assert titles.get(str(entry["id"])) == entry["title"], entry["id"]


def test_every_linked_file_exists() -> None:
    paths = [entry[field] for entry in _entries() for field in PATH_FIELDS if field in entry]
    assert paths
    for path in paths:
        assert not Path(path).is_absolute()
        assert (ROOT / path).is_file(), path


def test_the_curated_text_carries_no_number_of_its_own() -> None:
    for entry in _entries():
        for field in TEXT_FIELDS:
            if field in entry:
                assert not re.search(r"\d", entry[field]), (field, entry[field])
