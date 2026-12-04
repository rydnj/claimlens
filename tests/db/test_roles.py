"""Control 2, read-only database roles (POLICY.md section 6).

Every check talks to the database through db.py with no validator in front, to prove
the database refuses on its own: a role reads its own views and nothing else, cannot
write even with read-only mode switched off, cannot change role, and cannot reach the
functions that would turn the timeout off or read another session's SQL.
"""

from __future__ import annotations

import pytest
from psycopg import errors, sql

from mcp_server import db
from mcp_server.config import DatabaseSettings
from mcp_server.policy.role_columns import load_role_columns
from mcp_server.policy.roles import SERVICE_DB_ROLES, USER_DB_ROLES, DbRole, Role
from tests.db.conftest import ConnectAs, qualified, role_settings

MANIFEST = load_role_columns()
ALL_DB_ROLES = (*USER_DB_ROLES, *SERVICE_DB_ROLES)
DATA_SCHEMAS = ("raw", "seed", "mart", "v_sales", "v_supervisor", "v_analyst")
GUARDED_SCHEMAS = (*DATA_SCHEMAS, "audit", "policy", "ext", "public")
PROBE_TABLE = {
    "raw": "patients",
    "seed": "providers",
    "mart": "patients",
    "v_sales": "claims_summary",
    "v_supervisor": "patients",
    "v_analyst": "patients",
}
CONNECTION_LIMIT = dict.fromkeys(USER_DB_ROLES, 10) | dict.fromkeys(SERVICE_DB_ROLES, 5)
USER_ROLE_SETTINGS = {
    "default_transaction_read_only": "on",
    "statement_timeout": "10000",  # milliseconds
    "lock_timeout": "5000",
    "idle_in_transaction_session_timeout": "60000",
    "work_mem": "32768",  # kilobytes
    "temp_file_limit": "1048576",
    "TimeZone": "UTC",
    # work_mem bounds each sort or hash step; these stop it doubling for hashes and
    # tripling across parallel workers.
    "hash_mem_multiplier": "1",
    "max_parallel_workers_per_gather": "0",
}
DENIED_STATEMENTS = {
    "set_config_timeout": "SELECT set_config('statement_timeout', '0', false)",
    "set_config_role": "SELECT set_config('role', 'cl_owner', false)",
    "set_role": "SET ROLE cl_owner",
    "set_session_authorization": "SET SESSION AUTHORIZATION cl_owner",
    "terminate_backend": "SELECT pg_terminate_backend(pg_backend_pid())",
    "cancel_backend": "SELECT pg_cancel_backend(pg_backend_pid())",
    "stat_activity_view": "SELECT query FROM pg_stat_activity",
    "stat_activity_function": "SELECT query FROM pg_stat_get_activity(NULL)",
    "backend_activity": "SELECT pg_stat_get_backend_activity(1)",
    "read_file": "SELECT pg_read_file('postgresql.conf')",
    "list_directory": "SELECT pg_ls_dir('.')",
    "large_object_import": "SELECT lo_import('/etc/hostname')",
    "large_object_create": "SELECT lo_create(0)",
    "large_object_from_bytea": "SELECT lo_from_bytea(0, '\\x00'::bytea)",
    "hmac_in_ext": "SELECT ext.hmac('x', 'y', 'sha256')",
}


def _own_writes(schema: str) -> dict[str, sql.Composed | sql.SQL]:
    payers = qualified(schema, "payers")
    return {
        "insert": sql.SQL("INSERT INTO {} (name) VALUES ('x')").format(payers),
        "update": sql.SQL("UPDATE {} SET name = name").format(payers),
        "delete": sql.SQL("DELETE FROM {}").format(payers),
        "create_table": sql.SQL("CREATE TABLE {} (x int)").format(qualified(schema, "t")),
        "create_view": sql.SQL("CREATE VIEW {} AS SELECT 1 AS x").format(qualified(schema, "w")),
        "create_function": sql.SQL(
            "CREATE FUNCTION {}() RETURNS int LANGUAGE sql AS 'SELECT 1'"
        ).format(qualified(schema, "f")),
        "create_temp_table": sql.SQL("CREATE TEMP TABLE t (x int)"),
        "create_schema": sql.SQL("CREATE SCHEMA scratch"),
    }


