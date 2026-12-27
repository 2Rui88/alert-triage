from __future__ import annotations

import json

import httpx
import pytest

from app.core.errors import ObjectNotFoundError
from app.domain.enums import (
    IncidentStatus,
    NotificationChannel,
    NotificationStatus,
    ReportStatus,
)
from app.domain.models import (
    Claim,
    DiagnosisReport,
    GeneratedBy,
    Incident,
    ReportValidatorInfo,
)
from app.infra.repositories import RepositorySet
from app.notifications.channels import FeishuWebhookChannel, InAppChannel, feishu_signature
from app.notifications.service import NotificationService
from app.settings import Settings
from tests.conftest import MutableClock, make_principal


def _incident(settings: Settings, clock: MutableClock) -> Incident:
    now = clock.now()
    return Incident(
        id="inc-notify-1",
        tenant_id="default",
        incident_number="INC-20261219-AAAA",
        title="订单服务延迟升高",
        description="P99 超过阈值",
        service="order-service",
        environment="production",
        severity="high",
        status=IncidentStatus.REPORT_READY,
        source="order-monitor",
        fingerprint="order-latency",
        active_incident_key=None,
        first_seen_at=now,
        last_seen_at=now,
        latest_report_id="rep-notify-1",
        latest_report_status=ReportStatus.HIGHLY_SUSPECTED,
        created_at=now,
        updated_at=now,
    )


def _report(clock: MutableClock) -> DiagnosisReport:
    now = clock.now()
    return DiagnosisReport(
        id="rep-notify-1",
        tenant_id="default",
        incident_id="inc-notify-1",
        run_id="run-notify-1",
        status=ReportStatus.HIGHLY_SUSPECTED,
        summary="订单服务连接池配置被修改，疑似导致超时。",
        conclusion="疑似连接池配置变更导致延迟升高。",
        causal_chain=[Claim(claim="疑似配置变更", evidence_ids=["ev-1"])],
        evidence_ids=["ev-1"],
        validator=ReportValidatorInfo(version="phase1"),
        generated_by=GeneratedBy(model="test-model", prompt_version="phase1-v1"),
        created_at=now,
        updated_at=now,
    )


def _settings_with_feishu(settings: Settings, *, max_attempts: int = 5) -> Settings:
    feishu = settings.notifications.feishu.model_copy(
        update={
            "enabled": True,
            "webhook_url": "https://open.feishu.cn/open-apis/bot/v2/hook/test-token",
            "secret": "test-feishu-secret",
            "timeout_seconds": 2,
            "max_attempts": max_attempts,
            "base_backoff_seconds": 5,
        }
    )
    return settings.model_copy(
        update={"notifications": settings.notifications.model_copy(update={"feishu": feishu})}
    )


