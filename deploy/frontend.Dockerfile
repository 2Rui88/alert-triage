# syntax=docker/dockerfile:1.7
#
# Frontend image for the Alert Triage Platform (phase 0-1 incident workbench).
#
# Build context: repository root (deploy/nginx.conf is copied from there and
# frontend/ sources are read from there).
#   docker build -f deploy/frontend.Dockerfile -t alert-triage-frontend:local .
#
# Stage 1 builds the React + Vite + TypeScript SPA with Node 22.
# Stage 2 serves the immutable static build with Nginx and reverse-proxies
# /api/ and /health/ to the private api-server service. No runtime env vars,
# no secrets and no backend origin are baked into or exposed by this image.

FROM node:22-alpine AS build

WORKDIR /app

ENV CI=true \
    npm_config_audit=false \
    npm_config_fund=false

# Dependency layer: package.json + package-lock.json only, so `npm ci` is
# cached until the lockfile changes. Requires frontend/package-lock.json.
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci

# Application sources. `.dockerignore` keeps host node_modules/dist/.env out.
COPY frontend/ ./
RUN npm run build

FROM nginx:1.28-alpine AS runtime

# Stock nginx config is replaced by the same-origin SPA + API proxy config.
# TLS is terminated by the ingress/load balancer in production; this image
# listens on plain HTTP port 80 inside the private container network only.
COPY deploy/nginx.conf /etc/nginx/conf.d/default.conf

# Static SPA build. Clear the stock welcome page first.
RUN rm -rf /usr/share/nginx/html/*
COPY --from=build /app/dist /usr/share/nginx/html

EXPOSE 80

# Container-local static liveness probe (does not require the API to be up).
HEALTHCHECK --interval=15s --timeout=3s --start-period=5s --retries=5 \
    CMD wget -q -O /dev/null http://127.0.0.1/healthz || exit 1

# Official nginx image: master runs as root inside the container (needed to
# bind :80 and drop worker privileges), workers run as `nginx`. The container
# is published only through the edge ingress; the backend is never published.
CMD ["nginx", "-g", "daemon off;"]
