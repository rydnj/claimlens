"""How suppressed sales cells are presented (POLICY.md section 5, control 5).

In the sales tables an empty value always means suppressed: every level and member
column is spelled out, so only a suppressed measure is NULL. The server shows each one
as the same words, whether the cell was suppressed for being small or to protect
another cell, and counts them.
"""

from __future__ import annotations

from mcp_server.policy.roles import Role
from mcp_server.policy.suppression import SUPPRESSED_TEXT, present
from mcp_server.tools import Cell

ROWS: list[list[Cell]] = [
    ["payer", "Acme", "county", "Essex County", "month", "2026-01-01", 120, 5400.5, False],
    ["payer", "Acme", "county", "Dukes County", "month", "2026-01-01", None, None, True],
]


def test_sales_sees_the_same_words_for_every_suppressed_value() -> None:
    rows, suppressed = present(Role.SALES, ROWS)
    assert rows[0] == ROWS[0]
    assert rows[1] == [*ROWS[1][:6], SUPPRESSED_TEXT, SUPPRESSED_TEXT, True]
    assert suppressed == 2


def test_other_roles_see_empty_values_unchanged() -> None:
    for role in (Role.SUPERVISOR, Role.ANALYST):
        rows, suppressed = present(role, ROWS)
        assert rows == ROWS
        assert suppressed == 0


def test_the_words_carry_no_count_or_reason() -> None:
    assert not any(character.isdigit() for character in SUPPRESSED_TEXT)
    assert "primary" not in SUPPRESSED_TEXT
    assert "complementary" not in SUPPRESSED_TEXT
