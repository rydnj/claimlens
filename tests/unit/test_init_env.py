"""The .env generator (scripts/init_env.py) keeps the secrets it made unless asked to
rotate them, refuses values it did not make, such as the example file's placeholders,
and writes the file whole and for its owner alone (POLICY.md section 6)."""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from agent.config import AgentSettings
from datagen.load import FILE_SECRETS, BuildSecrets
from mcp_server.config import (
    ROOT,
    AdminSettings,
    DatabaseSettings,
    FingerprintSettings,
    QuestionLogSettings,
    ServerSettings,
)
from mcp_server.policy.roles import DbRole
from scripts.init_env import (
    ENV_PATH,
    OBSOLETE,
    SECRETS,
    STATIC,
    build_env,
    made_here,
    read_env,
    write_env,
)
from tests.unit.owner_only import current_user, mode, principals

HEX_48 = re.compile(r"^[0-9a-f]{48}$")
GENERATED = "0123456789abcdef" * 3  # the form the script generates
EXAMPLE = ENV_PATH.with_name(".env.example")


def test_fresh_env_has_every_key_with_hex_secrets() -> None:
    env = build_env({}, force=False)
    assert set(STATIC) | set(SECRETS) <= set(env)
    for key in SECRETS:
        assert made_here(key, env[key]), key
    assert HEX_48.match(env["CL_SALES_PASSWORD"])
    assert len({env[key] for key in SECRETS}) == len(SECRETS), "secrets must be distinct"


LANGFUSE_SECRETS = (
    "LANGFUSE_DB_PASSWORD",
    "LANGFUSE_CLICKHOUSE_PASSWORD",
    "LANGFUSE_MINIO_PASSWORD",
    "LANGFUSE_REDIS_PASSWORD",
    "LANGFUSE_NEXTAUTH_SECRET",
    "LANGFUSE_SALT",
    "LANGFUSE_ENCRYPTION_KEY",
    "LANGFUSE_INIT_USER_PASSWORD",
    "CL_LANGFUSE_PUBLIC_KEY",
    "CL_LANGFUSE_SECRET_KEY",
)


def test_langfuse_gets_its_own_secrets_in_the_forms_it_reads() -> None:
    env = build_env({}, force=False)
    assert set(LANGFUSE_SECRETS) <= set(SECRETS)
    # Langfuse reads a 256-bit encryption key as 64 hex digits, and API keys by prefix.
    assert re.fullmatch(r"[0-9a-f]{64}", env["LANGFUSE_ENCRYPTION_KEY"])
    assert re.fullmatch(r"pk-lf-[0-9a-f]{48}", env["CL_LANGFUSE_PUBLIC_KEY"])
    assert re.fullmatch(r"sk-lf-[0-9a-f]{48}", env["CL_LANGFUSE_SECRET_KEY"])


def test_langfuse_secrets_are_made_once_and_kept() -> None:
    first = build_env({}, force=False)
    again = build_env(first, force=False)
    for key in LANGFUSE_SECRETS:
        assert again[key] == first[key], key


def test_a_langfuse_key_the_script_did_not_make_is_refused() -> None:
    # The official compose file's examples use short keys such as "sk-lf-1234567890".
    with pytest.raises(ValueError, match="CL_LANGFUSE_SECRET_KEY") as refused:
        build_env({"CL_LANGFUSE_SECRET_KEY": "sk-lf-1234567890"}, force=False)
    assert "1234567890" not in str(refused.value)


def test_the_langfuse_login_is_an_address_on_this_machine_only() -> None:
    assert build_env({}, force=False)["LANGFUSE_INIT_USER_EMAIL"].endswith("@claimlens.localhost")


@pytest.mark.parametrize("role", list(DbRole), ids=str)
def test_every_login_role_has_a_password_the_build_and_the_services_read(role: DbRole) -> None:
    name = f"{role.value.upper()}_PASSWORD"
    assert name in SECRETS
    assert name in FILE_SECRETS["50_roles_grants.sql"]
    assert name.lower() in BuildSecrets.model_fields
    # The agent API reads only the question writer's; the MCP server, every other.
    reader = QuestionLogSettings if role is DbRole.QUESTION_WRITER else DatabaseSettings
    assert name.lower() in reader.model_fields


