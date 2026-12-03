"""Shared pytest configuration.

Tests are marked by directory, so `pytest -m unit` selects the fast,
database-free suite that the post-edit hook runs.
"""

from __future__ import annotations

import pytest

_DIR_MARKERS: dict[str, pytest.MarkDecorator] = {
    "unit": pytest.mark.unit,
    "db": pytest.mark.db,
    "integration": pytest.mark.integration,
}


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    for item in items:
        for directory, marker in _DIR_MARKERS.items():
            if directory in item.path.parts:
                item.add_marker(marker)