def _service(
    settings: Settings,
    repos: RepositorySet,
    clock: MutableClock,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[NotificationService, httpx.AsyncClient, FeishuWebhookChannel]:
    client = httpx.AsyncClient(transport=transport)
    feishu = FeishuWebhookChannel(
        settings.notifications,
        clock=clock,
        frontend_base_url=settings.app.frontend_base_url,
        http_client=client,
    )
    channels = {NotificationChannel.IN_APP: InAppChannel(), NotificationChannel.FEISHU: feishu}
    service = NotificationService(
        settings,
        notifications=repos.notifications,
        incidents=repos.incidents,
        clock=clock,
        channels=channels,
    )
    return service, client, feishu


@pytest.mark.asyncio
async def test_enqueue_in_app_and_feishu_with_dedup_and_scoping(
    test_settings: Settings,
    repos: RepositorySet,
    clock: MutableClock,
) -> None:
    settings = _settings_with_feishu(test_settings)
    incident = _incident(settings, clock)
    report = _report(clock)
    await repos.incidents.insert(incident)
    await repos.reports.insert_if_absent(report)
    service, client, feishu = _service(settings, repos, clock)
    try:
        created = await service.notify_report_ready(incident, report)
        assert {item.channel for item in created} == {
            NotificationChannel.IN_APP,
            NotificationChannel.FEISHU,
        }
        again = await service.notify_report_ready(incident, report)
        assert again == []
        rows = await repos.notifications.list_recent("default", channel=NotificationChannel.IN_APP, limit=10)
        assert len(rows) == 1
        assert rows[0].status == NotificationStatus.SENT
        assert "INC-20261219-AAAA" in rows[0].title
        assert rows[0].link == "/incidents/inc-notify-1"
        assert "ev-1" not in rows[0].summary
        feishu_rows = await repos.notifications.list_recent(
            "default", channel=NotificationChannel.FEISHU, limit=10
        )
        assert len(feishu_rows) == 1 and feishu_rows[0].status == NotificationStatus.PENDING

        responder = make_principal()
        items, unread = await service.list_notifications(responder, limit=20)
        assert len(items) == 1 and unread == 1
        assert items[0].read_by == []
        restricted = make_principal(actor_id="pay-responder", allowed_services=["payment-service"])
        assert await service.list_notifications(restricted, limit=20) == ([], 0)
        with pytest.raises(ObjectNotFoundError):
            await service.mark_read(restricted, rows[0].id)
        await service.mark_read(responder, rows[0].id)
        items, unread = await service.list_notifications(responder, limit=20)
        assert unread == 0 and items[0].read_by == ["dev-responder"]
        _, unread_other = await service.list_notifications(
            make_principal(actor_id="another-responder"), limit=20
        )
        assert unread_other == 1
    finally:
        await client.aclose()
        await service.aclose()


@pytest.mark.asyncio
async def test_feishu_delivery_is_signed_minimal_and_retryable(
    test_settings: Settings,
    repos: RepositorySet,
    clock: MutableClock,
) -> None:
    settings = _settings_with_feishu(test_settings, max_attempts=3)
    incident = _incident(settings, clock)
    report = _report(clock)
    await repos.incidents.insert(incident)
    await repos.reports.insert_if_absent(report)
    requests: list[httpx.Request] = []
    responses = iter(
        [
            httpx.Response(500, json={"code": 500, "msg": "temporary"}),
            httpx.Response(200, json={"code": 0, "msg": "success"}),
        ]
    )

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return next(responses)

    service, client, feishu = _service(settings, repos, clock, transport=httpx.MockTransport(handler))
    try:
        await service.notify_report_ready(incident, report)
        assert await service.dispatch_pending() == 1
        rows = await repos.notifications.list_recent("default", channel=NotificationChannel.FEISHU, limit=10)
        assert rows[0].status == NotificationStatus.PENDING
        assert rows[0].attempts == 1
        assert rows[0].last_error and "HTTP 500" in rows[0].last_error
        assert rows[0].next_attempt_at is not None
        # Not yet due.
        assert await service.dispatch_pending() == 0
        clock.advance(6)
        assert await service.dispatch_pending() == 1
        rows = await repos.notifications.list_recent("default", channel=NotificationChannel.FEISHU, limit=10)
        assert rows[0].status == NotificationStatus.SENT
        assert rows[0].attempts == 2
        assert len(requests) == 2
        payload = json.loads(requests[1].content)
        assert payload["msg_type"] == "interactive"
        assert payload["sign"] == feishu_signature(int(payload["timestamp"]), "test-feishu-secret")
        assert payload["card"]["header"]["title"]["content"].startswith("[HIGH]")
        serialized = json.dumps(payload, ensure_ascii=False)
        assert "ev-1" not in serialized
        assert "raw_payload" not in serialized
        assert "incidents/inc-notify-1" in serialized
        assert "http" in serialized and "/incidents/inc-notify-1" in serialized
    finally:
        await client.aclose()
        await service.aclose()


@pytest.mark.asyncio
async def test_feishu_dead_letters_after_max_attempts(
    test_settings: Settings,
    repos: RepositorySet,
    clock: MutableClock,
) -> None:
    settings = _settings_with_feishu(test_settings, max_attempts=2)
    incident = _incident(settings, clock)
    report = _report(clock)
    await repos.incidents.insert(incident)
    await repos.reports.insert_if_absent(report)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": 19001, "msg": "bad request"})

    service, client, feishu = _service(settings, repos, clock, transport=httpx.MockTransport(handler))
    try:
        await service.notify_report_ready(incident, report)
        assert await service.dispatch_pending() == 1
        clock.advance(100)
        assert await service.dispatch_pending() == 1
        rows = await repos.notifications.list_recent("default", channel=NotificationChannel.FEISHU, limit=10)
        assert rows[0].status == NotificationStatus.DEAD_LETTER
        assert rows[0].attempts == 2
        clock.advance(100)
        assert await service.dispatch_pending() == 0
    finally:
        await client.aclose()
        await service.aclose()
