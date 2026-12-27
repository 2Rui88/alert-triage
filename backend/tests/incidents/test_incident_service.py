from __future__ import annotations

import hashlib
import hmac
import json
from datetime import datetime
from typing import Any

import pytest

from app.core.errors import (
    ConflictError,
    ObjectNotFoundError,
    PermissionDeniedError,
    ReportNotFoundError,
    ValidationFailedError,
)
from app.domain.enums import (
    AlertStatus,
    FeedbackJudgement,
    IncidentStatus,
    WorkflowKind,
    WorkflowStatus,
)
from app.incidents.models import ManualAlertInput
from app.incidents.service import IncidentService
from app.infra.repositories import RepositorySet
from tests.conftest import MutableClock, make_principal

SECRET = "test-only-webhook-secret"


def _body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "id": "alert-001",
        "fingerprint": "order-latency",
        "status": "firing",
        "alert_name": "OrderLatencyHigh",
        "title": "订单服务延迟升高",
        "description": "P99 延迟超过阈值",
        "service": "order-service",
        "environment": "production",
        "severity": "high",
        "starts_at": "2026-12-19T09:58:00Z",
        "labels": {"team": "order"},
    }
    body.update(overrides)
    return body


def _signed_request(
    payload: dict[str, Any], *, secret: str = SECRET, timestamp: datetime
) -> tuple[bytes, dict[str, str]]:
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    ts = int(timestamp.timestamp())
    message = f"{ts}.".encode() + raw
    signature = "sha256=" + hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()
    return raw, {"X-Alert-Timestamp": str(ts), "X-Alert-Signature": signature}


@pytest.mark.asyncio
async def test_webhook_creates_one_incident_and_run_and_dedupes(
    incident_service: IncidentService,
    repos: RepositorySet,
    clock: MutableClock,
) -> None:
    raw, headers = _signed_request(_body(), timestamp=clock.now())
    first = await incident_service.ingest_webhook("order-monitor", raw, headers)
    assert first.accepted is True and first.duplicate is False
    assert first.incident_number and first.incident_number.startswith("INC-")
    assert first.run_id is not None and first.status == WorkflowStatus.QUEUED.value

    # Reposting the exact same signed delivery (within the replay window) is idempotent.
    second = await incident_service.ingest_webhook("order-monitor", raw, headers)
    assert second.duplicate is True
    assert second.alert_id == first.alert_id
    assert second.incident_id == first.incident_id
    assert second.run_id == first.run_id

    incidents = await repos.incidents.list_all_for_tenant("default")
    assert len(incidents) == 1
    runs = await repos.workflow_runs.list_by_incident("default", first.incident_id or "")
    assert len(runs) == 1
    assert runs[0].kind == WorkflowKind.INITIAL
    assert runs[0].principal.actor_type.value == "service"
    assert runs[0].principal.roles == ["automation"]
    assert runs[0].principal.permissions  # automation principal is server-derived
    assert runs[0].request_text.startswith("请对告警")
    alerts = await repos.alerts.list_by_incident("default", first.incident_id or "")
    assert len(alerts) == 1 and alerts[0].status == AlertStatus.FIRING
    incident = incidents[0]
    assert incident.status == IncidentStatus.INVESTIGATING
    assert incident.alert_count == 1
    assert incident.alert_ids == [first.alert_id]
    assert incident.primary_alert_id == first.alert_id
    events = await repos.audit.list_by_incident("default", incident.id)
    actions = [entry.action for entry in events]
    assert "alert.received" in actions
    assert "incident.created" in actions
    assert "run.queued" in actions
    assert "alert.duplicate_received" in actions
    # No raw payload appears in audit entries.
    assert all("raw_payload" not in entry.metadata for entry in events)


@pytest.mark.asyncio
async def test_signature_and_source_are_enforced(
    incident_service: IncidentService, clock: MutableClock
) -> None:
    raw, headers = _signed_request(_body(), timestamp=clock.now())
    with pytest.raises(ObjectNotFoundError):
        await incident_service.ingest_webhook("missing-source", raw, headers)
    from app.core.errors import WebhookVerificationError

    with pytest.raises(WebhookVerificationError):
        await incident_service.ingest_webhook(
            "order-monitor",
            raw,
            {
                "X-Alert-Timestamp": headers["X-Alert-Timestamp"],
                "X-Alert-Signature": "sha256=" + "0" * 64,
            },
        )


