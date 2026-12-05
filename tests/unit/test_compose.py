"""The containers (docker-compose.yml).

The database keeps only the secrets initdb needs, and its memory is capped so one heavy
query cannot take the whole machine with it (POLICY.md section 6). Langfuse, which holds
the traces (Phase 6), is reachable from this machine alone, never shares the claims
database, sends nothing to its makers, and starts only with the secrets init_env made.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

COMPOSE = Path(__file__).resolve().parents[2] / "docker-compose.yml"


LANGFUSE = (
    "langfuse-web",
    "langfuse-worker",
    "langfuse-db",
    "langfuse-clickhouse",
    "langfuse-redis",
    "langfuse-minio",
)
SECRET_WORDS = ("PASSWORD", "SECRET", "SALT", "ENCRYPTION_KEY", "REDIS_AUTH", "DATABASE_URL")


def services() -> dict[str, Any]:
    found: dict[str, Any] = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]
    return found


def postgres() -> dict[str, Any]:
    service: dict[str, Any] = services()["postgres"]
    return service


def test_the_database_container_holds_only_what_initdb_reads() -> None:
    # The role passwords and the surrogate key reach only the build step that reads each
    # one (datagen/load.py); the fingerprint key never reaches the database at all.
    assert set(postgres()["environment"]) == {"POSTGRES_DB", "POSTGRES_USER", "POSTGRES_PASSWORD"}


def test_the_database_container_has_a_memory_limit() -> None:
    assert postgres().get("mem_limit")


def test_every_image_is_pinned_by_digest() -> None:
    for name, service in services().items():
        assert "@sha256:" in service["image"], name


def test_langfuse_runs_beside_the_claims_database() -> None:
    assert set(LANGFUSE) <= set(services())


def test_only_the_langfuse_ui_is_published_and_only_to_this_machine() -> None:
    published = {name for name in LANGFUSE if services()[name].get("ports")}
    assert published == {"langfuse-web"}
    for name, service in services().items():
        for port in service.get("ports", []):
            assert str(port).startswith("127.0.0.1:"), name


def test_langfuse_starts_only_with_secrets_from_env_and_never_a_weak_default() -> None:
    # The official compose file defaults these to placeholders such as "mysecret"; here
    # each one must come from .env (init_env.py), and compose refuses to start without it.
    checked = 0
    for name in LANGFUSE:
        environment = services()[name].get("environment", {})
        for key, value in environment.items():
            if any(word in key for word in SECRET_WORDS):
                assert "${" in str(value), f"{name}: {key}"
                assert ":?" in str(value), f"{name}: {key}"
                assert ":-" not in str(value), f"{name}: {key}"
                checked += 1
    assert checked >= 10
    command = " ".join(services()["langfuse-redis"]["command"])
    assert "--requirepass ${LANGFUSE_REDIS_PASSWORD:?" in command


def test_langfuse_sends_nothing_to_its_makers() -> None:
    for name in ("langfuse-web", "langfuse-worker"):
        assert str(services()[name]["environment"]["TELEMETRY_ENABLED"]).lower() == "false"


def test_langfuse_never_touches_the_claims_database() -> None:
    for name in ("langfuse-web", "langfuse-worker"):
        service = services()[name]
        assert "@langfuse-db:5432/" in service["environment"]["DATABASE_URL"]
        assert "postgres" not in service.get("depends_on", {})


def test_clickhouse_has_a_memory_limit() -> None:
    assert services()["langfuse-clickhouse"].get("mem_limit")
