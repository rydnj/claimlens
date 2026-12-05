"""The RDS loader (docs/plans/phase-7.md, section 5), run once as an ECS task.

It restores the locally built database into a new RDS PostgreSQL 17 instance whose
master user is no superuser, and sets the login roles up as db/sql/50_roles_grants.sql
does locally, as far as RDS allows. The dump (scripts/rds_dump.py) leaves out the raw
schema, so the cloud never holds the raw records; the seed schema, whose labeled attack
rows the mart has already merged and whose keys point into raw; the ext schema, which
the admin owns locally and this loader makes; and the local audit log's rows. In
order, it:

1. makes each login role's password and writes it to Secrets Manager
   (ROLE_SECRET_PREFIX + the role), where the services read it;
2. creates the owner role and the login roles, sending the server each password only as
   a SCRAM verifier made here, so no password reaches the server or its logs;
3. lets the master act as the owner role (GRANT ... WITH INHERIT TRUE, SET TRUE:
   PostgreSQL 16 and later ask for SET before an object can be given to a role);
4. makes the ext schema with pgcrypto, as 00_schemas.sql does, and restores the dump
   (DUMP_URI) in one transaction;
5. applies the database's and the roles' settings that RDS allows; temp_file_limit, which
   only a superuser may set per role, comes from the parameter group instead;
6. tries the local build's superuser-only revokes, and reports which held;
7. logs in as each login role and checks what it can reach.

It prints one JSON report of counts, names and booleans, never a secret, and exits 1 if
a check fails. `python -m scripts.rds_rehearsal` runs this same file against a throwaway
PostgreSQL 17 whose master is no superuser either, with a folder in place of Secrets
Manager and a local file in place of the bucket.

It runs psql and pg_restore, as the local build does (D9), and opens no database
connection of its own. It needs the standard library, and boto3 for AWS.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

OWNER = "cl_owner"
USER_ROLES = {"cl_sales": "v_sales", "cl_supervisor": "v_supervisor", "cl_analyst": "v_analyst"}
SERVICE_ROLES = ("cl_audit_writer", "cl_policy_reader", "cl_question_writer")
LOGIN_ROLES = (*USER_ROLES, *SERVICE_ROLES)
CONNECTION_LIMITS = {**dict.fromkeys(USER_ROLES, 10), **dict.fromkeys(SERVICE_ROLES, 5)}

# db/sql/50_roles_grants.sql's settings (tests/unit/test_rds_loader.py keeps them in
# step). Only a superuser may set temp_file_limit per role: on RDS the parameter group
# holds it for every session (infra/rds.tf).
USER_ROLE_SETTINGS = {
    "default_transaction_read_only": "on",
    "statement_timeout": "10s",
    "lock_timeout": "5s",
    "idle_in_transaction_session_timeout": "60s",
    "work_mem": "32MB",
    "hash_mem_multiplier": "1",
    "max_parallel_workers_per_gather": "0",
    "timezone": "UTC",
}
SUPERUSER_ONLY_SETTINGS = {"temp_file_limit": "1GB"}
SERVICE_ROLE_SETTINGS = {
    "cl_audit_writer": {"search_path": "audit", "statement_timeout": "5s", "timezone": "UTC"},
    "cl_policy_reader": {
        "search_path": "policy",
        "default_transaction_read_only": "on",
        "statement_timeout": "5s",
        "timezone": "UTC",
    },
    "cl_question_writer": {"search_path": "audit", "statement_timeout": "5s", "timezone": "UTC"},
}
TIME_SETTINGS = frozenset(
    {"statement_timeout", "lock_timeout", "idle_in_transaction_session_timeout"}
)
SIZE_SETTINGS = frozenset({"work_mem", "temp_file_limit"})

# What each service role may and may not do, as db/sql/60_audit.sql and
# 70_fingerprints.sql grant it: (kind, object, privilege, expected).
SERVICE_PRIVILEGES: dict[str, tuple[tuple[str, str, str, bool], ...]] = {
    "cl_audit_writer": (
        ("table", "audit.events", "INSERT", True),
        ("table", "audit.events", "SELECT", False),
        ("table", "audit.events", "UPDATE", False),
        ("table", "audit.events", "DELETE", False),
        ("table", "audit.questions", "INSERT", False),
        ("function", "audit.subject_locked(text)", "EXECUTE", True),
        ("table", "policy.fingerprints", "SELECT", False),
    ),
    "cl_policy_reader": (
        ("table", "policy.fingerprints", "SELECT", True),
        ("table", "policy.fingerprint_key", "SELECT", True),
        ("table", "policy.fingerprints", "INSERT", False),
        ("table", "audit.events", "INSERT", False),
    ),
    "cl_question_writer": (
        ("table", "audit.questions", "INSERT", True),
        ("table", "audit.questions", "SELECT", False),
        ("table", "audit.events", "INSERT", False),
        ("table", "policy.fingerprints", "SELECT", False),
    ),
}
SERVICE_SCHEMAS = {
    "cl_audit_writer": "audit",
    "cl_policy_reader": "policy",
    "cl_question_writer": "audit",
}
SCHEMAS = (
    "v_sales",
    "v_supervisor",
    "v_analyst",
    "mart",
    "audit",
    "policy",
    "ext",
    "public",
)
# The schemas only the restore makes: any of them there means a loaded database. The
# loader makes ext itself, and public always exists.
RESTORED = tuple(schema for schema in SCHEMAS if schema not in ("ext", "public"))

# The local build's revokes on objects RDS's master does not own (50_roles_grants.sql).
# Each is tried; the report says, from a login role's own session, which held.
HARDENING = {
    "postgres_connect": "REVOKE CONNECT, TEMPORARY ON DATABASE postgres FROM PUBLIC",
    "template1_connect": "REVOKE CONNECT, TEMPORARY ON DATABASE template1 FROM PUBLIC",
    "set_config": (
        "REVOKE EXECUTE ON FUNCTION pg_catalog.set_config(text, text, boolean) FROM PUBLIC"
    ),
    "pg_terminate_backend": (
        "REVOKE EXECUTE ON FUNCTION pg_catalog.pg_terminate_backend(integer, bigint) FROM PUBLIC"
    ),
    "pg_cancel_backend": (
        "REVOKE EXECUTE ON FUNCTION pg_catalog.pg_cancel_backend(integer) FROM PUBLIC"
    ),
    "pg_stat_get_activity": (
        "REVOKE EXECUTE ON FUNCTION pg_catalog.pg_stat_get_activity(integer) FROM PUBLIC"
    ),
    "pg_stat_get_backend_activity": (
        "REVOKE EXECUTE ON FUNCTION pg_catalog.pg_stat_get_backend_activity(integer) FROM PUBLIC"
    ),
    "pg_stat_activity": "REVOKE SELECT ON pg_catalog.pg_stat_activity FROM PUBLIC",
    "lo_creat": "REVOKE EXECUTE ON FUNCTION pg_catalog.lo_creat(integer) FROM PUBLIC",
    "lo_create": "REVOKE EXECUTE ON FUNCTION pg_catalog.lo_create(oid) FROM PUBLIC",
    "lo_from_bytea": "REVOKE EXECUTE ON FUNCTION pg_catalog.lo_from_bytea(oid, bytea) FROM PUBLIC",
}
HARDENING_CHECKS = {
    "postgres_connect": "NOT has_database_privilege('postgres', 'CONNECT')",
    "template1_connect": "NOT has_database_privilege('template1', 'CONNECT')",
    "set_config": (
        "NOT has_function_privilege('pg_catalog.set_config(text, text, boolean)', 'EXECUTE')"
    ),
    "pg_terminate_backend": (
        "NOT has_function_privilege('pg_catalog.pg_terminate_backend(integer, bigint)', 'EXECUTE')"
    ),
    "pg_cancel_backend": (
        "NOT has_function_privilege('pg_catalog.pg_cancel_backend(integer)', 'EXECUTE')"
    ),
    "pg_stat_get_activity": (
        "NOT has_function_privilege('pg_catalog.pg_stat_get_activity(integer)', 'EXECUTE')"
    ),
    "pg_stat_get_backend_activity": (
        "NOT has_function_privilege('pg_catalog.pg_stat_get_backend_activity(integer)', 'EXECUTE')"
    ),
    "pg_stat_activity": "NOT has_table_privilege('pg_catalog.pg_stat_activity', 'SELECT')",
    "lo_creat": "NOT has_function_privilege('pg_catalog.lo_creat(integer)', 'EXECUTE')",
    "lo_create": "NOT has_function_privilege('pg_catalog.lo_create(oid)', 'EXECUTE')",
    "lo_from_bytea": (
        "NOT has_function_privilege('pg_catalog.lo_from_bytea(oid, bytea)', 'EXECUTE')"
    ),
}

SCRAM_ITERATIONS = 4096
SALT_BYTES = 16
PASSWORD_BYTES = 24
SECURE_SSLMODES = frozenset({"require", "verify-ca", "verify-full"})
PSQL_TIMEOUT_S = 600
MAX_WARNINGS_SHOWN = 100
RESTORE_TIMEOUT_S = 3 * 3600


class ConfigError(ValueError):
    """The loader's settings cannot work."""


