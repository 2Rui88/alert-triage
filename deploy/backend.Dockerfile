# syntax=docker/dockerfile:1.7
#
# Backend image for the Alert Triage Platform (phase 0-1, read-only triage).
#
# Build context: repository root (required, because the image bundles config/,
# fixtures/ and backend/migrations/ next to backend/app/).
#   docker build -f deploy/backend.Dockerfile -t alert-triage-backend:local .
#
# The same image serves three roles; docker-compose.yml overrides the command:
#   api-server            uvicorn app.main:app --host 0.0.0.0 --port 8000 (default)
#   orchestrator-worker   python -m app.workers.orchestrator
#   migrate (one-shot)    python -m app.infra.migrate upgrade

FROM python:3.12-slim AS runtime

# PYTHONPATH lets `app.*` resolve from /app/backend; APP_CONFIG_DIR points the
# settings loader at /app/config (its project root becomes /app, so relative
# fixtures/prompts resolve consistently with the repository layout).
# Bytecode writing is disabled so the root filesystem can be read-only.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app/backend \
    APP_CONFIG_DIR=/app/config

# git is required by the read-only Git MCP server; ca-certificates is required
# for HTTPS calls to the model provider, Loki, Feishu, OIDC and Langfuse.
# Deliberately no compilers, curl, ssh client or package managers beyond apt
# cleanup; the image runs read-only workloads only.
RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Non-root runtime identity (uid/gid 10001). No login shell, no sudo, no
# supplementary groups. HOME exists for tools that consult ~/.gitconfig.
RUN groupadd --gid 10001 app \
    && useradd --uid 10001 --gid app --create-home --home-dir /home/app --shell /usr/sbin/nologin app

WORKDIR /app

# Runtime-only dependency lock (pip-compile of requirements.in), copied first
# so Docker layer caching survives application-code changes. Dev/test
# dependencies live in requirements-dev.lock and are NOT installed here.
COPY requirements.lock ./requirements.lock
RUN pip install --no-cache-dir -r requirements.lock

# Application code, config, fixtures and explicit migrations. Collection
# indexes are managed only by `python -m app.infra.migrate upgrade` (the
# one-shot `migrate` service); the API does not create indexes implicitly.
COPY pyproject.toml ./pyproject.toml
COPY backend/app ./backend/app
COPY backend/migrations ./backend/migrations
COPY config ./config
COPY fixtures ./fixtures

# Never include secrets in the image: .env is excluded by .dockerignore and no
# build args are used. All secrets/config are injected at runtime.

USER app

EXPOSE 8000

# The API entrypoint. No HEALTHCHECK is baked into the image because the
# worker and migrate roles share this image and do not serve HTTP; per-role
# probes are defined in docker-compose.yml / the deployment platform.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
