"""The suppression repair (datagen/sales_repair.py) on cubes small enough to follow."""

from __future__ import annotations

import pytest

from datagen.sales_audit import Equation, audit
from datagen.sales_repair import (
    FAMILY_ORDER,
    ComplementaryRule,
    CubeCells,
    RepairError,
    check_rule,
    repair,
)
from tests.hand_cube import HAND_CELLS, HAND_EQUATIONS, HAND_EXPECTED


def hand_equations() -> list[Equation[int]]:
    return [
        Equation(FAMILY_ORDER[family - 1], parent, children)
        for family, parent, children in HAND_EQUATIONS
    ]


def test_the_rule_in_memory_gives_the_hand_built_answer() -> None:
    # tests/db/test_sales_cube.py holds mart.suppress_cells to the same answer.
    rule = ComplementaryRule(hand_equations(), HAND_CELLS)
    primary = rule.primary()
    picks = rule.close(frozenset(), primary)
    assert dict.fromkeys(primary, "primary") | dict.fromkeys(picks, "complementary") == (
        HAND_EXPECTED
    )


def test_the_rule_adds_only_what_a_new_cell_needs() -> None:
    rule = ComplementaryRule(hand_equations(), HAND_CELLS)
    hidden = frozenset(HAND_EXPECTED)
    assert rule.close(hidden, [35]) == []  # 32 and 34 already share its only equation
    # 45 is alone in 49 = 45 + 46, so 46 (70 people, and a child) joins it.
    assert rule.close(hidden, [45]) == [46]


def test_a_suppression_the_rule_would_not_make_is_refused() -> None:
    cube = CubeCells("hand", hand_equations(), dict(HAND_CELLS), {}, {}, {**HAND_EXPECTED})
    cube.reasons[4] = "complementary"
    with pytest.raises(RepairError, match="disagree on 1 cells"):
        check_rule(cube, ComplementaryRule(cube.equations, cube.people))


A, B, C, D, R1, R2, C1, C2, T = range(1, 10)


def rectangle_cube() -> CubeCells:
    """A 2x2 table (A B / C D) with row totals R1 and R2, column totals C1 and C2 and
    total T, as the rule leaves it: A (5 people) is primary, and its row and column
    force B, C and D. B holds only 0.5, so A can rise only to 5.5, under 20% above 5."""
    rows, columns = FAMILY_ORDER[0], FAMILY_ORDER[2]
    equations = [
        Equation(rows, R1, (A, B)),
        Equation(rows, R2, (C, D)),
        Equation(rows, T, (C1, C2)),
        Equation(columns, C1, (A, C)),
        Equation(columns, C2, (B, D)),
        Equation(columns, T, (R1, R2)),
    ]
    people = {A: 5, B: 20, C: 30, D: 40, R1: 25, R2: 70, C1: 35, C2: 60, T: 95}
    charges = {A: 5, B: 0.5, C: 30, D: 40, R1: 5.5, R2: 70, C1: 35, C2: 40.5, T: 75.5}
    values = {cell: {"charges": float(value)} for cell, value in charges.items()}
    reasons = {A: "primary", B: "complementary", C: "complementary", D: "complementary"}
    return CubeCells("rectangle", equations, people, values, {"charges": 0.0}, reasons)


def test_repair_suppresses_the_row_totals_when_a_tiny_neighbour_narrows_a_range() -> None:
    cube = rectangle_cube()
    rule = ComplementaryRule(cube.equations, cube.people)
    check_rule(cube, rule)
    rounds = repair(cube, rule)
    # With R1 published, A + B = 5.5 holds A under 6; hiding R1 forces R2 (T = R1 + R2).
    assert [(r.findings, r.audit, r.complementary) for r in rounds] == [
        ({"charges too_narrow": 1}, 1, 1)
    ]
    assert set(cube.reasons) == {A, B, C, D, R1, R2}
    published = {cell: None if cell in cube.reasons else v for cell, v in cube.values.items()}
    assert audit(cube.equations, published, cube.values, {A}, cube.lower_bounds) == []
