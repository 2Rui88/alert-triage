"""Repository and storage ports consumed by application/domain services.

Implementations live in ``app.infra.repositories``. Capability modules (tools, auth,
orchestration) depend only on these protocols so they can be tested with in-memory
adapters and keep infrastructure concerns out of business code.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, Protocol

from app.domain.enums import NotificationChannel, WorkflowStatus
from app.domain.models import (
    Alert,
    AlertPayload,
    AuditLog,
    BlackboardEntry,
    DiagnosisReport,
    Evidence,
    Feedback,
    Incident,
    Notification,
    Session,
    ToolInvocation,
    WorkflowRun,
)


class AlertRepository(Protocol):
    async def upsert_alert(self, alert: Alert, payload: AlertPayload) -> tuple[Alert, bool]:
        """Insert a new alert/payload pair or idempotently update the existing alert.

        Returns ``(stored_alert, created)``. ``alert_key`` is unique per tenant.
        """

    async def get_by_id(self, tenant_id: str, alert_id: str) -> Alert | None: ...

    async def get_by_key(self, tenant_id: str, alert_key: str) -> Alert | None: ...

    async def attach_to_incident(
        self, tenant_id: str, alert_id: str, incident_id: str, now: datetime
    ) -> Alert | None: ...

    async def list_by_incident(self, tenant_id: str, incident_id: str) -> list[Alert]: ...

    async def count_firing_by_incident(self, tenant_id: str, incident_id: str) -> int: ...

    async def get_payload(self, tenant_id: str, payload_id: str) -> AlertPayload | None: ...


class IncidentRepository(Protocol):
    async def create_if_active_absent(self, incident: Incident) -> tuple[Incident, bool]:
        """Insert a firing incident if its ``active_incident_key`` is not active.

        A duplicate-key race must return the already active incident with ``False``.
        """

    async def insert(self, incident: Incident) -> Incident:
        """Insert an incident without the active-key constraint (manual/simulated incidents)."""

    async def get_by_id(self, tenant_id: str, incident_id: str) -> Incident | None: ...

    async def find_active_by_key(self, tenant_id: str, active_incident_key: str) -> Incident | None: ...

    async def add_alert(
        self,
        tenant_id: str,
        incident_id: str,
        alert_id: str,
        alert_status: str,
        now: datetime,
    ) -> Incident | None: ...

    async def mark_all_alerts_resolved(
        self, tenant_id: str, incident_id: str, now: datetime
    ) -> Incident | None:
        """Mark alert_state resolved and release the active incident key."""

    async def update(
        self,
        tenant_id: str,
        incident_id: str,
        *,
        expected_version: int,
        changes: Mapping[str, Any],
        now: datetime,
    ) -> Incident | None:
        """Optimistically update an incident; returns ``None`` on version conflict/not found."""

    async def list_for_tenant(
        self,
        tenant_id: str,
        *,
        allowed_services: Sequence[str] | None,
        limit: int,
        cursor: str | None = None,
        status: str | None = None,
        service: str | None = None,
        environment: str | None = None,
        severity: str | None = None,
    ) -> tuple[list[Incident], str | None]:
        """Return newest-first incidents and an opaque next cursor."""

    async def list_all_for_tenant(self, tenant_id: str) -> list[Incident]:
        """Unpaginated helper used by services that already bound the result set."""


class WorkflowRunRepository(Protocol):
    async def create_if_absent(self, run: WorkflowRun) -> tuple[WorkflowRun, bool]:
        """Insert by unique ``dedupe_key``; return existing run on conflict."""

    async def get_by_id(self, tenant_id: str, run_id: str) -> WorkflowRun | None: ...

    async def get_by_dedupe_key(self, tenant_id: str, dedupe_key: str) -> WorkflowRun | None: ...

    async def claim_next(
        self,
        worker_id: str,
        *,
        now: datetime,
        lease_seconds: int,
        max_attempts: int,
    ) -> WorkflowRun | None:
        """Atomically claim a queued run or an expired lease; increments attempt and epoch."""

    async def renew_lease(
        self,
        run_id: str,
        *,
        worker_id: str,
        lease_epoch: int,
        new_expires_at: datetime,
        now: datetime,
    ) -> bool: ...

    async def update_owned(
        self,
        run_id: str,
        *,
        worker_id: str,
        lease_epoch: int,
        changes: Mapping[str, Any],
        now: datetime,
    ) -> WorkflowRun | None:
        """Update only if the caller still owns the current lease epoch."""

    async def list_by_incident(
        self, tenant_id: str, incident_id: str, *, limit: int = 50
    ) -> list[WorkflowRun]: ...

    async def fail_exhausted(self, *, now: datetime, max_attempts: int) -> list[WorkflowRun]: ...


class EvidenceRepository(Protocol):
    async def append(self, evidence: Evidence) -> Evidence: ...

    async def get_by_id(self, tenant_id: str, evidence_id: str) -> Evidence | None: ...

    async def get_by_ids(self, tenant_id: str, evidence_ids: Sequence[str]) -> list[Evidence]: ...

    async def list_by_run(self, tenant_id: str, run_id: str) -> list[Evidence]: ...

    async def list_by_incident(self, tenant_id: str, incident_id: str) -> list[Evidence]: ...


class ToolInvocationRepository(Protocol):
    async def append(self, invocation: ToolInvocation) -> ToolInvocation: ...

    async def list_by_run(self, tenant_id: str, run_id: str, *, limit: int = 200) -> list[ToolInvocation]: ...

    async def list_by_incident(
        self, tenant_id: str, incident_id: str, *, limit: int = 500
    ) -> list[ToolInvocation]: ...


class ReportRepository(Protocol):
    async def insert_if_absent(self, report: DiagnosisReport) -> tuple[DiagnosisReport, bool]:
        """Append a report; unique by ``run_id`` so retries return the original report."""

    async def get_by_id(self, tenant_id: str, report_id: str) -> DiagnosisReport | None: ...

    async def get_by_run_id(self, tenant_id: str, run_id: str) -> DiagnosisReport | None: ...

    async def get_latest_by_incident(self, tenant_id: str, incident_id: str) -> DiagnosisReport | None: ...

    async def list_by_incident(
        self, tenant_id: str, incident_id: str, *, limit: int = 50
    ) -> list[DiagnosisReport]: ...


class FeedbackRepository(Protocol):
    async def append(self, feedback: Feedback) -> Feedback: ...

    async def list_by_incident(
        self, tenant_id: str, incident_id: str, *, limit: int = 100
    ) -> list[Feedback]: ...


class NotificationRepository(Protocol):
    async def create_if_absent(self, notification: Notification) -> tuple[Notification, bool]:
        """Insert by unique ``dedupe_key``; return existing notification on conflict."""

    async def get_by_id(self, tenant_id: str, notification_id: str) -> Notification | None: ...

    async def claim_due(
        self,
        *,
        now: datetime,
        lease_until: datetime,
        limit: int,
    ) -> list[Notification]:
        """Claim pending/failed notifications due at ``now`` and increment attempts."""

    async def mark_sent(self, notification_id: str, *, now: datetime) -> Notification | None: ...

    async def mark_failed(
        self,
        notification_id: str,
        *,
        error: str,
        next_attempt_at: datetime | None,
        now: datetime,
    ) -> Notification | None:
        """Set pending+next_attempt_at for retry, or dead_letter when next_attempt_at is None."""

    async def list_recent(
        self,
        tenant_id: str,
        *,
        channel: NotificationChannel,
        limit: int,
    ) -> list[Notification]: ...

    async def mark_read(
        self,
        tenant_id: str,
        notification_id: str,
        *,
        user_id: str,
        now: datetime,
    ) -> Notification | None: ...


class AuditRepository(Protocol):
    async def append(self, entry: AuditLog) -> AuditLog:
        """Append-only; implementations must not expose update/delete operations."""

    async def list_by_incident(
        self, tenant_id: str, incident_id: str, *, limit: int = 500
    ) -> list[AuditLog]: ...


class BlackboardRepository(Protocol):
    async def append(self, entry: BlackboardEntry) -> BlackboardEntry:
        """Append-only; implementations must not expose update/delete operations."""

    async def append_many(self, entries: Sequence[BlackboardEntry]) -> list[BlackboardEntry]: ...

    async def list_by_run(
        self, tenant_id: str, run_id: str, *, limit: int = 500
    ) -> list[BlackboardEntry]: ...


class SessionRepository(Protocol):
    async def create(self, session: Session) -> Session: ...

    async def get_by_token_hash(self, token_hash: str) -> Session | None: ...

    async def update_last_seen(self, session_id: str, *, now: datetime) -> None: ...

    async def delete_by_token_hash(self, token_hash: str) -> bool: ...


class CachePort(Protocol):
    """Minimal text cache used by the tool gateway; failures are never authoritative."""

    async def get(self, key: str) -> str | None: ...

    async def set(self, key: str, value: str, *, ttl_seconds: int) -> None: ...

    async def delete(self, key: str) -> None: ...

    async def increment_window(self, key: str, *, window_seconds: int) -> int | None: ...


class HealthPort(Protocol):
    async def check(self) -> tuple[bool, str | None]: ...


class ReportNotifierPort(Protocol):
    """Notification boundary used by orchestration after a report is persisted."""

    async def notify_report_ready(self, incident: Incident, report: DiagnosisReport) -> None: ...


__all__ = [
    "AlertRepository",
    "AuditRepository",
    "BlackboardRepository",
    "CachePort",
    "EvidenceRepository",
    "FeedbackRepository",
    "HealthPort",
    "IncidentRepository",
    "NotificationRepository",
    "ReportRepository",
    "ReportNotifierPort",
    "SessionRepository",
    "ToolInvocationRepository",
    "WorkflowRunRepository",
    "WorkflowStatus",
]