def test_fingerprint_and_surrogate_keys_are_separate_secrets() -> None:
    # The server holds the fingerprint key; only the build holds the surrogate key (D25).
    assert {"CL_FINGERPRINT_KEY", "CL_SURROGATE_KEY"} <= set(SECRETS)


def test_existing_secrets_are_kept_without_force() -> None:
    existing = {"CL_SALES_PASSWORD": GENERATED, "DB_PORT": "6543"}
    env = build_env(existing, force=False)
    assert env["CL_SALES_PASSWORD"] == GENERATED
    assert env["DB_PORT"] == "6543"


def test_force_rotates_secrets_but_keeps_settings() -> None:
    existing = {"CL_SALES_PASSWORD": GENERATED, "DB_PORT": "6543"}
    env = build_env(existing, force=True)
    assert env["CL_SALES_PASSWORD"] != GENERATED
    assert env["DB_PORT"] == "6543"


@pytest.mark.parametrize("value", ["change-me", "keep-me", "0123456789ABCDEF" * 3])
def test_a_secret_the_script_did_not_make_is_refused(value: str) -> None:
    # A copied .env.example keeps "change-me"; nothing else would catch it for the
    # superuser, whose password initdb keeps in the volume.
    with pytest.raises(ValueError, match="CL_SALES_PASSWORD") as refused:
        build_env({"CL_SALES_PASSWORD": value}, force=False)
    assert value not in str(refused.value)  # the value itself is never echoed


def test_an_empty_secret_is_generated() -> None:
    assert HEX_48.match(build_env({"CL_SALES_PASSWORD": ""}, force=False)["CL_SALES_PASSWORD"])


def test_force_replaces_a_secret_the_script_did_not_make() -> None:
    env = build_env({"POSTGRES_PASSWORD": "change-me"}, force=True)
    assert HEX_48.match(env["POSTGRES_PASSWORD"])


def test_settings_nothing_reads_any_more_are_dropped() -> None:
    assert "CLAIMLENS_REFERENCE_DATE" in OBSOLETE
    env = build_env({"CLAIMLENS_REFERENCE_DATE": "2026-12-01"}, force=False)
    assert not OBSOLETE & set(env)


def test_the_web_app_gets_a_session_secret_long_enough_for_its_cookie() -> None:
    # The web app seals its session cookie under a key derived from SESSION_SECRET, which
    # must hold 32 characters or more (web/; Phase 7). Compose passes it to the web.
    env = build_env({}, force=False)
    assert "SESSION_SECRET" in SECRETS
    assert len(env["SESSION_SECRET"]) >= 32


def test_the_example_file_documents_exactly_the_keys_the_script_writes() -> None:
    assert set(read_env(EXAMPLE)) == set(STATIC) | set(SECRETS)


# A commented "# KEY=default" line documents a setting the script leaves out.
OPTIONAL_LINE = re.compile(r"^# ([A-Z][A-Z0-9_]*)=(.*)$", re.MULTILINE)


def test_the_example_file_lists_every_other_setting_with_its_default() -> None:
    documented = dict(OPTIONAL_LINE.findall(EXAMPLE.read_text(encoding="utf-8")))
    defaults = {
        name.upper(): field.default
        for settings in (
            DatabaseSettings,
            FingerprintSettings,
            ServerSettings,
            AdminSettings,
            BuildSecrets,
            AgentSettings,
        )
        for name, field in settings.model_fields.items()
        if name.upper() not in set(STATIC) | set(SECRETS)
    }
    assert set(documented) == set(defaults)
    for key, default in defaults.items():
        # A path is written relative to the repository, which is where the default points;
        # a setting with no default (the OpenAI key) is shown empty.
        shown = default.relative_to(ROOT).as_posix() if isinstance(default, Path) else default
        assert documented[key] == ("" if shown is None else str(shown)), key


def test_the_env_file_is_written_for_its_owner_alone(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    write_env(path, {"DB_PORT": "5432", "CL_SALES_PASSWORD": GENERATED})
    assert read_env(path) == {"DB_PORT": "5432", "CL_SALES_PASSWORD": GENERATED}
    if os.name == "nt":
        assert principals(path) == {current_user()}
    else:
        assert mode(path) == 0o600


def test_read_env_ignores_comments_and_blank_lines(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    path.write_text("# comment\n\nA=1\nB = two\nnot-a-pair\n", encoding="utf-8")
    assert read_env(path) == {"A": "1", "B": "two"}