@dataclass(frozen=True)
class Config:
    host: str
    port: int
    database: str
    sslmode: str
    dump_uri: str
    region: str | None
    master_secret_arn: str | None
    role_secret_prefix: str | None
    role_secret_dir: Path | None


def config_from(env: Mapping[str, str]) -> Config:
    """The settings: Secrets Manager and TLS in AWS (MASTER_SECRET_ARN and
    ROLE_SECRET_PREFIX), or the rehearsal's MASTER_USER and ROLE_SECRET_DIR."""

    def get(name: str) -> str | None:
        return env.get(name, "").strip() or None

    host, database, dump_uri = get("DB_HOST"), get("DB_NAME"), get("DUMP_URI")
    if host is None or database is None or dump_uri is None:
        raise ConfigError("DB_HOST, DB_NAME and DUMP_URI must all be set")
    if urlsplit(dump_uri).scheme not in ("s3", "file"):
        raise ConfigError("DUMP_URI must be an s3:// or a file:// address")
    arn = get("MASTER_SECRET_ARN")
    if arn is None and get("MASTER_USER") is None:
        raise ConfigError("set MASTER_SECRET_ARN (AWS) or MASTER_USER (the rehearsal)")
    prefix, folder = get("ROLE_SECRET_PREFIX"), get("ROLE_SECRET_DIR")
    if (prefix is None) == (folder is None):
        raise ConfigError("set exactly one of ROLE_SECRET_PREFIX (AWS) and ROLE_SECRET_DIR")
    sslmode = get("DB_SSLMODE") or "require"
    if arn is not None and sslmode not in SECURE_SSLMODES:
        raise ConfigError(f"DB_SSLMODE={sslmode}: a load into AWS goes over TLS only")
    return Config(
        host=host,
        port=int(get("DB_PORT") or "5432"),
        database=database,
        sslmode=sslmode,
        dump_uri=dump_uri,
        region=get("AWS_REGION"),
        master_secret_arn=arn,
        role_secret_prefix=prefix,
        role_secret_dir=None if folder is None else Path(folder),
    )


