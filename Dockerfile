# syntax=docker/dockerfile:1.7

# The public Chainguard dev image contains Python, uv, and a shell for builds.
# The matching runtime image is distroless: no shell, package manager, pip, or uv.
ARG PYTHON_BUILDER_IMAGE=cgr.dev/chainguard/python:latest-dev
ARG PYTHON_RUNTIME_IMAGE=cgr.dev/chainguard/python:latest

FROM ${PYTHON_BUILDER_IMAGE} AS builder

USER root
RUN mkdir -p /app /tmp/uv-cache \
    && chown -R 65532:65532 /app /tmp/uv-cache
WORKDIR /app
USER 65532:65532

ENV PATH="/app/.venv/bin:${PATH}" \
    UV_CACHE_DIR=/tmp/uv-cache \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

# Fail visibly if Chainguard's public rolling tag moves away from Python 3.14.
RUN python -c 'import sys; assert sys.version_info[:2] == (3, 14), sys.version'

# The build context excludes secrets, local databases, tests, and caches. A
# committed uv.lock is picked up automatically when present.
COPY --chown=65532:65532 . .

# A committed uv.lock is used when present. The fallback keeps source archives
# buildable, but public images should always be built from a committed lockfile.
RUN --mount=type=cache,target=/tmp/uv-cache,uid=65532,gid=65532 \
    if [ -f uv.lock ]; then \
        uv sync --locked --no-dev --no-install-project --no-editable; \
    else \
        echo 'WARNING: uv.lock is missing; resolving dependencies during the image build' >&2; \
        uv sync --no-dev --no-install-project --no-editable; \
    fi

RUN --mount=type=cache,target=/tmp/uv-cache,uid=65532,gid=65532 \
    if [ -f uv.lock ]; then \
        uv sync --locked --no-dev --no-editable; \
    else \
        uv sync --no-dev --no-editable; \
    fi \
    && mkdir -p /app/runtime-data \
    && touch /app/runtime-data/.keep

FROM ${PYTHON_RUNTIME_IMAGE} AS runtime

ARG BUILD_DATE=""
ARG VCS_REF=""
ARG VERSION="0.5.0"

LABEL org.opencontainers.image.title="Discord Last.fm Scrobbler" \
      org.opencontainers.image.description="Discord voice-listener-aware Last.fm scrobbler" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${VCS_REF}" \
      org.opencontainers.image.created="${BUILD_DATE}" \
      org.opencontainers.image.licenses="MIT"

WORKDIR /app

ENV PATH="/app/.venv/bin:${PATH}" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DATABASE_PATH=/data/scrobbler.sqlite3

COPY --from=builder --chown=65532:65532 /app/.venv /app/.venv
# Seed the mount point as non-root. Docker copies this ownership into a newly
# created named volume, allowing UID 65532 to create SQLite/WAL files.
COPY --from=builder --chown=65532:65532 /app/runtime-data/ /data/

USER 65532:65532
VOLUME ["/data"]
STOPSIGNAL SIGTERM

ENTRYPOINT ["/app/.venv/bin/discord-lastfm-scrobbler"]
