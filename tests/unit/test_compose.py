"""The containers (docker-compose.yml).

The database keeps only the secrets initdb needs, and its memory is capped so one heavy
query cannot take the whole machine with it (POLICY.md section 6). Langfuse, which holds
the traces (Phase 6), is reachable from this machine alone, never shares the claims
database, sends nothing to its makers, and starts only with the secrets init_env made.
The app's containers (Phase 7) each hold only their own secrets, run locked down, and
only the web app is published.
"""

from __future__ import annotations

import re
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


def dockerfile_bases(dockerfile: Path) -> list[str]:
    """Every image a Dockerfile builds on, outside its own stages: each FROM's and each
    COPY --from's, with the ARG defaults declared before the first FROM filled in."""
    defaults: dict[str, str] = {}
    stages: set[str] = set()
    bases: list[str] = []
    for line in dockerfile.read_text(encoding="utf-8").splitlines():
        words = line.split()
        if not words or words[0].startswith("#"):
            continue
        if words[0] == "ARG" and not stages and "=" in words[1]:
            name, _, value = words[1].partition("=")
            defaults[name] = value
        elif words[0] == "FROM":
            ref = re.sub(r"\$\{?(\w+)\}?", lambda m: defaults.get(m[1], m[0]), words[1])
            if ref not in stages:
                bases.append(ref)
            if len(words) >= 4 and words[2].upper() == "AS":
                stages.add(words[3])
        elif words[0] == "COPY":
            for word in words[1:]:
                source = word.removeprefix("--from=")
                if word.startswith("--from=") and source not in stages:
                    bases.append(source)
    return bases


def test_every_image_is_pinned_by_digest_or_built_here_on_pinned_bases() -> None:
    # A tag can be moved to other code, and a digest cannot. An image built here is as
    # pinned as the bases its Dockerfile names (Phase 7).
    root = COMPOSE.parent
    for name, service in services().items():
        build = service.get("build")
        if build is None:
            assert "@sha256:" in service["image"], name
            continue
        dockerfile = root / build["context"] / build.get("dockerfile", "Dockerfile")
        bases = dockerfile_bases(dockerfile)
        assert bases, name
        for base in bases:
            assert "@sha256:" in base, f"{name}: {base}"


APP = ("dev-issuer", "mcp", "agent", "web")


def environment(name: str) -> dict[str, str]:
    found: dict[str, str] = services()[name].get("environment", {})
    return found


def test_the_app_runs_beside_the_database_and_only_the_web_app_is_published() -> None:
    # The dev issuer mints a token for any role, so only Compose's network reaches it;
    # the MCP server and the agent are reached through the web app alone (Phase 7).
    assert set(APP) <= set(services())
    published = {name for name in APP if services()[name].get("ports")}
    assert published == {"web"}
    assert services()["web"]["ports"] == ["127.0.0.1:3001:3000"]


def test_the_mcp_server_holds_the_login_roles_passwords_and_never_the_superusers() -> None:
    # D43: the server logs in as the login roles only. The question log is the agent's.
    passwords = {key for key in environment("mcp") if "PASSWORD" in key}
    assert passwords == {
        "CL_SALES_PASSWORD",
        "CL_SUPERVISOR_PASSWORD",
        "CL_ANALYST_PASSWORD",
        "CL_AUDIT_WRITER_PASSWORD",
        "CL_POLICY_READER_PASSWORD",
    }
    assert "CL_SURROGATE_KEY" not in environment("mcp")
    assert "OPENAI_API_KEY" not in environment("mcp")


def test_the_agent_holds_the_question_writers_password_and_no_other() -> None:
    passwords = {key for key in environment("agent") if "PASSWORD" in key}
    assert passwords == {"CL_QUESTION_WRITER_PASSWORD"}
    for key in ("CL_FINGERPRINT_KEY", "CL_SURROGATE_KEY", "SESSION_SECRET"):
        assert key not in environment("agent"), key


def test_the_web_app_and_the_dev_issuer_hold_no_database_secret() -> None:
    for name in ("web", "dev-issuer"):
        for key in environment(name):
            assert "PASSWORD" not in key, f"{name}: {key}"
            assert not key.endswith("_KEY"), f"{name}: {key}"


def test_the_apps_secrets_come_from_env_and_never_a_weak_default() -> None:
    # Each comes from .env (init_env.py), and compose refuses to start without it. The
    # OpenAI key alone may be missing: init_env never writes it, and without it the
    # agent refuses to start rather than answer.
    for name in APP:
        for key, value in environment(name).items():
            if key == "OPENAI_API_KEY":
                assert value == "${OPENAI_API_KEY:-}"
            elif any(word in key for word in SECRET_WORDS) or key.endswith("_KEY"):
                assert str(value).startswith("${"), f"{name}: {key}"
                assert ":?" in str(value), f"{name}: {key}"


def test_the_apps_containers_are_locked_down() -> None:
    for name in APP:
        service = services()[name]
        assert service.get("read_only") is True, name
        assert service.get("cap_drop") == ["ALL"], name
        assert "no-new-privileges:true" in service.get("security_opt", []), name
        assert service.get("mem_limit"), name


def test_the_dev_issuers_key_stays_in_its_own_container() -> None:
    # The other services get the public key set alone, read-only.
    for name, service in services().items():
        mounts = [str(volume) for volume in service.get("volumes", [])]
        holds_key = any(mount.startswith("dev_issuer_key:") for mount in mounts)
        assert holds_key == (name == "dev-issuer"), name
        if name in ("mcp", "agent"):
            assert "dev_jwks:/jwks:ro" in mounts, name


def test_the_agent_counts_in_the_wallets_one_ledger() -> None:
    # Every spending process shares the ledger (agent/llm/ledger.py); a missing ledger
    # is an error, never an empty folder Docker would make in its place.
    (ledger,) = [
        volume
        for volume in services()["agent"]["volumes"]
        if isinstance(volume, dict) and volume.get("target") == "/ledger/llm_spend.jsonl"
    ]
    assert ledger["source"] == "./.dev/llm_spend.jsonl"
    assert ledger["bind"]["create_host_path"] is False
    assert environment("agent")["CL_LLM_LEDGER_PATH"] == "/ledger/llm_spend.jsonl"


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
