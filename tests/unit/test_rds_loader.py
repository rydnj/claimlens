"""The RDS loader (db/rds/load.py; docs/plans/phase-7.md, section 5).

RDS makes no one superuser, so the loader restores the locally built database as a
master that is not one, and sets the login roles up as db/sql/50_roles_grants.sql does,
as far as RDS allows. These tests keep the two in step, check that a password reaches
the server only as a SCRAM verifier, and read the local rehearsal's record: each login
reaches its own schema and nothing else, and the dump holds neither the raw records nor
the local audit log's rows.
"""

from __future__ import annotations

import base64
import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
ROLES_SQL = ROOT / "db" / "sql" / "50_roles_grants.sql"
REHEARSAL = ROOT / "results" / "deploy" / "rds_rehearsal.json"
DUMP_RECORD = ROOT / "results" / "deploy" / "rds_dump.json"


def load_module() -> ModuleType:
    """db/rds/load.py, which runs in its own image and is no package of this project."""
    spec = importlib.util.spec_from_file_location("rds_load", ROOT / "db" / "rds" / "load.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up there
    spec.loader.exec_module(module)
    return module


loader = load_module()

# PostgreSQL's own verifier for this test-only password, made by CREATE ROLE in a rolled
# back transaction on the local server (2026-12-05).
VECTOR_PASSWORD = "claimlens-test-only-password"
VECTOR_SALT = "+LcR5rh5hKZ1kJSQ2fwfKg=="
VECTOR = (
    "SCRAM-SHA-256$4096:+LcR5rh5hKZ1kJSQ2fwfKg==$Y1tY3gdGqfnbTFd6tiPNegDCuRFGajNDQQ6aMH573l8="
    ":1WPAPDUHn6zu8SF8Mme7LID19U+K9IA5Pi/yabyIZzg="
)


def test_a_password_reaches_the_server_only_as_postgresqls_own_scram_verifier() -> None:
    salt = base64.b64decode(VECTOR_SALT)
    assert loader.scram_verifier(VECTOR_PASSWORD, salt=salt) == VECTOR


def test_each_verifier_has_a_fresh_salt() -> None:
    first, second = (loader.scram_verifier("same-password") for _ in range(2))
    assert first != second
    assert first.startswith("SCRAM-SHA-256$4096:")


def test_a_password_outside_ascii_is_refused() -> None:
    # The server would normalize it first (SASLprep), and the verifier would not match.
    with pytest.raises(ValueError, match="ASCII"):
        loader.scram_verifier("pässword")


def test_passwords_are_long_random_hex() -> None:
    made = {loader.new_password() for _ in range(5)}
    assert len(made) == 5
    assert all(re.fullmatch(r"[0-9a-f]{48}", password) for password in made)


def test_the_roles_sql_carries_each_verifier_by_variable_alone() -> None:
    sql = loader.roles_sql()
    for role in loader.LOGIN_ROLES:
        assert f"\\getenv verifier_{role} {loader.verifier_env(role)}" in sql
        assert f"PASSWORD :'verifier_{role}'" in sql
        assert f"\\unset verifier_{role}" in sql
    assert "SCRAM-SHA-256$" not in sql
    # A master that is no superuser may not name these; a new role lacks them, and the
    # loader's own checks confirm it.
    for attribute in (" SUPERUSER", "REPLICATION", "BYPASSRLS"):
        assert attribute not in sql


def roles_sql_text() -> str:
    return ROLES_SQL.read_text(encoding="utf-8")


def test_the_login_roles_are_the_local_builds() -> None:
    listed = re.search(r"unnest\(ARRAY\[(.*?)\]\) AS r", roles_sql_text(), re.DOTALL)
    assert listed is not None
    assert tuple(re.findall(r"'(cl_\w+)'", listed[1])) == loader.LOGIN_ROLES


def test_the_user_roles_settings_are_the_local_builds() -> None:
    text = roles_sql_text()
    values = re.search(r"CROSS JOIN \(VALUES(.*?)\) AS s\(name, value\)", text, re.DOTALL)
    assert values is not None
    local = dict(re.findall(r"\('(\w+)', '([^']*)'\)", values[1]))
    assert local == {**loader.USER_ROLE_SETTINGS, **loader.SUPERUSER_ONLY_SETTINGS}
    for role, schema in loader.USER_ROLES.items():
        assert f"ALTER ROLE {role} SET search_path = {schema};" in text


def test_the_service_roles_settings_are_the_local_builds() -> None:
    text = roles_sql_text()
    for role in loader.SERVICE_ROLES:
        found = re.findall(rf"ALTER ROLE {role} SET (\w+) = ([^;]+);", text)
        assert loader.SERVICE_ROLE_SETTINGS[role] == {k: v.strip("'") for k, v in found}, role


def test_the_connection_limits_are_the_local_builds() -> None:
    limits = re.search(r"CASE WHEN r IN \((.*?)\) THEN (\d+)\s+ELSE (\d+) END", roles_sql_text())
    assert limits is not None
    users = set(re.findall(r"'(cl_\w+)'", limits[1]))
    assert users == set(loader.USER_ROLES)
    for role in loader.LOGIN_ROLES:
        expected = int(limits[2]) if role in users else int(limits[3])
        assert loader.CONNECTION_LIMITS[role] == expected, role


def test_the_hardening_tried_is_the_local_builds_superuser_only_part() -> None:
    local = re.findall(
        r"^(REVOKE (?:EXECUTE ON FUNCTION pg_catalog\.|SELECT ON pg_catalog\."
        r"|CONNECT, TEMPORARY ON DATABASE (?:postgres|template1) ).*?);",
        roles_sql_text(),
        re.MULTILINE,
    )
    assert sorted(local) == sorted(loader.HARDENING.values())
    assert set(loader.HARDENING) == set(loader.HARDENING_CHECKS)


AWS = {
    "DB_HOST": "claimlens.abc.us-east-1.rds.amazonaws.com",
    "DB_NAME": "claimlens",
    "DUMP_URI": "s3://claimlens-dump/claimlens.dump",
    "AWS_REGION": "us-east-1",
    "MASTER_SECRET_ARN": "arn:aws:secretsmanager:us-east-1:111111111111:secret:rds-master",
    "ROLE_SECRET_PREFIX": "claimlens/db/",
}
REHEARSAL_ENV = {
    "DB_HOST": "db",
    "DB_NAME": "claimlens",
    "DB_SSLMODE": "disable",
    "DUMP_URI": "file:///dump/claimlens.dump",
    "MASTER_USER": "rds_master",
    "MASTER_PASSWORD": "test-only",
    "ROLE_SECRET_DIR": "/secrets",
}


def test_in_aws_the_loader_uses_secrets_manager_and_tls() -> None:
    config = loader.config_from(AWS)
    assert config.sslmode == "require"
    assert config.role_secret_prefix == "claimlens/db/"
    assert config.role_secret_dir is None


def test_a_cloud_load_never_goes_in_clear() -> None:
    with pytest.raises(loader.ConfigError, match="DB_SSLMODE"):
        loader.config_from({**AWS, "DB_SSLMODE": "disable"})


def test_the_rehearsal_uses_a_folder_and_a_local_file() -> None:
    config = loader.config_from(REHEARSAL_ENV)
    assert config.role_secret_dir == Path("/secrets")
    assert config.sslmode == "disable"


@pytest.mark.parametrize(
    "change",
    [
        {"MASTER_SECRET_ARN": ""},
        {"ROLE_SECRET_DIR": "/secrets"},
        {"ROLE_SECRET_PREFIX": ""},
        {"DUMP_URI": "https://example.com/claimlens.dump"},
        {"DB_HOST": ""},
    ],
)
def test_settings_that_cannot_work_are_refused(change: dict[str, str]) -> None:
    with pytest.raises(loader.ConfigError):
        loader.config_from({**AWS, **change})


def test_the_rehearsal_keeps_each_password_in_a_file_of_its_own(tmp_path: Path) -> None:
    loader.FolderSecrets(tmp_path).put("cl_sales", "a" * 48)
    path = tmp_path / "cl_sales"
    assert path.read_text(encoding="utf-8") == "a" * 48
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_a_loaded_database_is_refused_before_any_password_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A second run would rotate the live passwords, then fail its restore on objects that
    # exist, and the running services could open no new connection
    # (docs/reviews/phase-7-review.md, L6). So the loader looks first, and changes nothing.
    ran: list[str] = []
    kept: list[str] = []

    class LoadedServer:
        def __init__(self, config: Any) -> None:
            self.config = config

        def psql(self, login: Any, sql: str, extra: Any = None) -> subprocess.CompletedProcess[str]:
            ran.append(sql)
            found = json.dumps({"loaded": ["audit", "mart"]})
            return subprocess.CompletedProcess([], 0, found + "\n", "")

        def restore(self, login: Any, dump: Any) -> subprocess.CompletedProcess[str]:
            raise AssertionError("no restore on a loaded database")

    class Store:
        def put(self, role: str, password: str) -> None:
            kept.append(role)

    monkeypatch.setattr(loader, "Client", LoadedServer)
    monkeypatch.setattr(loader, "master_login", lambda config, env: loader.Login("m", "m"))
    with pytest.raises(loader.LoadError, match="already loaded"):
        loader.load(loader.config_from(REHEARSAL_ENV), REHEARSAL_ENV, Store())
    assert kept == []  # no password made or kept
    assert len(ran) == 1  # the one look: no role, setting or restore after it
    for schema in ("v_sales", "v_supervisor", "v_analyst", "mart", "audit", "policy"):
        assert f"'{schema}'" in ran[0]


def rehearsal() -> dict[str, Any]:
    found: dict[str, Any] = json.loads(REHEARSAL.read_text(encoding="utf-8"))
    return found


def test_the_rehearsal_restored_as_a_master_that_is_no_superuser() -> None:
    record = rehearsal()
    report = record["report"]
    assert report["master"]["superuser"] is False
    dump = json.loads(DUMP_RECORD.read_text(encoding="utf-8"))
    assert record["dump_sha256"] == dump["sha256"]
    # The restore's only warnings: the dump's revokes on pg_catalog's functions and on
    # pg_stat_activity, column by column too, which a master that is no superuser may not
    # make (POLICY.md section 12).
    revokes = {name for name in loader.HARDENING if not name.endswith("_connect")}
    messages = report["restore_warning_messages"]
    assert len(messages) == report["restore_warnings"]
    for message in messages:
        found = re.fullmatch(
            r'no privileges could be revoked for (?:column "\w+" of relation )?"(\w+)"', message
        )
        assert found is not None, message
        assert found[1] in revokes, message
    assert report["problems"] == []
    assert report["ok"] is True


def test_in_the_rehearsal_each_user_role_reaches_its_own_schema_and_nothing_else() -> None:
    roles = rehearsal()["report"]["roles"]
    for role, schema in loader.USER_ROLES.items():
        found = roles[role]
        assert found["login"] is True, role
        assert [name for name, usable in found["schemas"].items() if usable] == [schema], role
        assert found["raw_absent"] is True, role
        assert found["mart_read_denied"] is True, role
        assert found["views_read"], role
        assert all(found["views_read"].values()), role
        assert all(found["settings_ok"].values()), role


def test_in_the_rehearsal_each_service_role_holds_exactly_its_grants() -> None:
    roles = rehearsal()["report"]["roles"]
    for role in loader.SERVICE_ROLES:
        found = roles[role]
        assert found["login"] is True, role
        assert all(found["privileges_ok"].values()), role
        assert all(found["settings_ok"].values()), role


def test_in_the_rehearsal_no_login_role_can_do_more_than_log_in() -> None:
    for role, attributes in rehearsal()["report"]["attributes"].items():
        assert attributes["superuser"] is False, role
        assert attributes["createrole"] is False, role
        assert attributes["createdb"] is False, role
        assert attributes["replication"] is False, role
        assert attributes["bypassrls"] is False, role
        assert attributes["inherit"] is False, role
        assert attributes["memberships"] == 0, role


def test_the_dump_holds_neither_raw_nor_the_local_audit_logs_rows() -> None:
    record = json.loads(DUMP_RECORD.read_text(encoding="utf-8"))
    # seed's rows key on raw's; the mart has merged them already.
    for schema in ("raw", "seed", "ext"):
        assert schema not in record["entries_by_schema"], schema
    assert record["audit_data_entries"] == 0
    assert record["entries_by_schema"]["mart"] > 0