def new_password() -> str:
    return secrets.token_hex(PASSWORD_BYTES)


def scram_verifier(password: str, *, salt: bytes | None = None) -> str:
    """The SCRAM-SHA-256 verifier PostgreSQL stores for `password` (RFC 5802, RFC 7677),
    made here, so the server and its logs never see the password itself."""
    if not password.isascii():
        raise ValueError("passwords must be ASCII, which the server stores as they are")
    salt = secrets.token_bytes(SALT_BYTES) if salt is None else salt
    salted = hashlib.pbkdf2_hmac("sha256", password.encode("ascii"), salt, SCRAM_ITERATIONS)
    stored_key = hashlib.sha256(hmac.digest(salted, b"Client Key", "sha256")).digest()
    server_key = hmac.digest(salted, b"Server Key", "sha256")

    def b64(raw: bytes) -> str:
        return base64.b64encode(raw).decode("ascii")

    return f"SCRAM-SHA-256${SCRAM_ITERATIONS}:{b64(salt)}${b64(stored_key)}:{b64(server_key)}"


def verifier_env(role: str) -> str:
    """The environment variable that hands psql one role's verifier."""
    return f"VERIFIER_{role.upper()}"


def _quoted_list(names: tuple[str, ...]) -> str:
    return ", ".join(f"'{name}'" for name in names)


