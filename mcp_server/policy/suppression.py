"""Presentation of suppressed sales cells (POLICY.md section 5, control 5).

The sales tables spell out every level and member, so the only empty values in them are
suppressed measures. The server shows each empty value in a sales result as the same
words, whether the cell was suppressed for covering few people or to protect another
cell, so the words reveal neither a count nor which rule applied. Other roles see no
suppression: an empty value there is just empty.
"""

from __future__ import annotations

from collections.abc import Sequence

from mcp_server.policy.roles import Role
from mcp_server.tools import Cell

SUPPRESSED_TEXT = "suppressed to protect small groups"


def present(role: Role, rows: Sequence[Sequence[Cell]]) -> tuple[list[list[Cell]], int]:
    """The rows as the role sees them, and how many values were shown as suppressed."""
    if role is not Role.SALES:
        return [list(row) for row in rows], 0
    shown: list[list[Cell]] = []
    suppressed = 0
    for row in rows:
        cells: list[Cell] = []
        for value in row:
            if value is None:
                cells.append(SUPPRESSED_TEXT)
                suppressed += 1
            else:
                cells.append(value)
        shown.append(cells)
    return shown, suppressed
