# syntax=docker/dockerfile:1
# The RDS loader (db/rds/load.py; docs/plans/phase-7.md, section 5), run once as an ECS
# task: PostgreSQL 17.12's own psql and pg_restore, the version the dump is made with,
# and Python 3.12 with boto3. scripts/rds_rehearsal.py runs the same image locally first.
#
#   docker build -t claimlens-loader db/rds
#
# The context is this folder, and .dockerignore lets in load.py and requirements.txt
# alone. No secret is in the image: the loader reads RDS's master password from Secrets
# Manager at run time and writes the login roles' new passwords there.

# uv 0.13.12 and PostgreSQL 17.12 (Debian), each pinned by digest.
FROM ghcr.io/astral-sh/uv:0.13.12@sha256:9a080616fc96583cc7014041433121eec66b0e00d255a25b4d9ba81397716fbb AS uv

FROM postgres:17.12@sha256:97fb53376be3e4fb1a8a61421daa69dcc3bf2fa39bda3259f5245f9a455af1a9 AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_NO_CACHE=1 \
    UV_PYTHON_INSTALL_DIR=/opt/python \
    UV_PYTHON_PREFERENCE=only-managed
# uv checks each Python download against the checksum it ships with.
RUN uv python install 3.12.16 \
 && uv venv --python 3.12.16 /opt/venv
COPY requirements.txt /tmp/requirements.txt
# Every package pinned with its hashes, wheels only, nothing resolved here.
RUN uv pip install --python /opt/venv/bin/python --require-hashes --no-deps --no-build \
      -r /tmp/requirements.txt

FROM postgres:17.12@sha256:97fb53376be3e4fb1a8a61421daa69dcc3bf2fa39bda3259f5245f9a455af1a9
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
COPY --from=build /opt/python /opt/python
COPY --from=build /opt/venv /opt/venv
COPY load.py /opt/loader/load.py
# The image's own unprivileged user; the files above stay root's and read-only to it.
USER postgres
WORKDIR /tmp
ENTRYPOINT ["/opt/venv/bin/python", "/opt/loader/load.py"]
CMD []
