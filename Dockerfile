# syntax=docker/dockerfile:1.7
# Sport Club Manager: multi-stage, multi-arch (linux/amd64, linux/arm64) image.
#
#   docker build -t scm .
#   docker buildx build --platform linux/amd64,linux/arm64 -t scm .
#
# All runtime state lives in the /data volume (DB, uploads, backups, secret key).

# The images are pinned by the digest of their multi-arch index, so a build today and one
# in a month start from the same files. Dependabot proposes newer digests every month
# (.github/dependabot.yml): it reads only names written out in the FROM lines, not ARGs, and
# changes both lines of Python together. By hand: docker buildx imagetools inspect python:3.12-slim

FROM ghcr.io/astral-sh/uv:0.13.14@sha256:c27ad011934a5ce853963fef628d402706dac38f6621bf9ccdae416e8fb225e8 AS uv

# ---- 1. CSS: standalone Tailwind CLI (no Node) -------------------------------------------
# The generated CSS is architecture independent, so this stage runs on the build host's
# platform (no QEMU emulation) and downloads the CLI binary for that architecture.
FROM --platform=$BUILDPLATFORM debian:bookworm-slim@sha256:8fc23199a66929a35c183c2592c022cd5a99f07fd512fc0e1b9cee4b7329fe2c AS css
ARG BUILDARCH
ARG TAILWIND_VERSION=v4.3.5
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /src
RUN set -eux; \
    case "${BUILDARCH}" in \
      amd64) asset=tailwindcss-linux-x64 ;; \
      arm64) asset=tailwindcss-linux-arm64 ;; \
      *) echo "unsupported build architecture: ${BUILDARCH}" >&2; exit 1 ;; \
    esac; \
    base="https://github.com/tailwindlabs/tailwindcss/releases/download/${TAILWIND_VERSION}"; \
    curl -fsSLo /usr/local/bin/tailwindcss "${base}/${asset}"; \
    curl -fsSLo /tmp/sha256sums.txt "${base}/sha256sums.txt"; \
    expected="$(awk -v a="${asset}" '$2 == a || $2 == "./"a || $2 == "*"a {print $1}' /tmp/sha256sums.txt)"; \
    test -n "${expected}"; \
    echo "${expected}  /usr/local/bin/tailwindcss" | sha256sum -c -; \
    chmod +x /usr/local/bin/tailwindcss
# Tailwind scans templates and scripts for class names.
COPY static ./static
COPY app ./app
RUN tailwindcss -i static/src/app.css -o static/css/app.css --minify

# ---- 2. Python dependencies ---------------------------------------------------------------
FROM python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14 AS deps
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /app
COPY pyproject.toml uv.lock .python-version ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project

# ---- 3. Runtime ---------------------------------------------------------------------------
FROM python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14 AS runtime
# UID/GID of the process that owns /data. On a Synology NAS use the IDs of the DSM user
# that owns the shared folder (`id <user>` over SSH), e.g. --build-arg PUID=1026 PGID=100.
ARG PUID=1000
ARG PGID=1000
ARG VERSION=dev

LABEL org.opencontainers.image.title="Sport Club Manager" \
      org.opencontainers.image.source="https://github.com/Ostap87/Club-Manager" \
      org.opencontainers.image.version="${VERSION}"

ENV PATH="/app/.venv/bin:${PATH}" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    SCM_ENV=prod \
    SCM_DATA_DIR=/data

RUN set -eux; \
    if ! getent group "${PGID}" >/dev/null; then groupadd --gid "${PGID}" scm; fi; \
    useradd --uid "${PUID}" --gid "${PGID}" --no-create-home --home-dir /app \
            --shell /usr/sbin/nologin scm; \
    mkdir -p /data; \
    chown "${PUID}:${PGID}" /data

WORKDIR /app
COPY --from=deps /app/.venv /app/.venv
COPY alembic.ini pyproject.toml ./
COPY app ./app
COPY migrations ./migrations
COPY locale ./locale
COPY static ./static
COPY --from=css /src/static/css/app.css ./static/css/app.css
COPY deploy/entrypoint.sh /usr/local/bin/scm-entrypoint
COPY deploy/trusted_proxies.py /usr/local/bin/scm-trusted-proxies
RUN chmod 0755 /usr/local/bin/scm-entrypoint /usr/local/bin/scm-trusted-proxies

USER ${PUID}:${PGID}
VOLUME ["/data"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4)"]

ENTRYPOINT ["scm-entrypoint"]
