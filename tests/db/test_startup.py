"""The server checks every database login before it serves (POLICY.md section 6).

With a wrong password for any login role, the server must refuse to start and say
which role failed, rather than start and then answer every call with "audit
unavailable" or "no database connection is free".
"""

from __future__ import annotations

import pytest
from pydantic import SecretStr

from mcp_server.config import DatabaseSettings
from mcp_server.policy.roles import DbRole
from mcp_server.server import StartupError, open_services

LOGINS = [
    DbRole.SALES,
    DbRole.SUPERVISOR,
    DbRole.ANALYST,
    DbRole.AUDIT_WRITER,
    DbRole.POLICY_READER,
]


@pytest.mark.parametrize("role", LOGINS, ids=[role.value for role in LOGINS])
def test_the_server_will_not_start_when_a_login_fails(
    db_settings: DatabaseSettings, monkeypatch: pytest.MonkeyPatch, role: DbRole
) -> None:
    monkeypatch.setattr("mcp_server.server.LOGIN_TIMEOUT_S", 1.0, raising=False)
    wrong = db_settings.model_copy(update={f"{role.value}_password": SecretStr("not-the-password")})
    with pytest.raises(StartupError, match=role.value):
        open_services(wrong).close()


def test_the_server_starts_when_every_login_works(db_settings: DatabaseSettings) -> None:
    open_services(db_settings).close()
