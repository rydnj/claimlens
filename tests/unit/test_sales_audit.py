"""The sales audit itself (datagen/sales_audit.py), on tables small enough to solve by hand."""

from __future__ import annotations

import datetime as dt
import itertools
from collections import Counter

import pytest

from datagen.sales_audit import (
    ALL,
    Equation,
    Finding,
    SalesCell,
    audit,
    sales_equations,
)

MONEY = {"charges": 0.0}
CLAIMS = {"claims": 1.0}


def one_measure(
    values: dict[str, float | None], measure: str = "charges"
) -> dict[str, dict[str, float] | None]:
    return {cell: None if v is None else {measure: v} for cell, v in values.items()}


def truth_of(values: dict[str, float], measure: str = "charges") -> dict[str, dict[str, float]]:
    return {cell: {measure: v} for cell, v in values.items()}


ROW = Equation("row", "P", ("A", "B", "C"))


def test_a_lone_suppressed_cell_is_pinned() -> None:
    published = one_measure({"P": 35, "A": None, "B": 10, "C": 20})
    findings = audit([ROW], published, truth_of({"A": 5}), {"A"}, MONEY)
    assert findings == [Finding("A", "charges", "pinned", 5.0, 5.0, 5.0)]


def test_two_suppressed_cells_hide_each_other() -> None:
    published = one_measure({"P": 35, "A": None, "B": None, "C": 20})
    assert audit([ROW], published, truth_of({"A": 5, "B": 10}), {"A"}, MONEY) == []


def rectangle(
    b: float,
) -> tuple[list[Equation[str]], dict[str, dict[str, float] | None], dict[str, dict[str, float]]]:
    """A 2x2 table with its margins; all four inner cells are suppressed."""
    inner = {"a": 5.0, "b": b, "c": 30.0, "d": 40.0}
    margins = {
        "R1": inner["a"] + inner["b"],
        "R2": inner["c"] + inner["d"],
        "C1": inner["a"] + inner["c"],
        "C2": inner["b"] + inner["d"],
    }
    margins["T"] = margins["R1"] + margins["R2"]
    equations = [
        Equation("across", "R1", ("a", "b")),
        Equation("across", "R2", ("c", "d")),
        Equation("across", "T", ("C1", "C2")),
        Equation("down", "C1", ("a", "c")),
        Equation("down", "C2", ("b", "d")),
        Equation("down", "T", ("R1", "R2")),
    ]
    published = one_measure({**dict.fromkeys(inner), **margins})
    return equations, published, truth_of(inner)


def test_a_rectangle_hides_its_corners_by_as_much_as_its_smallest_neighbours() -> None:
    # a = 5 + s, b = 20 - s, c = 30 - s, d = 40 + s, all >= 0: a ranges over [0, 25].
    assert audit(*rectangle(20.0), {"a"}, MONEY) == []


def test_a_rectangle_with_a_tiny_neighbour_leaves_its_corner_too_narrow() -> None:
    # With b = 0.5, s <= 0.5 and a reaches only 5.5, under 20% above 5.
    findings = audit(*rectangle(0.5), {"a"}, MONEY)
    assert len(findings) == 1
    finding = findings[0]
    assert (finding.cell, finding.kind, finding.true) == ("a", "too_narrow", 5.0)
    assert finding.low == pytest.approx(0.0, abs=1e-9)
    assert finding.high == pytest.approx(5.5)


def test_complementary_cells_need_no_margin_only_freedom() -> None:
    # b moves with a, so b is not pinned, though its range [0, 0.5 + 5] is lopsided.
    equations, published, truth = rectangle(0.5)
    assert audit(equations, published, truth, set(), MONEY) == []


def test_a_zero_forced_by_a_zero_total_is_not_a_finding() -> None:
    published: dict[str, dict[str, float] | None] = {
        "P": {"claims": 40, "outstanding": 0},
        "A": None,
        "B": None,
        "C": {"claims": 20, "outstanding": 0},
    }
    truth = {"A": {"claims": 5, "outstanding": 0}, "B": {"claims": 15, "outstanding": 0}}
    bounds = {"claims": 1.0, "outstanding": 0.0}
    assert audit([ROW], published, truth, {"A"}, bounds) == []


def test_a_cell_the_equations_determine_is_found_through_its_claims() -> None:
    # B = Q - C, then A = P - B: both pinned in claims, while their zero outstanding
    # balances would pass on their own.
    equations = [Equation("row", "P", ("A", "B")), Equation("row", "Q", ("B", "C"))]
    published: dict[str, dict[str, float] | None] = {
        "P": {"claims": 20, "outstanding": 0},
        "Q": {"claims": 40, "outstanding": 0},
        "A": None,
        "B": None,
        "C": {"claims": 25, "outstanding": 0},
    }
    truth = {"A": {"claims": 5, "outstanding": 0}, "B": {"claims": 15, "outstanding": 0}}
    findings = audit(equations, published, truth, {"A"}, {"claims": 1.0, "outstanding": 0.0})
    assert {(f.cell, f.measure, f.kind) for f in findings} == {
        ("A", "claims", "pinned"),
        ("B", "claims", "pinned"),
    }


def test_claims_bounded_by_one_each_can_pin_a_cell() -> None:
    # Two suppressed cells sharing 2 claims must have one claim each.
    published = one_measure({"P": 22, "A": None, "B": None, "C": 20}, "claims")
    truth = truth_of({"A": 1, "B": 1}, "claims")
    findings = audit([ROW], published, truth, {"A", "B"}, CLAIMS)
    assert {(f.cell, f.kind) for f in findings} == {("A", "pinned"), ("B", "pinned")}


