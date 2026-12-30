from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.core.ids import new_id
from app.domain.enums import (
    AlertStatus,
    IncidentStatus,
    NotificationChannel,
    NotificationStatus,
    ReportStatus,
    WorkflowKind,
    WorkflowStatus,
)
from app.domain.models import (
    Alert,
    AlertPayload,
    AuditLog,
    Claim,
    DiagnosisReport,
    Evidence,
    GeneratedBy,
    Incident,
    Notification,
    ReportValidatorInfo,
    WorkflowRun,
)
from app.infra.migrate import (
    downgrade_database,
    migrations_dir,
    status_database,
    upgrade_database,
)
from app.infra.repositories import RepositorySet
from tests.conftest import make_principal


def _alert(tenant: str = "default", *, status: AlertStatus = AlertStatus.FIRING) -> Alert:
    now = datetime(2026, 12, 19, 10, 0, tzinfo=UTC)
    return Alert(
        id=new_id("alt"),
        tenant_id=tenant,
        source="order-monitor",
        source_alert_id="a-1",
        fingerprint="fp-1",
        alert_key="key-1",
        status=status,
        alert_name="LatencyHigh",
        title="订单延迟升高",
        service="order-service",
        environment="production",
        severity="high",
        starts_at=now - timedelta(minutes=2),
        labels={"team": "order"},
        raw_payload_ref="pl-1",
        payload_hash="hash",
        received_at=now,
        last_received_at=now,
        created_at=now,
        updated_at=now,
        resolved_at=now if status == AlertStatus.RESOLVED else None,
    )


def _payload(alert: Alert) -> AlertPayload:
    return AlertPayload(
        id=alert.raw_payload_ref or "pl-1",
        tenant_id=alert.tenant_id,
        alert_id=alert.id,
        source=alert.source,
        payload={"id": "a-1"},
        payload_hash=alert.payload_hash,
        received_at=alert.received_at,
        created_at=alert.created_at,
    )


def _incident(*, tenant: str = "default", key: str | None = "active-key", number: str = "INC-1") -> Incident:
    now = datetime(2026, 12, 19, 10, 0, tzinfo=UTC)
    return Incident(
        id=new_id("inc"),
        tenant_id=tenant,
        incident_number=number,
        title="订单延迟升高",
        service="order-service",
        environment="production",
        severity="high",
        source="order-monitor",
        fingerprint="fp-1",
        active_incident_key=key,
        first_seen_at=now,
        last_seen_at=now,
        created_at=now,
        updated_at=now,
    )


def _run(
    incident_id: str,
    *,
    dedupe: str = "initial:one",
    status: WorkflowStatus = WorkflowStatus.QUEUED,
    tenant: str = "default",
    available_at: datetime | None = None,
) -> WorkflowRun:
    now = datetime(2026, 12, 19, 10, 0, tzinfo=UTC)
    return WorkflowRun(
        id=new_id("run"),
        tenant_id=tenant,
        incident_id=incident_id,
        kind=WorkflowKind.INITIAL,
        request_text="请排障",
        dedupe_key=dedupe,
        status=status,
        principal=make_principal(tenant_id=tenant),
        available_at=available_at or now,
        created_at=now,
        updated_at=now,
    )


@pytest.mark.asyncio
async def test_migrations_are_idempotent_and_downgradeable(mongo_db: Any) -> None:
    settings = __import__("app.settings", fromlist=["load_settings"]).load_settings("test", environ={})
    versions = migrations_dir(settings)
    # The fixture already applied migrations once.
    assert await upgrade_database(mongo_db, versions_dir=versions) == []
    rows = await status_database(mongo_db, versions_dir=versions)
    assert rows and rows[0]["applied"] is True
    reverted = await downgrade_database(mongo_db, versions_dir=versions)
    assert "0001_initial_indexes" in reverted
    assert "0002_blackboard_entries" in reverted
    assert await upgrade_database(mongo_db, versions_dir=versions) == [
        "0001_initial_indexes",
        "0002_blackboard_entries",
    ]


@pytest.mark.asyncio
async def test_alert_upsert_is_idempotent_and_updates_status(repos: RepositorySet) -> None:
    alert = _alert()
    stored, created = await repos.alerts.upsert_alert(alert, _payload(alert))
    assert created is True and stored.id == alert.id
    duplicate, created_again = await repos.alerts.upsert_alert(alert, _payload(alert))
    assert created_again is False and duplicate.id == alert.id
    resolved = alert.model_copy(update={"status": AlertStatus.RESOLVED, "resolved_at": alert.received_at})
    stored_resolved, created_again = await repos.alerts.upsert_alert(resolved, _payload(alert))
    assert created_again is False
    assert stored_resolved.status == AlertStatus.RESOLVED
    payload = await repos.alerts.get_payload("default", alert.raw_payload_ref or "")
    assert payload is not None and payload.alert_id == alert.id


