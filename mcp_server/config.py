"""Settings read from the environment, and from .env in development.

The MCP server reads only `DatabaseSettings`: the address and the passwords of the
login roles it uses. The agent API reads only `QuestionLogSettings`: the address and its
question writer's password, so neither process holds the other's credentials (review 3).
The superuser's credentials live in `AdminSettings`, which only the tests and build-time
checks load, so no service process holds them.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / ".env"
MIN_KEY_BYTES = 16


class _Base(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ENV_FILE, env_file_encoding="utf-8", extra="ignore", frozen=True
    )

    db_host: str = "127.0.0.1"
    db_port: int = 5432
    db_name: str = "claimlens"
    db_sslmode: str = "prefer"


class DatabaseSettings(_Base):
    """Where the database is, and the passwords of the MCP server's login roles."""

    cl_sales_password: SecretStr | None = None
    cl_supervisor_password: SecretStr | None = None
    cl_analyst_password: SecretStr | None = None
    cl_audit_writer_password: SecretStr | None = None
    cl_policy_reader_password: SecretStr | None = None


class QuestionLogSettings(_Base):
    """Where the database is, and the agent API's one credential: the question writer's
    password (POLICY.md section 9)."""

    cl_question_writer_password: SecretStr | None = None


class FingerprintSettings(_Base):
    """The key of the identifier fingerprints (POLICY.md section 8), which the build and
    the server share; scripts/init_env.py writes it as hex."""

    cl_fingerprint_key: SecretStr

    def fingerprint_key(self) -> bytes:
        try:
            key = bytes.fromhex(self.cl_fingerprint_key.get_secret_value())
        except ValueError:
            raise ValueError("CL_FINGERPRINT_KEY must be hexadecimal") from None
        if len(key) < MIN_KEY_BYTES:
            raise ValueError(f"CL_FINGERPRINT_KEY must hold at least {MIN_KEY_BYTES} bytes")
        return key


class ServerSettings(_Base):
    """The MCP server's address and its token issuer (POLICY.md section 10). The defaults
    are the local development issuer of scripts/dev_token.py. `CL_AUTH_MODE=cognito`
    switches to Amazon Cognito (Phase 7): its access tokens name the app client
    (`CL_CLIENT_ID`) instead of an audience, and its key set comes in `CL_JWKS_JSON`,
    read once at deploy time, so no service fetches keys while it runs. The required
    scope defaults to the mode's own (`mcp_server.policy.auth`)."""

    cl_mcp_resource_url: str = "http://127.0.0.1:8000/mcp"
    cl_issuer_url: str = "http://dev-issuer.localhost"
    cl_jwks_path: Path = ROOT / ".dev" / "jwks.json"
    cl_role_claim: str = "claimlens_role"
    cl_auth_mode: Literal["local", "cognito"] = "local"
    cl_client_id: str | None = None
    cl_required_scope: str | None = None
    cl_jwks_json: str | None = None
    # Addresses and ranges whose X-Forwarded-For is trusted (mcp_server.policy.forwarded):
    # the VPC's range in the deployed stack, none locally. The agent reads it too.
    cl_trusted_proxies: str = ""
    cl_mcp_host: str = "127.0.0.1"
    cl_mcp_port: int = 8000


class AdminSettings(_Base):
    """The database superuser. For tests and build-time checks only; never the server."""

    postgres_user: str
    postgres_password: SecretStr
