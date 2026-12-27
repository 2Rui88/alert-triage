from __future__ import annotations

import os
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from mongomock_motor import AsyncMongoMockClient

from app.domain.enums import ActorType
from app.domain.models import PrincipalSnapshot
from app.incidents.alert_sources import AlertSourceRegistry
from app.incidents.service import IncidentService
from app.infra.migrate import migrations_dir, upgrade_database
from app.infra.repositories import RepositorySet, build_repositories
from app.settings import Settings, load_settings

_TEST_NOW = datetime(2026, 12, 19, 10, 0, 0, tzinfo=UTC)


class MutableClock:
    def __init__(self, now: datetime = _TEST_NOW) -> None:
        self._now = now

    def now(self) -> datetime:
        return self._now

    def advance(self, seconds: float) -> None:
        self._now = self._now + timedelta(seconds=seconds)

    def set(self, value: datetime) -> None:
        self._now = value


def make_principal(
    *,
    tenant_id: str = "default",
    roles: list[str] | None = None,
    allowed_services: list[str] | None = None,
    actor_id: str = "dev-responder",
    permissions: list[str] | None = None,
) -> PrincipalSnapshot:
    role_list = roles if roles is not None else ["responder"]
    all_permissions = permissions or [
        "incidents:read",
        "incidents:create_manual",
        "incidents:ask",
        "incidents:feedback",
        "notifications:read",
        "notifications:mark_read",
        "tools:invoke",
        "tools:git:read",
        "tools:logs:read",
        "tools:mongo:read",
        "tools:feishu:read",
        "tools:fixture:read",
    ]
    return PrincipalSnapshot(
        actor_type=ActorType.USER,
        actor_id=actor_id,
        display_name="测试响应人",
        tenant_id=tenant_id,
        roles=role_list,
        permissions=all_permissions,
        allowed_services=allowed_services,
        auth_method="dev",
    )


def make_automation_principal(
    tenant_id: str = "default", *, permissions: list[str] | None = None
) -> PrincipalSnapshot:
    return PrincipalSnapshot(
        actor_type=ActorType.SERVICE,
        actor_id="alert-intake",
        display_name="Alert Intake Automation",
        tenant_id=tenant_id,
        roles=["automation"],
        permissions=permissions
        or [
            "incidents:read",
            "incidents:ask",
            "tools:invoke",
            "tools:git:read",
            "tools:logs:read",
            "tools:mongo:read",
            "tools:feishu:read",
            "tools:fixture:read",
        ],
        allowed_services=None,
        auth_method="service",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """External integration tests opt in; unit/integration tests use in-memory adapters."""

    if os.getenv("TEST_MONGODB_URI"):
        return
    skip_mongo = pytest.mark.skip(reason="set TEST_MONGODB_URI to run real MongoDB tests")
    for item in items:
        if item.get_closest_marker("mongo_integration"):
            item.add_marker(skip_mongo)
    if not os.getenv("TEST_REDIS_URI"):
        skip_redis = pytest.mark.skip(reason="set TEST_REDIS_URI to run real Redis tests")
        for item in items:
            if item.get_closest_marker("redis_integration"):
                item.add_marker(skip_redis)


@pytest.fixture(scope="session")
def test_settings() -> Settings:
    """Settings loaded from the checked-in test profile; no real secrets involved."""

    os.environ.setdefault("ALERT_WEBHOOK_SECRET", "test-only-webhook-secret")
    settings = load_settings("test", environ={})
    return settings


@pytest.fixture
def clock() -> MutableClock:
    return MutableClock()


@pytest.fixture
def automation_principal_factory() -> Callable[[str], PrincipalSnapshot]:
    return make_automation_principal


@pytest_asyncio.fixture
async def mongo_db() -> Any:
    client = AsyncMongoMockClient(tz_aware=True)
    db = client[f"alert_triage_test_{uuid.uuid4().hex[:10]}"]
    await upgrade_database(db, versions_dir=migrations_dir(load_settings("test", environ={})))
    try:
        yield db
    finally:
        client.close()


@pytest_asyncio.fixture
async def repos(mongo_db: Any) -> RepositorySet:
    return build_repositories(mongo_db)


@pytest_asyncio.fixture
async def alert_sources(test_settings: Settings) -> AlertSourceRegistry:
    return AlertSourceRegistry.from_settings(test_settings)


@pytest_asyncio.fixture
async def incident_service(
    test_settings: Settings,
    repos: RepositorySet,
    alert_sources: AlertSourceRegistry,
    clock: MutableClock,
    automation_principal_factory: Callable[[str], PrincipalSnapshot],
) -> IncidentService:
    return IncidentService(
        test_settings,
        alerts=repos.alerts,
        incidents=repos.incidents,
        workflow_runs=repos.workflow_runs,
        reports=repos.reports,
        feedback=repos.feedback,
        evidence=repos.evidence,
        audit=repos.audit,
        alert_sources=alert_sources,
        clock=clock,
        automation_principal_factory=automation_principal_factory,
    )


@pytest.fixture
def repo_bundle(repos: RepositorySet) -> SimpleNamespace:
    return SimpleNamespace(
        alerts=repos.alerts,
        incidents=repos.incidents,
        workflow_runs=repos.workflow_runs,
        evidence=repos.evidence,
        tool_invocations=repos.tool_invocations,
        reports=repos.reports,
        feedback=repos.feedback,
        notifications=repos.notifications,
        audit=repos.audit,
        sessions=repos.sessions,
    )


@pytest.fixture
def project_root() -> Path:
    return Path(__file__).resolve().parents[2]