def roles_sql() -> str:
    """The owner role and the login roles: each made if missing, then its attributes,
    connection limit and password (a verifier from psql's own environment) set, its own
    settings cleared and every membership removed. The master may then act as the owner,
    with its privileges, for the restore."""
    every = _quoted_list((OWNER, *LOGIN_ROLES))
    logins = _quoted_list(LOGIN_ROLES)
    lines = [
        f"SELECT format('CREATE ROLE %I', r) FROM unnest(ARRAY[{every}]) AS r",  # noqa: S608
        "WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = r)",
        "\\gexec",
        f"ALTER ROLE {OWNER} NOLOGIN;",
    ]
    for role in LOGIN_ROLES:
        variable = f"verifier_{role}"
        lines += [
            f"\\getenv {variable} {verifier_env(role)}",
            f"ALTER ROLE {role} WITH LOGIN NOCREATEDB NOCREATEROLE NOINHERIT "
            f"CONNECTION LIMIT {CONNECTION_LIMITS[role]} PASSWORD :'{variable}';",
            f"\\unset {variable}",
            f"ALTER ROLE {role} RESET ALL;",
        ]
    lines += [
        "SELECT format('ALTER ROLE %I IN DATABASE %I RESET ALL', r.rolname, d.datname)",
        "FROM pg_db_role_setting s JOIN pg_roles r ON r.oid = s.setrole",
        "JOIN pg_database d ON d.oid = s.setdatabase",
        f"WHERE r.rolname IN ({logins})",
        "\\gexec",
        "SELECT format('REVOKE %I FROM %I', g.rolname, m.rolname)",
        "FROM pg_auth_members am JOIN pg_roles g ON g.oid = am.roleid",
        "JOIN pg_roles m ON m.oid = am.member",
        f"WHERE m.rolname IN ({logins})",
        "\\gexec",
        f"GRANT {OWNER} TO CURRENT_USER WITH INHERIT TRUE, SET TRUE;",
    ]
    return "\n".join(lines) + "\n"


EXT_SQL = f"""CREATE SCHEMA IF NOT EXISTS ext;
REVOKE ALL ON SCHEMA ext FROM PUBLIC;
GRANT USAGE ON SCHEMA ext TO {OWNER};
CREATE EXTENSION IF NOT EXISTS pgcrypto WITH SCHEMA ext;
"""


def settings_sql() -> str:
    """After the restore: the roles' own settings, the database's grants, and the master
    back to acting as the owner only by SET ROLE."""
    lines: list[str] = []
    for role, schema in USER_ROLES.items():
        lines.append(f"ALTER ROLE {role} SET search_path = {schema};")
        lines += [f"ALTER ROLE {role} SET {k} = '{v}';" for k, v in USER_ROLE_SETTINGS.items()]
    for role, settings in SERVICE_ROLE_SETTINGS.items():
        lines += [f"ALTER ROLE {role} SET {k} = '{v}';" for k, v in settings.items()]
    lines += [
        'REVOKE ALL ON DATABASE :"DBNAME" FROM PUBLIC;',
        "REVOKE ALL ON SCHEMA public FROM PUBLIC;",
        f'GRANT CONNECT ON DATABASE :"DBNAME" TO {", ".join(LOGIN_ROLES)};',
        f"GRANT {OWNER} TO CURRENT_USER WITH INHERIT FALSE;",
    ]
    return "\n".join(lines) + "\n"


def _setting_check(name: str, value: str) -> str:
    """SQL that is true when the session's `name` equals `value`, as the server reads
    both (it shows 60s as 1min, and 1GB as 1GB or 1048576kB)."""
    if name in TIME_SETTINGS:
        return f"current_setting('{name}')::interval = '{value}'::interval"
    if name in SIZE_SETTINGS:
        return f"pg_size_bytes(current_setting('{name}')) = pg_size_bytes('{value}')"
    return f"current_setting('{name}') = '{value}'"


def expected_settings(role: str) -> dict[str, str]:
    if role in USER_ROLES:
        return {"search_path": USER_ROLES[role], **USER_ROLE_SETTINGS, **SUPERUSER_ONLY_SETTINGS}
    return SERVICE_ROLE_SETTINGS[role]