@pytest.mark.asyncio
async def test_incident_active_key_is_unique_until_resolved(repos: RepositorySet) -> None:
    first = _incident(number="INC-1")
    stored, created = await repos.incidents.create_if_active_absent(first)
    assert created is True
    duplicate, created = await repos.incidents.create_if_active_absent(_incident(number="INC-2"))
    assert created is False and duplicate.id == first.id

    # A manual/closed incident without an active key must not collide.
    manual = await repos.incidents.insert(_incident(key=None, number="INC-3"))
    assert manual.active_incident_key is None
    second_manual = await repos.incidents.insert(_incident(key=None, number="INC-4"))
    assert second_manual.id != manual.id

    now = datetime(2026, 12, 19, 10, 10, tzinfo=UTC)
    resolved = await repos.incidents.mark_all_alerts_resolved("default", first.id, now)
    assert resolved is not None and resolved.active_incident_key is None
    third, created = await repos.incidents.create_if_active_absent(_incident(number="INC-5"))
    assert created is True and third.incident_number == "INC-5"


@pytest.mark.asyncio
async def test_incident_optimistic_update_and_pagination(repos: RepositorySet) -> None:
    base = datetime(2026, 12, 19, 10, 0, tzinfo=UTC)
    for index in range(4):
        incident = _incident(key=None, number=f"INC-{index}")
        incident = incident.model_copy(
            update={
                "id": new_id("inc"),
                "service": "order-service" if index % 2 == 0 else "payment-service",
                "created_at": base + timedelta(minutes=index),
                "updated_at": base + timedelta(minutes=index),
            }
        )
        await repos.incidents.insert(incident)
    first_page, cursor = await repos.incidents.list_for_tenant("default", allowed_services=None, limit=2)
    assert len(first_page) == 2 and cursor
    assert first_page[0].incident_number == "INC-3"
    second_page, cursor2 = await repos.incidents.list_for_tenant(
        "default", allowed_services=None, limit=2, cursor=cursor
    )
    assert [item.incident_number for item in second_page] == ["INC-1", "INC-0"]
    assert cursor2 is None
    scoped, _ = await repos.incidents.list_for_tenant(
        "default", allowed_services=["payment-service"], limit=10
    )
    assert {item.service for item in scoped} == {"payment-service"}

    target = first_page[0]
    updated = await repos.incidents.update(
        "default",
        target.id,
        expected_version=target.version,
        changes={"status": IncidentStatus.REPORT_READY.value, "latest_report_id": "rep-1"},
        now=base + timedelta(hours=1),
    )
    assert updated is not None and updated.status == IncidentStatus.REPORT_READY
    conflict = await repos.incidents.update(
        "default",
        target.id,
        expected_version=target.version,
        changes={"status": IncidentStatus.FAILED.value},
        now=base + timedelta(hours=2),
    )
    assert conflict is None


@pytest.mark.asyncio
async def test_workflow_claim_lease_and_fencing(repos: RepositorySet) -> None:
    incident = await repos.incidents.insert(_incident(key=None, number="INC-W"))
    base = datetime(2026, 12, 19, 10, 0, tzinfo=UTC)
    run1 = _run(incident.id, dedupe="initial:1", available_at=base)
    stored, created = await repos.workflow_runs.create_if_absent(run1)
    assert created is True
    duplicate, created = await repos.workflow_runs.create_if_absent(
        _run(incident.id, dedupe="initial:1", available_at=base)
    )
    assert created is False and duplicate.id == stored.id

    claimed = await repos.workflow_runs.claim_next("worker-a", now=base, lease_seconds=10, max_attempts=3)
    assert claimed is not None and claimed.id == run1.id and claimed.attempt == 1
    assert claimed.lease_owner == "worker-a" and claimed.lease_epoch == 1
    assert (
        await repos.workflow_runs.claim_next("worker-b", now=base, lease_seconds=10, max_attempts=3) is None
    )
    renewed = await repos.workflow_runs.renew_lease(
        run1.id,
        worker_id="worker-a",
        lease_epoch=1,
        new_expires_at=base + timedelta(seconds=20),
        now=base + timedelta(seconds=5),
    )
    assert renewed is True
    # A stale owner/epoch cannot renew or complete.
    assert (
        await repos.workflow_runs.renew_lease(
            run1.id,
            worker_id="worker-b",
            lease_epoch=1,
            new_expires_at=base + timedelta(seconds=30),
            now=base + timedelta(seconds=6),
        )
        is False
    )
    # After expiry another worker takes over, incrementing epoch and attempt.
    claimed_b = await repos.workflow_runs.claim_next(
        "worker-b", now=base + timedelta(seconds=21), lease_seconds=10, max_attempts=3
    )
    assert claimed_b is not None and claimed_b.lease_owner == "worker-b"
    assert claimed_b.lease_epoch == 2 and claimed_b.attempt == 2
    stale_update = await repos.workflow_runs.update_owned(
        run1.id,
        worker_id="worker-a",
        lease_epoch=1,
        changes={"status": WorkflowStatus.COMPLETED.value},
        now=base + timedelta(seconds=22),
    )
    assert stale_update is None
    done = await repos.workflow_runs.update_owned(
        run1.id,
        worker_id="worker-b",
        lease_epoch=2,
        changes={
            "status": WorkflowStatus.COMPLETED.value,
            "lease_owner": None,
            "lease_expires_at": None,
        },
        now=base + timedelta(seconds=23),
    )
    assert done is not None and done.status == WorkflowStatus.COMPLETED