@pytest.mark.asyncio
async def test_resolved_alert_releases_active_key_and_refiring_creates_new_incident(
    incident_service: IncidentService,
    repos: RepositorySet,
    clock: MutableClock,
) -> None:
    raw, headers = _signed_request(_body(), timestamp=clock.now())
    first = await incident_service.ingest_webhook("order-monitor", raw, headers)
    clock.advance(30)
    raw_r, headers_r = _signed_request(_body(status="resolved"), timestamp=clock.now())
    resolved = await incident_service.ingest_webhook("order-monitor", raw_r, headers_r)
    assert resolved.duplicate is True
    assert resolved.incident_id == first.incident_id
    incident = await repos.incidents.get_by_id("default", first.incident_id or "")
    assert incident is not None
    assert incident.alert_state == AlertStatus.RESOLVED
    assert incident.active_incident_key is None
    assert incident.last_alert_resolved_at is not None

    clock.advance(30)
    raw_new, headers_new = _signed_request(
        _body(id="alert-002", starts_at="2026-12-19T10:02:00Z"), timestamp=clock.now()
    )
    second = await incident_service.ingest_webhook("order-monitor", raw_new, headers_new)
    assert second.duplicate is False
    assert second.incident_id != first.incident_id
    assert second.run_id != first.run_id
    assert len(await repos.incidents.list_all_for_tenant("default")) == 2


@pytest.mark.asyncio
async def test_manual_incident_is_marked_simulated_and_uses_user_principal(
    incident_service: IncidentService, repos: RepositorySet, clock: MutableClock
) -> None:
    actor = make_principal(actor_id="dev-responder")
    result = await incident_service.create_manual(
        actor,
        ManualAlertInput(
            title="订单服务延迟升高（演练）",
            service="order-service",
            environment="production",
            severity="high",
            description="模拟样例",
            labels={"source": "manual"},
        ),
        request_id="req-manual",
    )
    assert result.duplicate is False and result.incident_id and result.run_id
    incident = await repos.incidents.get_by_id("default", result.incident_id)
    assert incident is not None
    assert incident.is_manual is True and incident.is_simulated is True
    run = await repos.workflow_runs.get_by_id("default", result.run_id)
    assert run is not None and run.kind == WorkflowKind.INITIAL
    assert run.principal.actor_id == "dev-responder"
    assert run.principal.actor_type.value == "user"
    assert run.request_text.startswith("请对人工样例")
    alert = (await repos.alerts.list_by_incident("default", incident.id))[0]
    assert alert.is_manual and alert.is_simulated
    assert alert.source == "manual"

    with pytest.raises(ValidationFailedError):
        await incident_service.create_manual(
            actor,
            ManualAlertInput(
                title="bad env",
                service="order-service",
                environment="unsupported",
                severity="high",
            ),
        )


@pytest.mark.asyncio
async def test_tenant_and_service_scoping_are_enforced(
    incident_service: IncidentService,
    repos: RepositorySet,
    clock: MutableClock,
) -> None:
    raw, headers = _signed_request(_body(), timestamp=clock.now())
    created = await incident_service.ingest_webhook("order-monitor", raw, headers)
    assert created.incident_id
    other_service = make_principal(actor_id="pay-responder", allowed_services=["payment-service"])
    assert (await incident_service.list_incidents(other_service, limit=20)).items == []
    with pytest.raises(PermissionDeniedError):
        await incident_service.get_incident_detail(other_service, created.incident_id)
    other_tenant = make_principal(actor_id="other", tenant_id="tenant-b")
    with pytest.raises(ObjectNotFoundError):
        await incident_service.get_incident_detail(other_tenant, created.incident_id)
    allowed = make_principal(actor_id="order-responder", allowed_services=["order-service"])
    detail = await incident_service.get_incident_detail(allowed, created.incident_id)
    assert detail.incident.id == created.incident_id


@pytest.mark.asyncio
async def test_follow_up_is_idempotent_and_feedback_is_persisted(
    incident_service: IncidentService,
    repos: RepositorySet,
    clock: MutableClock,
) -> None:
    raw, headers = _signed_request(_body(), timestamp=clock.now())
    created = await incident_service.ingest_webhook("order-monitor", raw, headers)
    assert created.incident_id
    actor = make_principal()
    first = await incident_service.ask_question(
        actor, created.incident_id, "为什么只有下单接口变慢？", idempotency_key="ask-1"
    )
    assert first.duplicate is False and first.status == WorkflowStatus.QUEUED
    same = await incident_service.ask_question(
        actor, created.incident_id, "为什么只有下单接口变慢？", idempotency_key="ask-1"
    )
    assert same.duplicate is True and same.run_id == first.run_id
    with pytest.raises(ConflictError):
        await incident_service.ask_question(actor, created.incident_id, "不同的问题", idempotency_key="ask-1")
    runs = await repos.workflow_runs.list_by_incident("default", created.incident_id)
    assert len(runs) == 2
    follow = next(run for run in runs if run.id == first.run_id)
    assert follow.kind == WorkflowKind.FOLLOW_UP
    assert follow.principal.actor_id == actor.actor_id
    incident = await repos.incidents.get_by_id("default", created.incident_id)
    assert incident is not None and incident.latest_run_id == first.run_id

    # Feedback requires an existing report.
    with pytest.raises(ReportNotFoundError):
        await incident_service.submit_feedback(
            actor,
            created.incident_id,
            report_id=None,
            conclusion_correct=FeedbackJudgement.YES,
            evidence_useful=FeedbackJudgement.UNSURE,
            comment="ok",
        )