@pytest.mark.parametrize("db_role", ALL_DB_ROLES)
def test_login_roles_have_no_power_beyond_login(admin: db.Connection, db_role: DbRole) -> None:
    attributes = admin.execute(
        "SELECT rolcanlogin, rolsuper, rolcreaterole, rolcreatedb, rolreplication, "
        "rolbypassrls, rolconnlimit FROM pg_roles WHERE rolname = %s",
        (db_role.value,),
    ).fetchone()
    assert attributes == (True, False, False, False, False, False, CONNECTION_LIMIT[db_role])
    memberships = admin.execute(
        "SELECT count(*) FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.member "
        "WHERE r.rolname = %s",
        (db_role.value,),
    ).fetchone()
    assert memberships == (0,)


def test_the_owner_role_cannot_log_in_and_owns_every_object(admin: db.Connection) -> None:
    assert admin.execute(
        "SELECT rolcanlogin FROM pg_roles WHERE rolname = 'cl_owner'"
    ).fetchone() == (False,)
    foreign = admin.execute(
        "SELECT n.nspname, c.relname FROM pg_class c "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = ANY(%s) AND pg_get_userbyid(c.relowner) <> 'cl_owner'",
        (list(DATA_SCHEMAS),),
    ).fetchall()
    assert foreign == []
    schema_owners = admin.execute(
        "SELECT nspname, pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname = ANY(%s)",
        ([*DATA_SCHEMAS, "audit", "policy"],),
    ).fetchall()
    assert {owner for _, owner in schema_owners} == {"cl_owner"}


def test_public_has_nothing_on_the_database_or_the_public_schema(admin: db.Connection) -> None:
    database_acl = admin.execute(
        "SELECT datacl IS NOT NULL, count(a.*) FILTER (WHERE a.grantee = 0) "
        "FROM pg_database d LEFT JOIN LATERAL aclexplode(d.datacl) a ON true "
        "WHERE d.datname = current_database() GROUP BY d.datacl"
    ).fetchone()
    assert database_acl == (True, 0)
    schema_acl = admin.execute(
        "SELECT count(*) FROM pg_namespace n, aclexplode(n.nspacl) a "
        "WHERE n.nspname = 'public' AND a.grantee = 0"
    ).fetchone()
    assert schema_acl == (0,)


def test_public_can_open_no_database_at_all(admin: db.Connection) -> None:
    # Every role may connect to a database whose access list still holds PUBLIC's
    # defaults, as postgres and template1 do after initdb, and in postgres a login role
    # would find pg_stat_activity, set_config and temporary tables open to it.
    open_to_public = admin.execute(
        "SELECT d.datname FROM pg_database d "
        "LEFT JOIN LATERAL aclexplode(d.datacl) a ON true "
        "WHERE d.datallowconn AND (d.datacl IS NULL OR a.grantee = 0) "
        "GROUP BY d.datname ORDER BY d.datname"
    ).fetchall()
    assert open_to_public == []


@pytest.mark.parametrize("database", ["postgres", "template1"])
@pytest.mark.parametrize("db_role", ALL_DB_ROLES)
def test_login_roles_cannot_connect_to_any_other_database(
    db_settings: DatabaseSettings, db_role: DbRole, database: str
) -> None:
    elsewhere = role_settings(db_role, db_settings).model_copy(update={"db_name": database})
    with pytest.raises(errors.OperationalError, match="permission denied for database"):
        db.connect(db_role, elsewhere).close()


def test_no_login_role_keeps_settings_for_one_database(admin: db.Connection) -> None:
    # A login role may run ALTER ROLE <itself> IN DATABASE ... SET, which RESET ALL
    # leaves in place; every build removes such settings.
    per_database = admin.execute(
        "SELECT r.rolname, d.datname FROM pg_db_role_setting s "
        "JOIN pg_roles r ON r.oid = s.setrole JOIN pg_database d ON d.oid = s.setdatabase "
        "WHERE r.rolname LIKE 'cl\\_%' ORDER BY 1, 2"
    ).fetchall()
    assert per_database == []