@pytest.mark.asyncio
async def test_evidence_report_and_audit_are_append_only(repos: RepositorySet) -> None:
    now = datetime(2026, 12, 19, 10, 0, tzinfo=UTC)
    evidence = Evidence(
        id=new_id("ev"),
        tenant_id="default",
        incident_id="inc-1",
        run_id="run-1",
        tool_invocation_id="inv-1",
        source_system="fixture",
        tool_name="fixture.evidence_search",
        tool_version="1.0.0",
        service="order-service",
        environment="production",
        resource="fixture/evidence",
        resource_version="sha256:abc",
        query={"service": "order-service"},
        observed_at=now,
        excerpt="超时配置被修改",
        content="超时配置被修改",
        content_hash="hash",
        classification="internal",
        is_simulated=True,
        created_at=now,
        updated_at=now,
    )
    assert (await repos.evidence.append(evidence)).id == evidence.id
    assert len(await repos.evidence.get_by_ids("default", [evidence.id, "missing"])) == 1
    assert await repos.evidence.get_by_ids("other", [evidence.id]) == []

    report = DiagnosisReport(
        id=new_id("rep"),
        tenant_id="default",
        incident_id="inc-1",
        run_id="run-1",
        status=ReportStatus.INSUFFICIENT_EVIDENCE,
        summary="证据不足",
        conclusion="无法确认",
        causal_chain=[Claim(claim="配置变更", evidence_ids=[evidence.id])],
        validator=ReportValidatorInfo(version="phase1"),
        generated_by=GeneratedBy(model="test", prompt_version="test"),
        evidence_ids=[evidence.id],
        created_at=now,
        updated_at=now,
    )
    stored, created = await repos.reports.insert_if_absent(report)
    assert created is True
    same, created_again = await repos.reports.insert_if_absent(
        report.model_copy(update={"id": new_id("rep")})
    )
    assert created_again is False and same.id == stored.id

    audit = AuditLog(
        id=new_id("aud"),
        tenant_id="default",
        occurred_at=now,
        actor_type="service",
        actor_id="test",
        action="test.event",
        object_type="incident",
        object_id="inc-1",
        incident_id="inc-1",
        created_at=now,
        updated_at=now,
    )
    await repos.audit.append(audit)
    entries = await repos.audit.list_by_incident("default", "inc-1")
    assert [entry.id for entry in entries] == [audit.id]
    # Append-only repositories deliberately expose no update/delete API for these collections.
    assert not hasattr(repos.audit, "update")
    assert not hasattr(repos.evidence, "delete")
    assert not hasattr(repos.reports, "update")


@pytest.mark.asyncio
async def test_notification_claim_retry_and_dedup(repos: RepositorySet) -> None:
    now = datetime(2026, 12, 19, 10, 0, tzinfo=UTC)
    notification = Notification(
        id=new_id("ntf"),
        tenant_id="default",
        incident_id="inc-1",
        incident_number="INC-1",
        report_id="rep-1",
        channel=NotificationChannel.FEISHU,
        title="告警报告",
        summary="摘要",
        status_label="已确认",
        link="/incidents/inc-1",
        dedupe_key="report_ready:default:rep-1:feishu",
        next_attempt_at=now,
        created_at=now,
        updated_at=now,
    )
    stored, created = await repos.notifications.create_if_absent(notification)
    assert created is True
    _, created_again = await repos.notifications.create_if_absent(
        notification.model_copy(update={"id": new_id("ntf")})
    )
    assert created_again is False
    claimed = await repos.notifications.claim_due(now=now, lease_until=now + timedelta(seconds=30), limit=10)
    assert len(claimed) == 1 and claimed[0].attempts == 1
    assert claimed[0].status == NotificationStatus.SENDING
    assert (
        await repos.notifications.claim_due(
            now=now + timedelta(seconds=2),
            lease_until=now + timedelta(seconds=32),
            limit=10,
        )
        == []
    )
    failed = await repos.notifications.mark_failed(
        stored.id,
        error="temporary",
        next_attempt_at=now + timedelta(seconds=5),
        now=now + timedelta(seconds=3),
    )
    assert failed is not None and failed.status == NotificationStatus.PENDING
    reclaimed = await repos.notifications.claim_due(
        now=now + timedelta(seconds=6),
        lease_until=now + timedelta(seconds=36),
        limit=10,
    )
    assert len(reclaimed) == 1 and reclaimed[0].attempts == 2
    sent = await repos.notifications.mark_sent(stored.id, now=now + timedelta(seconds=7))
    assert sent is not None and sent.status == NotificationStatus.SENT
    read = await repos.notifications.mark_read(
        "default", stored.id, user_id="user-1", now=now + timedelta(seconds=8)
    )
    assert read is not None and read.read_by == ["user-1"]
