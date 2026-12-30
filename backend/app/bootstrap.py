"""Composition root shared by API and worker processes.

The API process never constructs the action path (which does not exist in phase 1). Both
processes only receive the read-only gateway.
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
from typing import Any

from app.auth.service import AuthService, create_auth_service
from app.core.clock import Clock, SystemClock
from app.core.redaction_hooks import RedactionHookPipeline
from app.domain.models import PrincipalSnapshot
from app.incidents.alert_sources import AlertSourceRegistry
from app.incidents.service import IncidentService
from app.infra.mongo import MongoConnection
from app.infra.redis import RedisConnection
from app.infra.repositories import RepositorySet, build_repositories
from app.notifications.service import NotificationService
from app.orchestration.executor import OrchestratorExecutor
from app.reports.validator import ReportValidator
from app.settings import Settings, load_settings
from app.tools.config import load_mcp_servers
from app.tools.gateway import ToolGateway
from app.tools.mcp_client import McpClientManager
from app.tools.registry import ToolRegistry


@dataclass
class Runtime:
    settings: Settings
    clock: Clock
    mongo: MongoConnection
    redis: RedisConnection
    repositories: RepositorySet
    auth: AuthService
    incidents: IncidentService
    notifications: NotificationService
    registry: ToolRegistry
    gateway: ToolGateway
    validator: ReportValidator
    model: Any
    mcp: McpClientManager
    tracer: Any
    redaction_hooks: RedactionHookPipeline | None = None
    checkpointer: Any = None
    _checkpointer_client: Any = None
    _owns_resources: bool = True

    async def aclose(self) -> None:
        if not self._owns_resources:
            return
        for closer in (
            getattr(self.model, "aclose", None),
            getattr(self.tracer, "aclose", None),
            getattr(self.mcp, "aclose", None),
            getattr(self.notifications, "aclose", None),
            getattr(self.auth, "aclose", None),
        ):
            if closer is not None:
                with contextlib.suppress(Exception):
                    await closer()
        if self._checkpointer_client is not None:
            self._checkpointer_client.close()
        await self.redis.close()
        await self.mongo.close()


def build_checkpointer(settings: Settings) -> tuple[Any, Any]:
    from langgraph.checkpoint.mongodb import MongoDBSaver
    from pymongo import MongoClient

    client = MongoClient(settings.mongo.uri, tz_aware=True, uuidRepresentation="standard")
    saver = MongoDBSaver(client, db_name=settings.mongo.database)
    return saver, client


async def build_runtime(
    settings: Settings,
    *,
    mongo: MongoConnection | None = None,
    redis: RedisConnection | None = None,
    model: Any | None = None,
    clock: Clock | None = None,
    with_checkpointer: bool = False,
    owns_resources: bool = True,
) -> Runtime:
    from app.infra.models.factory import build_model_provider
    from app.infra.tracing import TracedModelProvider, build_tracer
    from app.tools.cache import InMemoryCache, RedisCache
    from app.tools.config import load_redaction_config
    from app.tools.redaction import build_default_redaction_pipeline

    redaction_hooks = build_default_redaction_pipeline(load_redaction_config(settings))

    selected_clock = clock or SystemClock()
    selected_mongo = mongo or MongoConnection.from_settings(settings)
    selected_redis = redis or RedisConnection.from_settings(settings)
    repos = build_repositories(selected_mongo.db)
    auth = create_auth_service(settings, repos.sessions, clock=selected_clock)
    alert_sources = AlertSourceRegistry.from_settings(settings)

    def principal_factory(tenant_id: str) -> PrincipalSnapshot:
        return auth.build_service_principal(tenant_id=tenant_id)

    incidents = IncidentService(
        settings,
        alerts=repos.alerts,
        incidents=repos.incidents,
        workflow_runs=repos.workflow_runs,
        reports=repos.reports,
        feedback=repos.feedback,
        evidence=repos.evidence,
        audit=repos.audit,
        alert_sources=alert_sources,
        clock=selected_clock,
        automation_principal_factory=principal_factory,
    )
    notifications = NotificationService.from_settings(
        settings,
        notifications=repos.notifications,
        incidents=repos.incidents,
        clock=selected_clock,
        audit=repos.audit,
    )
    registry = ToolRegistry.from_settings(settings)
    mcp = McpClientManager(
        load_mcp_servers(settings),
        pythonpath=str(settings.project_root / "backend"),
    )
    cache_store = (
        RedisCache(
            selected_redis.client,
            prefix=f"{settings.redis.key_prefix}:{settings.app.environment}",
        )
        if settings.redis.enabled
        else InMemoryCache()
    )
    gateway = ToolGateway(
        settings,
        registry=registry,
        evidence=repos.evidence,
        invocations=repos.tool_invocations,
        audit=repos.audit,
        mcp=mcp,
        cache_store=cache_store,
        clock=selected_clock,
        redaction_hooks=redaction_hooks,
    )
    validator = ReportValidator.from_settings(settings, clock=selected_clock)
    tracer = build_tracer(settings)
    raw_model = model or build_model_provider(settings)
    selected_model = TracedModelProvider(raw_model, tracer)
    checkpointer = None
    checkpointer_client = None
    if with_checkpointer:
        checkpointer, checkpointer_client = build_checkpointer(settings)
    elif settings.app.environment != "production":
        # Tests may inject an in-memory saver; production is required to pass
        # with_checkpointer=True and therefore uses MongoDB.
        from langgraph.checkpoint.memory import InMemorySaver

        checkpointer = InMemorySaver()
    return Runtime(
        settings=settings,
        clock=selected_clock,
        mongo=selected_mongo,
        redis=selected_redis,
        repositories=repos,
        auth=auth,
        incidents=incidents,
        notifications=notifications,
        registry=registry,
        gateway=gateway,
        validator=validator,
        model=selected_model,
        mcp=mcp,
        tracer=tracer,
        redaction_hooks=redaction_hooks,
        checkpointer=checkpointer,
        _checkpointer_client=checkpointer_client,
        _owns_resources=owns_resources,
    )


def build_executor(runtime: Runtime) -> OrchestratorExecutor:
    return OrchestratorExecutor(
        runtime.settings,
        incidents=runtime.repositories.incidents,
        alerts=runtime.repositories.alerts,
        runs=runtime.repositories.workflow_runs,
        evidence=runtime.repositories.evidence,
        reports=runtime.repositories.reports,
        audit=runtime.repositories.audit,
        gateway=runtime.gateway,
        model=runtime.model,
        validator=runtime.validator,
        clock=runtime.clock,
        notifier=runtime.notifications,
        checkpointer=runtime.checkpointer,
        blackboard=runtime.repositories.blackboard,
        redaction_hooks=runtime.redaction_hooks,
    )


def build_worker(runtime: Runtime, *, worker_id: str | None = None) -> Any:
    from app.orchestration.worker import OrchestratorWorker

    return OrchestratorWorker(
        runtime.settings,
        runs=runtime.repositories.workflow_runs,
        incidents=runtime.repositories.incidents,
        audit=runtime.repositories.audit,
        executor=build_executor(runtime),
        notifications=runtime.notifications,
        clock=runtime.clock,
        worker_id=worker_id,
    )


async def build_default_runtime(*, with_checkpointer: bool = False) -> Runtime:
    settings = load_settings()
    return await build_runtime(settings, with_checkpointer=with_checkpointer)


def attach_runtime(app: Any, runtime: Runtime) -> None:
    app.state.runtime = runtime
    app.state.settings = runtime.settings
    app.state.clock = runtime.clock
    app.state.auth_service = runtime.auth
    app.state.incident_service = runtime.incidents
    app.state.notification_service = runtime.notifications
    app.state.mongo_connection = runtime.mongo
    app.state.redis_connection = runtime.redis
    app.state.tool_gateway = runtime.gateway
    app.state.model_provider = runtime.model


__all__ = [
    "Runtime",
    "attach_runtime",
    "build_checkpointer",
    "build_default_runtime",
    "build_executor",
    "build_runtime",
    "build_worker",
]
