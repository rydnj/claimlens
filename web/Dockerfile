# syntax=docker/dockerfile:1
#
# The ClaimLens web app (docs/plans/phase-7.md, section 3): Next.js's standalone output
# on Node 24, run as an unprivileged user, on port 3000. Built from web/ alone:
#
#   docker build -t claimlens-web web
#
# Every setting (AUTH_MODE, APP_URL, SESSION_SECRET, AGENT_URL, the COGNITO_* or
# DEV_ISSUER_URL settings) comes from the environment at run time: nothing secret is in
# the image, and web/.dockerignore keeps .env files and local builds out of the context.

# Node 24.23.0 on Debian trixie, slim, pinned by the digest of its multi-platform index
# (looked up 2026-12-04).
ARG NODE_IMAGE=node:24.23.0-trixie-slim@sha256:83079001d4ca6bf276035aa1c7b819b9542fc87a858a4fdc52ccc014bbf92143

# Dependencies, exactly as package-lock.json pins them, with no install scripts run.
FROM ${NODE_IMAGE} AS deps
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund --ignore-scripts

# The production build: .next/standalone holds the server and only the modules it needs.
FROM ${NODE_IMAGE} AS build
WORKDIR /app
ENV NEXT_TELEMETRY_DISABLED=1
COPY --from=deps /app/node_modules ./node_modules
COPY . .
RUN npm run build

# The runtime: the standalone server and its static files, owned by root and only read
# by the image's `node` user (uid 1000). No npm, no source, no dev dependencies.
FROM ${NODE_IMAGE} AS runtime
WORKDIR /app
ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    PORT=3000 \
    HOSTNAME=0.0.0.0
RUN rm -rf /usr/local/lib/node_modules/npm /usr/local/bin/npm /usr/local/bin/npx /opt/yarn-* /usr/local/bin/yarn /usr/local/bin/yarnpkg
COPY --from=build /app/.next/standalone ./
COPY --from=build /app/.next/static ./.next/static
# In AWS the task's root file system is read-only, so the server writes only to /tmp
# (infra/ecs.tf, I23). Declaring /tmp a volume makes Fargate give the task's /tmp this
# image's owner and mode (root, 1777), not root and 0755, which `node` could not write to.
# It follows the stage's last RUN, since a later step's changes to a volume are dropped.
VOLUME /tmp
USER node
EXPOSE 3000
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD ["node", "-e", "fetch('http://127.0.0.1:3000/api/healthz').then((r) => process.exit(r.ok ? 0 : 1), () => process.exit(1))"]
CMD ["node", "server.js"]
