"""FastAPI application factory and process entrypoint for ``api-server``."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.errors import register_error_handlers
from app.api.middleware import install_middleware
from app.api.routes import auth as auth_routes
from app.api.routes import health as health_routes
from app.api.routes import incidents as incident_routes
from app.api.routes import notifications as notification_routes
from app.api.routes import webhooks as webhook_routes
from app.bootstrap import Runtime, attach_runtime, build_default_runtime
from app.core.logging import configure_logging
from app.settings import Settings, load_settings


def create_app(
    settings: Settings | None = None,
    *,
    runtime: Runtime | None = None,
    runtime_factory: Callable[[], Any] | None = None,
) -> FastAPI:
    selected = settings or load_settings()
    configure_logging(selected.app.log_level, json_logs=selected.app.log_json)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        owned = False
        if getattr(app.state, "runtime", None) is None:
            built = await (runtime_factory or build_default_runtime)()
            attach_runtime(app, built)
            owned = True
        try:
            yield
        finally:
            if owned:
                await app.state.runtime.aclose()

    app = FastAPI(
        title=selected.app.name,
        version=selected.app.version,
        docs_url=f"{selected.app.api_prefix}/docs" if selected.app.docs_enabled else None,
        redoc_url=None,
        openapi_url=(f"{selected.app.api_prefix}/openapi.json" if selected.app.docs_enabled else None),
        lifespan=lifespan,
        debug=False,
    )
    app.state.settings = selected
    if runtime is not None:
        attach_runtime(app, runtime)
    install_middleware(app, selected)
    if selected.server.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(selected.server.cors_origins),
            allow_credentials=True,
            allow_methods=["GET", "POST", "OPTIONS"],
            allow_headers=[
                "Content-Type",
                selected.server.request_id_header,
                selected.security.csrf_header_name,
            ],
        )
    register_error_handlers(app)
    prefix = selected.app.api_prefix
    app.include_router(health_routes.router)
    app.include_router(auth_routes.router, prefix=prefix)
    app.include_router(incident_routes.router, prefix=prefix)
    app.include_router(notification_routes.router, prefix=prefix)
    app.include_router(webhook_routes.router, prefix=prefix)
    return app


class _LazyApplication:
    """Resolve settings/runtime only when the ASGI server starts the first scope.

    Importing ``app.main`` must not read a developer's ``.env`` or change process
    environment variables; tests and tooling import modules freely. Uvicorn still uses
    the conventional ``app.main:app`` entrypoint and receives a normal ASGI callable.
    """

    def __init__(self) -> None:
        self._application: FastAPI | None = None

    def _get(self) -> FastAPI:
        if self._application is None:
            self._application = create_app()
        return self._application

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        await self._get()(scope, receive, send)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._get(), name)


app = _LazyApplication()

__all__ = ["app", "create_app"]
