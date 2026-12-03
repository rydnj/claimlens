"""The database container (docker-compose.yml): it keeps only the secrets initdb needs,
and its memory is capped so one heavy query cannot take the whole machine with it
(POLICY.md section 6)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

COMPOSE = Path(__file__).resolve().parents[2] / "docker-compose.yml"


def postgres() -> dict[str, Any]:
    service: dict[str, Any] = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"][
        "postgres"
    ]
    return service


def test_the_database_container_holds_only_what_initdb_reads() -> None:
    # The role passwords and the surrogate key reach only the build step that reads each
    # one (datagen/load.py); the fingerprint key never reaches the database at all.
    assert set(postgres()["environment"]) == {"POSTGRES_DB", "POSTGRES_USER", "POSTGRES_PASSWORD"}


def test_the_database_container_has_a_memory_limit() -> None:
    assert postgres().get("mem_limit")
