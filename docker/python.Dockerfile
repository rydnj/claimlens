# syntax=docker/dockerfile:1
# The Python services' images (docs/plans/phase-7.md, section 2): the MCP server (target
# mcp), the agent API (agent) and the development issuer (dev-issuer). Compose runs all
# three; ECS runs the first two, never the dev issuer.
#
#   docker build -f docker/python.Dockerfile --target mcp -t claimlens-mcp .
#
# The context is the repository's root; .dockerignore keeps .env, .dev, data, results
# and tests out of it. Each target holds only its own dependency group (D1, D62) and its
# own code, owned by root and read-only to the service, which runs as an unprivileged
# user. No image holds a secret: passwords and keys come from the environment at run
# time, and the MCP server's never includes the superuser's (D43).

# uv 0.13.12 and Python 3.12.16 on Debian trixie, each pinned by digest (2026-12-04).
FROM ghcr.io/astral-sh/uv:0.13.12@sha256:9a080616fc96583cc7014041433121eec66b0e00d255a25b4d9ba81397716fbb AS uv

FROM python:3.12.16-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS base
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/venv/bin:$PATH
RUN groupadd --system --gid 10001 claimlens \
 && useradd --system --uid 10001 --gid claimlens --no-create-home \
      --home-dir /nonexistent --shell /usr/sbin/nologin claimlens
WORKDIR /app

# The dependencies, from uv.lock alone and never the project's code, so a code change
# does not reinstall them. uv itself stays in these stages.
FROM base AS deps
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_CACHE=1 \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv
COPY pyproject.toml uv.lock ./

# The MCP server's and the dev issuer's: the project's own dependencies, no group.
FROM deps AS deps-server
RUN uv sync --frozen --no-default-groups --no-install-project

# The agent's: those, plus the agent group (FastAPI, LangGraph, OpenAI, OpenTelemetry).
FROM deps AS deps-agent
RUN uv sync --frozen --no-default-groups --group agent --no-install-project

FROM base AS mcp
COPY --from=deps-server /opt/venv /opt/venv
COPY mcp_server ./mcp_server
COPY semantic ./semantic
RUN python -m compileall -q mcp_server
ENV CL_MCP_HOST=0.0.0.0
USER claimlens
EXPOSE 8000
CMD ["python", "-m", "mcp_server"]

FROM base AS agent
COPY --from=deps-agent /opt/venv /opt/venv
COPY mcp_server ./mcp_server
COPY semantic ./semantic
COPY agent ./agent
COPY scripts/__init__.py scripts/private_files.py ./scripts/
RUN python -m compileall -q mcp_server agent scripts
ENV CL_AGENT_HOST=0.0.0.0
USER claimlens
EXPOSE 8100
CMD ["python", "-m", "agent"]

# Compose only: it mints a token for any role, so no deployment ever runs it. Its key
# lives in /keys and the public key set it shares in /jwks, both volumes of its own.
FROM base AS dev-issuer
COPY --from=deps-server /opt/venv /opt/venv
COPY mcp_server ./mcp_server
COPY scripts/__init__.py scripts/private_files.py scripts/dev_token.py scripts/dev_issuer.py ./scripts/
RUN python -m compileall -q mcp_server scripts \
 && install -d -o claimlens -g claimlens -m 0700 /keys \
 && install -d -o claimlens -g claimlens -m 0755 /jwks
USER claimlens
EXPOSE 8200
CMD ["python", "-m", "scripts.dev_issuer", "--host", "0.0.0.0", "--keys", "/keys", "--jwks-out", "/jwks/jwks.json"]