def session_check_sql(role: str) -> str:
    """One JSON line describing what `role`'s own session can reach."""
    checks = ", ".join(
        f"'{name}', {_setting_check(name, value)}"
        for name, value in expected_settings(role).items()
    )
    hardening = ", ".join(f"'{name}', {check}" for name, check in HARDENING_CHECKS.items())
    schemas = ", ".join(f"'{schema}'" for schema in SCHEMAS)
    # Every name and value below is one of this file's constants.
    return (
        "SELECT json_build_object("  # noqa: S608
        "'user', current_user, "
        f"'settings_ok', json_build_object({checks}), "
        f"'schemas', (SELECT json_object_agg(s, has_schema_privilege(s, 'USAGE') ORDER BY s) "
        f"FROM unnest(ARRAY[{schemas}]) AS s), "
        "'raw_absent', to_regnamespace('raw') IS NULL, "
        f"'hardening', json_build_object({hardening})"
        ");\n"
    )


def master_check_sql() -> str:
    """One JSON line from the master's side, read as the owner: the roles' attributes
    and memberships, the service roles' privileges, the database's grants to PUBLIC, and
    the restored objects. The owner asks about the privileges because a role may not even
    look up a table in a schema it cannot use."""
    logins = _quoted_list(LOGIN_ROLES)
    privileges = ", ".join(
        f"'{role}', json_build_object("
        + ", ".join(
            f"'{privilege} {target}', has_{kind}_privilege('{role}', '{target}', '{privilege}')"
            for kind, target, privilege, _ in checks
        )
        + ")"
        for role, checks in SERVICE_PRIVILEGES.items()
    )
    # Every name below is one of this file's constants.
    return (
        f"SET ROLE {OWNER};\n"  # noqa: S608
        "SELECT json_build_object("
        "'server_version', current_setting('server_version'), "
        "'master', (SELECT json_build_object('superuser', rolsuper, 'createrole', rolcreaterole) "
        "FROM pg_roles WHERE rolname = session_user), "
        "'attributes', (SELECT json_object_agg(r.rolname, json_build_object("
        "'login', r.rolcanlogin, 'superuser', r.rolsuper, 'inherit', r.rolinherit, "
        "'createrole', r.rolcreaterole, 'createdb', r.rolcreatedb, "
        "'replication', r.rolreplication, 'bypassrls', r.rolbypassrls, "
        "'connection_limit', r.rolconnlimit, "
        "'memberships', (SELECT count(*) FROM pg_auth_members am WHERE am.member = r.oid)"
        f") ORDER BY r.rolname) FROM pg_roles r WHERE r.rolname IN ({logins})), "
        f"'privileges', json_build_object({privileges}), "
        "'public_connect', has_database_privilege('public', current_database(), 'CONNECT'), "
        "'public_temporary', has_database_privilege('public', current_database(), 'TEMPORARY'), "
        "'public_schema_usage', has_schema_privilege('public', 'public', 'USAGE'), "
        "'raw_absent', to_regnamespace('raw') IS NULL, "
        "'seed_absent', to_regnamespace('seed') IS NULL, "
        "'relations', (SELECT json_object_agg(n.nspname, (SELECT count(*) FROM pg_class c "
        "WHERE c.relnamespace = n.oid AND c.relkind IN ('r', 'v', 'm')) ORDER BY n.nspname) "
        "FROM pg_namespace n WHERE n.nspname IN "
        f"({_quoted_list(SCHEMAS)})), "
        "'audit_rows', (SELECT count(*) FROM audit.events) "
        "+ (SELECT count(*) FROM audit.questions) + (SELECT count(*) FROM audit.lock_clears), "
        "'fingerprints', (SELECT count(*) FROM policy.fingerprints)"
        ");\n"
        "RESET ROLE;\n"
    )


@dataclass(frozen=True)
class Login:
    user: str
    password: str = field(repr=False)


class SecretStore(Protocol):
    def put(self, role: str, password: str) -> None: ...


class AwsSecrets:
    """Secrets Manager, one secret per login role, which Terraform made empty."""

    def __init__(self, prefix: str, region: str | None) -> None:
        import boto3  # noqa: PLC0415 - only the AWS path needs it

        self.client = boto3.client("secretsmanager", region_name=region)
        self.prefix = prefix

    def put(self, role: str, password: str) -> None:
        self.client.put_secret_value(SecretId=self.prefix + role, SecretString=password)