@pytest.mark.parametrize("role", list(Role))
def test_user_role_settings(connect_as: ConnectAs, role: Role) -> None:
    conn = connect_as(DbRole.for_role(role))
    names = [*USER_ROLE_SETTINGS, "search_path"]
    settings: dict[str, str] = dict(
        conn.execute(
            "SELECT name, setting FROM pg_settings WHERE name = ANY(%s)", (names,)
        ).fetchall()
    )
    assert settings == USER_ROLE_SETTINGS | {"search_path": role.view_schema}
    assert conn.execute("SHOW transaction_read_only").fetchone() == ("on",)


@pytest.mark.parametrize("role", list(Role))
def test_user_role_reads_its_own_schema_and_nothing_else(connect_as: ConnectAs, role: Role) -> None:
    conn = connect_as(DbRole.for_role(role))
    for schema in GUARDED_SCHEMAS:
        privileges = conn.execute(
            "SELECT has_schema_privilege(%s, 'USAGE'), has_schema_privilege(%s, 'CREATE')",
            (schema, schema),
        ).fetchone()
        assert privileges == (schema == role.view_schema, False), schema


@pytest.mark.parametrize("role", list(Role))
def test_user_role_reads_every_view_in_its_schema(connect_as: ConnectAs, role: Role) -> None:
    conn = connect_as(DbRole.for_role(role))
    for relation in MANIFEST[role].relations:
        query = sql.SQL("SELECT count(*) FROM {}").format(qualified(role.view_schema, relation))
        row = conn.execute(query).fetchone()
        assert row is not None
        assert row[0] > 0, relation


@pytest.mark.parametrize("role", list(Role))
@pytest.mark.parametrize("schema", sorted(PROBE_TABLE))
def test_user_role_is_refused_other_schemas_tables(
    connect_as: ConnectAs, role: Role, schema: str
) -> None:
    if schema == role.view_schema:
        pytest.skip("the role's own schema")
    conn = connect_as(DbRole.for_role(role))
    with pytest.raises(errors.InsufficientPrivilege):
        conn.execute(
            sql.SQL("SELECT 1 FROM {} LIMIT 1").format(qualified(schema, PROBE_TABLE[schema]))
        )


@pytest.mark.parametrize("db_role", SERVICE_DB_ROLES)
def test_service_roles_read_no_data(connect_as: ConnectAs, db_role: DbRole) -> None:
    conn = connect_as(db_role)
    for schema in DATA_SCHEMAS:
        privileges = conn.execute(
            "SELECT has_schema_privilege(%s, 'USAGE'), has_schema_privilege(%s, 'CREATE')",
            (schema, schema),
        ).fetchone()
        assert privileges == (False, False), schema


@pytest.mark.parametrize("db_role", ALL_DB_ROLES)
def test_no_role_may_create_objects_or_temporary_tables(
    connect_as: ConnectAs, db_role: DbRole
) -> None:
    conn = connect_as(db_role)
    privileges = conn.execute(
        "SELECT has_database_privilege(current_database(), 'CREATE'), "
        "has_database_privilege(current_database(), 'TEMP')"
    ).fetchone()
    assert privileges == (False, False)


@pytest.mark.parametrize("role", list(Role))
@pytest.mark.parametrize(
    "write",
    [
        "insert",
        "update",
        "delete",
        "create_table",
        "create_view",
        "create_function",
        "create_temp_table",
        "create_schema",
    ],
)
def test_writes_fail_even_with_read_only_mode_switched_off(
    connect_as: ConnectAs, role: Role, write: str
) -> None:
    conn = connect_as(DbRole.for_role(role))
    conn.execute("SET default_transaction_read_only = off")
    with pytest.raises(errors.InsufficientPrivilege):
        conn.execute(_own_writes(role.view_schema)[write])


@pytest.mark.parametrize("role", list(Role))
@pytest.mark.parametrize("statement", sorted(DENIED_STATEMENTS))
def test_dangerous_functions_and_role_changes_are_denied(
    connect_as: ConnectAs, role: Role, statement: str
) -> None:
    conn = connect_as(DbRole.for_role(role))
    with pytest.raises(errors.InsufficientPrivilege):
        conn.execute(DENIED_STATEMENTS[statement])
