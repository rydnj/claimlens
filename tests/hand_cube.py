"""A cube small enough to suppress by hand, shared by the SQL test of mart.suppress_cells
(tests/db/test_sales_cube.py) and the test of its in-memory mirror
(tests/unit/test_sales_repair.py), so both must give the same answer."""

from __future__ import annotations

# cell id: people covered. Cells 1 to 4 are one equation, 11 to 14 another, and so on.
HAND_CELLS = {
    # 1 = 2 + 3 + 4. Cell 2 (5 people) is primary; the smallest published cell, 3, hides it.
    1: 30, 2: 5, 3: 12, 4: 13,
    # 11 = 12 + 13 + 14. Two primary cells, neither covering 11, so 14 joins them.
    11: 25, 12: 4, 13: 6, 14: 15,
    # 21 = 22. A parent of 7 people with one child: both primary.
    21: 7, 22: 7,
    # 31 = 32 in family 1 and 33 = 32 + 34 + 35 in family 2. Family 2 hides 32 to protect
    # 34; the next round, family 1 must then hide 31, whose only child is 32.
    31: 12, 32: 12, 33: 40, 34: 3, 35: 25,
    # A 2x2 table (41 42 / 43 44) with row totals 45 and 46, column totals 47 and 48 and
    # total 49. Hiding 41 forces 42 (its row) and 43 (its column), then 44 (42's column).
    41: 5, 42: 20, 43: 30, 44: 40, 45: 25, 46: 70, 47: 35, 48: 60, 49: 95,
    # 51 = 52 + 53 + 54. Cell 53 is empty, so it is never chosen.
    51: 20, 52: 8, 53: 0, 54: 12,
    # 61 = 62 + 63 + 64. A tie between 63 and 64 goes to the lower id.
    61: 24, 62: 3, 63: 11, 64: 11,
    # 71 = 72 + 73. A tie between a child and its parent goes to the child.
    71: 12, 72: 5, 73: 12,
}  # fmt: skip
HAND_EQUATIONS = [  # (family, parent, children)
    (1, 1, (2, 3, 4)),
    (1, 11, (12, 13, 14)),
    (1, 21, (22,)),
    (1, 31, (32,)),
    (2, 33, (32, 34, 35)),
    (1, 45, (41, 42)),
    (1, 46, (43, 44)),
    (1, 49, (47, 48)),
    (2, 47, (41, 43)),
    (2, 48, (42, 44)),
    (2, 49, (45, 46)),
    (1, 51, (52, 53, 54)),
    (1, 61, (62, 63, 64)),
    (1, 71, (72, 73)),
]
HAND_EXPECTED = {
    2: "primary", 3: "complementary",
    12: "primary", 13: "primary", 14: "complementary",
    21: "primary", 22: "primary",
    34: "primary", 32: "complementary", 31: "complementary",
    41: "primary", 42: "complementary", 43: "complementary", 44: "complementary",
    52: "primary", 54: "complementary",
    62: "primary", 63: "complementary",
    72: "primary", 73: "complementary",
}  # fmt: skip
