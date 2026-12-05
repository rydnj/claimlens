"""The development issuer as a service (Phase 7): `python -m scripts.dev_issuer`.

Compose's web app logs in through it when it runs locally (AUTH_MODE=dev): POST /token
with `{"role": "sales"}` gives an access token for that role, minted as
scripts/dev_token.py mints one, which the MCP server and the agent verify exactly as
they verify the command line's. It runs in Compose only, on Compose's own network:
never published to the host and never deployed, since it gives any role to anyone who
can reach it. It will not start in the hosted token mode (CL_AUTH_MODE=cognito).

    python -m scripts.dev_issuer --keys DIR --jwks-out FILE [--host H] [--port 8200]

Its key lives in its own directory (`--keys`); at startup it makes one if there is
none, and copies the public key set to `--jwks-out`, where the MCP server and the agent
read it (CL_JWKS_PATH). A restart keeps the key, so the key set they loaded stays good.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.types import ASGIApp

from mcp_server.config import ServerSettings
from mcp_server.policy.roles import Role
from scripts.dev_token import DEFAULT_MINUTES, DEV_DIR, JWKS_FILE, KEY_FILE, init_issuer, mint

LOG = logging.getLogger("claimlens.dev_issuer")
DEFAULT_PORT = 8200
ROLES = ", ".join(role.value for role in Role)


def prepare(directory: Path, jwks_out: Path | None) -> None:
    """The issuer's key, made if there is none, and its public key set copied to
    `jwks_out` for the services. The copy holds public keys only, so anyone may read
    it; only its owner may write it, whatever the umask, as the services require."""
    if not (directory / KEY_FILE).exists():
        init_issuer(directory)
    if jwks_out is not None:
        jwks_out.parent.mkdir(parents=True, exist_ok=True)
        jwks_out.write_bytes((directory / JWKS_FILE).read_bytes())
        jwks_out.chmod(0o644)


def _refused(description: str) -> JSONResponse:
    body = {"error": "invalid_request", "error_description": description}
    return JSONResponse(body, status_code=400, headers={"Cache-Control": "no-store"})


def create_app(
    directory: Path, settings: ServerSettings, *, minutes: int = DEFAULT_MINUTES
) -> Starlette:
    """POST /token for a role's token, and GET /healthz for Compose."""

    async def token(request: Request) -> JSONResponse:
        try:
            body = await request.json()
        except ValueError:
            return _refused(f'the body must be JSON: {{"role": one of {ROLES}}}')
        name = body.get("role") if isinstance(body, dict) else None
        if not isinstance(name, str) or name not in {role.value for role in Role}:
            return _refused(f"the role must be one of {ROLES}")
        role = Role(name)
        access = mint(role, directory=directory, settings=settings, minutes=minutes)
        LOG.info("issued a token for the %s role", role.value)
        return JSONResponse(
            {"access_token": access, "token_type": "Bearer", "expires_in": 60 * minutes},
            headers={"Cache-Control": "no-store"},
        )

    async def healthz(request: Request) -> JSONResponse:
        return JSONResponse({"status": "ok"})

    return Starlette(routes=[Route("/token", token, methods=["POST"]), Route("/healthz", healthz)])


def serve(app: ASGIApp, host: str, port: int) -> None:
    uvicorn.run(
        app, host=host, port=port, log_level="info", proxy_headers=False, server_header=False
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.dev_issuer",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--keys", type=Path, default=DEV_DIR, help="the issuer's key folder")
    parser.add_argument(
        "--jwks-out", type=Path, default=None, help="where the services read the key set"
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = ServerSettings()
    if settings.cl_auth_mode != "local":
        print(
            "dev_issuer: the development issuer runs in the local token mode only "
            f"(CL_AUTH_MODE=local), not {settings.cl_auth_mode}",
            file=sys.stderr,
        )
        return 2
    prepare(args.keys, args.jwks_out)
    serve(create_app(args.keys, settings), args.host, args.port)
    return 0


if __name__ == "__main__":
    sys.exit(main())
