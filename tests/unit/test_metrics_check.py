"""The owner's sign-off of the metric hand check (docs/METRICS_CHECK.md). It is bound to
each check as it was signed off, so a check whose queries or results change afterwards
shows unticked until it is signed off again."""

from __future__ import annotations

import copy
import datetime as dt
from typing import Any

from scripts.metrics_check import check_digest, render_doc, sign_off, signed_off

DAY = dt.date(2026, 12, 3)


def check(number: int, value: str = "820621") -> dict[str, Any]:
    return {
        "number": number,
        "title": f"Check {number}",
        "role": "supervisor",
        "metric": "claim_count",
        "definition": "Number of claims.",
        "request": {"name": "claim_count"},
        "metric_sql": "SELECT COUNT(*) AS claim_count FROM v_supervisor.claims AS f",
        "metric_columns": ["claim_count"],
        "metric_rows": [[value]],
        "raw_sql": "SELECT count(*) AS claim_count FROM raw.claims c",
        "raw_columns": ["claim_count"],
        "raw_rows": [[value]],
        "note": "Every claim.",
        "match": True,
    }


def report(*checks: dict[str, Any]) -> dict[str, Any]:
    return {"run": "full", "checks": list(checks)}


def test_a_digest_depends_on_the_content_not_the_key_order() -> None:
    first = check(1)
    reordered = dict(reversed(list(first.items())))
    assert check_digest(first) == check_digest(reordered)
    assert check_digest(first) != check_digest(check(1, value="820622"))


def test_a_sign_off_covers_every_check_as_it_stands() -> None:
    signoff = sign_off(report(check(1), check(2)), DAY)
    assert signoff["signed_off_on"] == "2026-12-03"
    assert signoff["run"] == "full"
    assert set(signoff["checks"]) == {"1", "2"}
    assert all(signed_off(c, signoff) for c in (check(1), check(2)))


def test_a_check_that_changed_after_the_sign_off_is_not_signed_off() -> None:
    signoff = sign_off(report(check(1)), DAY)
    changed = copy.deepcopy(check(1))
    changed["metric_sql"] += " WHERE f.claim_kind = 'encounter'"
    assert not signed_off(changed, signoff)
    assert not signed_off(check(1), None)


def test_the_document_ticks_only_the_checks_signed_off_as_they_are() -> None:
    signoff = sign_off(report(check(1), check(2)), DAY)
    doc = render_doc(report(check(1), check(2, value="5")), signoff)
    assert doc.count("- [x] Checked by the owner on 2026-12-03") == 1
    assert doc.count("- [ ] Checked by the owner") == 1
    assert "- Signed off by the owner: 1 of 2, on 2026-12-03" in doc


def test_without_a_sign_off_every_box_is_empty() -> None:
    doc = render_doc(report(check(1), check(2)))
    assert doc.count("- [ ] Checked by the owner") == 2
    assert "- Signed off by the owner: 0 of 2" in doc