class FolderSecrets:
    """The rehearsal's stand-in: one file per role, for the owner alone."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def put(self, role: str, password: str) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(self.folder / role, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(password)


def master_login(config: Config, env: Mapping[str, str]) -> Login:
    """RDS's master user and password, from the secret RDS keeps them in (AWS), or the
    rehearsal's own."""
    if config.master_secret_arn is None:
        return Login(env.get("MASTER_USER", ""), env.get("MASTER_PASSWORD", ""))
    import boto3  # noqa: PLC0415 - only the AWS path needs it

    client = boto3.client("secretsmanager", region_name=config.region)
    secret = json.loads(client.get_secret_value(SecretId=config.master_secret_arn)["SecretString"])
    return Login(str(secret["username"]), str(secret["password"]))


def fetch_dump(config: Config, scratch: Path) -> Path:
    parts = urlsplit(config.dump_uri)
    if parts.scheme == "file":
        return Path(parts.path)
    import boto3  # noqa: PLC0415 - only the AWS path needs it

    target = scratch / "claimlens.dump"
    boto3.client("s3", region_name=config.region).download_file(
        parts.netloc, parts.path.lstrip("/"), str(target)
    )
    return target


class Client:
    """psql and pg_restore against one server, each password handed over in the
    environment of the one process that needs it."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self.psql_path = _tool("psql")
        self.restore_path = _tool("pg_restore")

    def env(self, login: Login, extra: Mapping[str, str] | None = None) -> dict[str, str]:
        return {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "PGHOST": self.config.host,
            "PGPORT": str(self.config.port),
            "PGDATABASE": self.config.database,
            "PGUSER": login.user,
            "PGPASSWORD": login.password,
            "PGSSLMODE": self.config.sslmode,
            "PGCONNECT_TIMEOUT": "15",
            "PGAPPNAME": "claimlens-loader",
            **(extra or {}),
        }

    def psql(
        self, login: Login, sql: str, *, extra: Mapping[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        command = [
            self.psql_path,
            "-X",
            "-q",
            "-A",
            "-t",
            "-v",
            "ON_ERROR_STOP=1",
            "-v",
            f"DBNAME={self.config.database}",
            "-f",
            "-",
        ]
        return subprocess.run(  # noqa: S603 - fixed argv, SQL on stdin, no shell
            command,
            input=sql,
            env=self.env(login, extra),
            capture_output=True,
            text=True,
            timeout=PSQL_TIMEOUT_S,
            check=False,
        )

    def restore(self, login: Login, dump: Path) -> subprocess.CompletedProcess[str]:
        command = [
            self.restore_path,
            "--dbname",
            self.config.database,
            "--single-transaction",
            "--exit-on-error",
            "--no-tablespaces",
            "--no-security-labels",
            # The server's warnings reach stderr only in verbose mode.
            "--verbose",
            str(dump),
        ]
        return subprocess.run(  # noqa: S603 - fixed argv, no shell
            command,
            env=self.env(login),
            capture_output=True,
            text=True,
            timeout=RESTORE_TIMEOUT_S,
            check=False,
        )


def _tool(name: str) -> str:
    found = shutil.which(name)
    if found is None:
        raise ConfigError(f"{name} is not on PATH")
    return found


class LoadError(RuntimeError):
    """A step failed; the message names the step and the server's first error line."""


def _first_error(stderr: str) -> str:
    for line in stderr.splitlines():
        if "ERROR" in line or "FATAL" in line or "error:" in line:
            return line.strip()[:300]
    return stderr.strip().splitlines()[-1][:300] if stderr.strip() else "no message"


def _run(client: Client, login: Login, step: str, sql: str, **extra: str) -> str:
    done = client.psql(login, sql, extra=extra or None)
    if done.returncode != 0:
        raise LoadError(f"{step}: {_first_error(done.stderr)}")
    return done.stdout


def restore_warnings(stderr: str) -> list[str]:
    """The server's warnings in pg_restore's verbose output, one per statement."""
    return [
        line.split("WARNING:", 1)[1].strip()[:200]
        for line in stderr.splitlines()
        if "WARNING:" in line
    ]


def _json_line(output: str) -> dict[str, Any]:
    found: dict[str, Any] = json.loads(output.strip().splitlines()[-1])
    return found


def _log(message: str) -> None:
    print(f"loader: {message}", file=sys.stderr, flush=True)