def test_a_primary_cell_at_the_smallest_value_only_needs_room_above() -> None:
    # A has 1 claim, the least possible; it may rise to 1 + 10 - 1 = 10.
    published = one_measure({"P": 31, "A": None, "B": None, "C": 20}, "claims")
    assert audit([ROW], published, truth_of({"A": 1, "B": 10}, "claims"), {"A"}, CLAIMS) == []


def test_a_parent_at_the_floor_its_listed_children_set_needs_room_only_above() -> None:
    # Q has three listed months of at least one claim each, so it holds at least 3,
    # which is its true value; above, it may reach 40 - 2 (Q2's two listed months).
    equations = [
        Equation("quarter>year", "Y", ("Q", "Q2")),
        Equation("month>quarter", "Q", ("M1", "M2", "M3")),
        Equation("month>quarter", "Q2", ("M4", "M5")),
    ]
    true: dict[str, float] = {"Q": 3, "Q2": 37, "M1": 1, "M2": 1, "M3": 1, "M4": 18, "M5": 19}
    published = one_measure({"Y": 40, **dict.fromkeys(true)}, "claims")
    primary = {"Q", "M1", "M2", "M3"}
    assert audit(equations, published, truth_of(true, "claims"), primary, CLAIMS) == []


def test_a_complement_pinned_behind_a_zero_is_found_only_when_protected() -> None:
    # A (primary) holds 0 and Q = A + E pins it there, so its complement B = P - C - A is
    # pinned at 30: a finding when every suppressed cell is protected, not otherwise.
    equations = [ROW, Equation("other", "Q", ("A", "E"))]
    published = one_measure({"P": 50, "A": None, "B": None, "C": 20, "Q": 7, "E": 7})
    truth = truth_of({"A": 0, "B": 30})
    findings = audit(equations, published, truth, {"A"}, MONEY)
    assert [(f.cell, f.kind, f.true) for f in findings] == [("B", "pinned", 30.0)]
    assert audit(equations, published, truth, {"A"}, MONEY, protected={"A"}) == []


def test_worker_processes_find_what_one_process_finds() -> None:
    # The rectangle and a separate row are two components, so each is a task of its own.
    equations, published, truth = rectangle(0.5)
    equations = [*equations, Equation("row", "P", ("X", "Y"))]
    published = {**published, "P": {"charges": 9.0}, "X": None, "Y": {"charges": 4.0}}
    truth = {**truth, "X": {"charges": 5.0}}
    serial = audit(equations, published, truth, {"a", "X"}, MONEY)
    assert {(f.cell, f.kind) for f in serial} == {("a", "too_narrow"), ("X", "pinned")}
    assert audit(equations, published, truth, {"a", "X"}, MONEY, workers=2) == serial


def test_a_suppressed_total_with_no_published_parent_is_unbounded() -> None:
    published = one_measure({"P": None, "A": None, "B": None, "C": 20})
    truth = truth_of({"P": 35, "A": 5, "B": 10})
    assert audit([ROW], published, truth, {"A"}, MONEY) == []


def test_unlisted_cells_are_published_zeros() -> None:
    # C is not listed, so A + B = 15 exactly as if C were 0.
    published = one_measure({"P": 15, "A": None, "B": None})
    assert audit([ROW], published, truth_of({"A": 5, "B": 10}), {"A"}, MONEY) == []


def test_published_totals_that_do_not_add_up_are_an_error() -> None:
    published = one_measure({"P": 36, "A": 5, "B": 10, "C": 20})
    with pytest.raises(ValueError, match="does not add up"):
        audit([ROW], published, {}, set(), MONEY)


def _cells() -> list[SalesCell]:
    """One payer in one county over two months, with every level above them."""
    payers = [("payer", "Aetna", "Private"), ("plan_type", ALL, "Private"), ("all", ALL, ALL)]
    regions = [("county", "Essex County"), ("all", ALL)]
    periods = [
        ("month", dt.date(2026, 10, 1)),
        ("month", dt.date(2026, 11, 1)),
        ("quarter", dt.date(2026, 10, 1)),
        ("year", dt.date(2026, 1, 1)),
    ]
    return [
        SalesCell(*payer, *region, *period)
        for payer, region, period in itertools.product(payers, regions, periods)
    ]


def test_sales_equations_follow_every_hierarchy() -> None:
    equations = sales_equations(_cells())
    assert Counter(e.family for e in equations) == {
        "payer>plan_type": 8,  # one per region and period
        "plan_type>all": 8,
        "county>all": 12,  # one per payer level and period
        "month>quarter": 6,  # one per payer level and region
        "quarter>year": 6,
        "month>year": 6,
    }
    quarter = SalesCell(
        "payer", "Aetna", "Private", "county", "Essex County", "quarter", dt.date(2026, 10, 1)
    )
    [equation] = [e for e in equations if e.family == "month>quarter" and e.parent == quarter]
    assert [c.period_start for c in equation.children if isinstance(c, SalesCell)] == [
        dt.date(2026, 10, 1),
        dt.date(2026, 11, 1),
    ]


def test_a_listed_cell_without_its_parent_is_an_error() -> None:
    cells = [c for c in _cells() if c.payer_level != "plan_type"]
    with pytest.raises(ValueError, match="its parent"):
        sales_equations(cells)
