"""Run the MCP server: python -m mcp_server.

It listens on CL_MCP_HOST:CL_MCP_PORT (127.0.0.1:8000 by default) and serves the MCP
endpoint at the path of CL_MCP_RESOURCE_URL, trusting no forwarded headers (each
request's address is its connection's). It refuses to start if the identifier
fingerprints are missing or were made with another key. For local tokens, run
`python -m scripts.dev_token init` once, then `python -m scripts.dev_token mint --role
sales` (see POLICY.md section 10).
"""

from __future__ import annotations

import logging
import sys

import uvicorn

from mcp_server.config import ServerSettings
from mcp_server.server import StartupError, build_app, open_services, uvicorn_config

LOG = logging.getLogger("claimlens")


def main() -> int:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    settings = ServerSettings()
    if not settings.cl_jwks_path.exists():
        LOG.error(
            "no key set at %s: run python -m scripts.dev_token init, or set CL_JWKS_PATH",
            settings.cl_jwks_path,
        )
        return 1
    try:
        services = open_services()
    except StartupError as error:
        LOG.error("%s", error)  # noqa: TRY400 - the message says what to do; no traceback
        return 1
    try:
        app = build_app(settings, services)
        config = uvicorn_config(
            app, host=settings.cl_mcp_host, port=settings.cl_mcp_port, log_level="info"
        )
        runner = uvicorn.Server(config)
        LOG.info("serving %s", settings.cl_mcp_resource_url)
        runner.run()
        return 0 if runner.started else 1
    finally:
        services.close()


if __name__ == "__main__":
    sys.exit(main())