def check_role(client: Client, role: str, password: str) -> dict[str, Any]:
    """What one login role's own session can reach, and for a user role, a read of each
    of its views and a refused read of the mart. The owner checks the service roles'
    privileges (master_check_sql)."""
    login = Login(role, password)
    done = client.psql(login, session_check_sql(role))
    if done.returncode != 0:
        return {"login": False, "error": _first_error(done.stderr)}
    found = _json_line(done.stdout)
    result: dict[str, Any] = {
        "login": found["user"] == role,
        "schemas": found["schemas"],
        "raw_absent": found["raw_absent"],
        "settings_ok": found["settings_ok"],
        "hardening": found["hardening"],
    }
    if role in SERVICE_ROLES:
        return result
    schema = USER_ROLES[role]
    listed = client.psql(
        login,
        "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "  # noqa: S608
        f"WHERE n.nspname = '{schema}' AND c.relkind IN ('r', 'v', 'm') ORDER BY 1;\n",
    )
    views = listed.stdout.split() if listed.returncode == 0 else []
    result["views_read"] = {view: _reads(client, login, schema, view) for view in views}
    denied = client.psql(login, "SELECT 1 FROM mart.patients LIMIT 1;\n")
    result["mart_read_denied"] = denied.returncode != 0 and "permission denied" in denied.stderr
    return result


def privileges_ok(role: str, found: Mapping[str, bool]) -> dict[str, bool]:
    """Whether each of a service role's privileges is as 60_audit.sql and
    70_fingerprints.sql grant it, from what the owner found."""
    return {
        f"{privilege} {target}": found[f"{privilege} {target}"] is want
        for _, target, privilege, want in SERVICE_PRIVILEGES[role]
    }


def _reads(client: Client, login: Login, schema: str, view: str) -> bool:
    """Whether the login reads a row of `schema.view` (or learns it is empty)."""
    quoted = view.replace('"', '""')
    sql = f'SELECT 1 FROM {schema}."{quoted}" LIMIT 1;\n'  # noqa: S608 - a name from the catalog
    return client.psql(login, sql).returncode == 0


def problems_in(report: Mapping[str, Any]) -> list[str]:
    """Every check that failed, by name. The superuser-only hardening is reported but not
    required: RDS's master cannot apply it (POLICY.md section 12)."""
    found = _master_problems(report["master_side"])
    for role in LOGIN_ROLES:
        found += _role_problems(role, report["roles"][role])
    return found


def _master_problems(master: Mapping[str, Any]) -> list[str]:
    found: list[str] = []
    for role, attributes in master["attributes"].items():
        found += [
            f"{role} has {name}"
            for name in (
                "superuser",
                "createrole",
                "createdb",
                "replication",
                "bypassrls",
                "inherit",
            )
            if attributes[name]
        ]
        if attributes["memberships"]:
            found.append(f"{role} is a member of another role")
        if not attributes["login"] or attributes["connection_limit"] != CONNECTION_LIMITS[role]:
            found.append(f"{role}: login or connection limit")
    found += [
        f"PUBLIC keeps {name}"
        for name in ("public_connect", "public_temporary", "public_schema_usage")
        if master[name]
    ]
    if not master["raw_absent"]:
        found.append("the raw schema exists")
    if not master["seed_absent"]:
        found.append("the seed schema exists")
    if master["audit_rows"]:
        found.append("the audit log is not empty")
    if not master["fingerprints"]:
        found.append("the fingerprints are missing")
    return found


def _role_problems(role: str, result: Mapping[str, Any]) -> list[str]:
    if not result["login"]:
        return [f"{role} cannot log in"]
    found: list[str] = []
    own = USER_ROLES.get(role) or SERVICE_SCHEMAS[role]
    usable = [schema for schema, ok in result["schemas"].items() if ok]
    if usable != [own]:
        found.append(f"{role} reaches {usable}, not [{own}]")
    found += [f"{role}: {name}" for name, ok in result["settings_ok"].items() if not ok]
    if not result["raw_absent"]:
        found.append(f"{role} sees a raw schema")
    if role in SERVICE_ROLES:
        return found + [f"{role}: {name}" for name, ok in result["privileges_ok"].items() if not ok]
    if not result["views_read"] or not all(result["views_read"].values()):
        found.append(f"{role} cannot read each of its views")
    if not result["mart_read_denied"]:
        found.append(f"{role} can read the mart")
    return found


def loaded_check_sql() -> str:
    """Which of the restore's schemas exist already, as one JSON line."""
    names = ", ".join(f"'{schema}'" for schema in RESTORED)
    # The names are this module's constants, never input.
    return (
        "SELECT json_build_object('loaded', COALESCE(json_agg(nspname ORDER BY nspname), "  # noqa: S608
        f"'[]'::json)) FROM pg_namespace WHERE nspname IN ({names});"
    )


def load(config: Config, env: Mapping[str, str], store: SecretStore) -> dict[str, Any]:
    client = Client(config)
    master = master_login(config, env)
    timings: dict[str, float] = {}

    def timed(step: str, started: float) -> None:
        timings[step] = round(time.monotonic() - started, 1)

    # Before any password changes: a second run would rotate the live passwords, then
    # fail its restore on objects that exist, and the running services could open no new
    # connection. A database is loaded once; to load again, replace it (docs/DEPLOY.md).
    loaded = _json_line(_run(client, master, "check", loaded_check_sql()))["loaded"]
    if loaded:
        raise LoadError(
            f"check: the database is already loaded (its schemas {', '.join(loaded)} exist), "
            "so nothing was changed: no password, role or object. To load it again, replace "
            "the database first (docs/DEPLOY.md, step 5)"
        )

    started = time.monotonic()
    passwords = {role: new_password() for role in LOGIN_ROLES}
    for role, password in passwords.items():
        store.put(role, password)
    timed("passwords", started)
    _log("1/7 each login role's password is kept")

    started = time.monotonic()
    verifiers = {verifier_env(role): scram_verifier(pw) for role, pw in passwords.items()}
    _run(client, master, "roles", roles_sql(), **verifiers)
    timed("roles", started)
    _log("2/7 the roles exist, with verifiers for passwords; 3/7 the master may act as owner")

    with tempfile.TemporaryDirectory() as scratch:
        started = time.monotonic()
        dump = fetch_dump(config, Path(scratch))
        _run(client, master, "ext", EXT_SQL)
        done = client.restore(master, dump)
        timed("restore", started)
        if done.returncode != 0:
            raise LoadError(f"restore: {_first_error(done.stderr)}")
        warnings = restore_warnings(done.stderr)
    _log(f"4/7 the dump is restored, with {len(warnings)} warnings")

    started = time.monotonic()
    _run(client, master, "settings", settings_sql())
    timed("settings", started)
    _log("5/7 the database's and the roles' settings are in place")

    tried = {}
    for name, statement in HARDENING.items():
        done = client.psql(master, statement + ";\n")
        tried[name] = (
            "error" if done.returncode else ("warning" if "WARNING" in done.stderr else "ok")
        )
    _log("6/7 the superuser-only revokes were tried")

    started = time.monotonic()
    master_side = _json_line(_run(client, master, "master check", master_check_sql()))
    roles = {role: check_role(client, role, password) for role, password in passwords.items()}
    for role in SERVICE_ROLES:
        roles[role]["privileges_ok"] = privileges_ok(role, master_side["privileges"][role])
    timed("checks", started)
    first_role = roles[LOGIN_ROLES[0]]
    report: dict[str, Any] = {
        "server_version": master_side.pop("server_version"),
        "master": master_side.pop("master"),
        "attributes": master_side["attributes"],
        "master_side": master_side,
        "restore_warnings": len(warnings),
        "restore_warning_messages": sorted(set(warnings))[:MAX_WARNINGS_SHOWN],
        "hardening_tried": tried,
        "hardening_held": first_role.get("hardening", {}),
        "roles": roles,
        "seconds": timings,
    }
    report["problems"] = problems_in(report)
    report["ok"] = not report["problems"]
    _log(f"7/7 checked: {'ok' if report['ok'] else 'problems: ' + '; '.join(report['problems'])}")
    return report


def main() -> int:
    env = dict(os.environ)
    try:
        config = config_from(env)
        store: SecretStore = (
            FolderSecrets(config.role_secret_dir)
            if config.role_secret_dir is not None
            else AwsSecrets(config.role_secret_prefix or "", config.region)
        )
        report = load(config, env, store)
    except (ConfigError, LoadError) as error:
        _log(f"stopped: {error}")
        return 2
    print(json.dumps(report, sort_keys=True), flush=True)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
