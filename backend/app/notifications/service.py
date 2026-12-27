"""Outbox-backed notification use cases with retry and tenant/service scoping."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta

import structlog

from app.core.clock import Clock
from app.core.errors import ObjectNotFoundError
from app.core.ids import new_id
from app.domain.access import service_in_scope
from app.domain.enums import ActorType, NotificationChannel, NotificationStatus
from app.domain.models import AuditLog, DiagnosisReport, Incident, Notification, PrincipalSnapshot
from app.domain.ports import AuditRepository, IncidentRepository, NotificationRepository
from app.notifications.channels import (
    NotificationChannelPort,
    build_channels,
)
from app.settings import Settings

logger = structlog.get_logger(__name__)


class NotificationService:
    def __init__(
        self,
        settings: Settings,
        *,
        notifications: NotificationRepository,
        incidents: IncidentRepository,
        clock: Clock,
        channels: Mapping[NotificationChannel, NotificationChannelPort] | None = None,
        audit: AuditRepository | None = None,
    ) -> None:
        self._settings = settings
        self._notifications = notifications
        self._incidents = incidents
        self._clock = clock
        self._channels = channels if channels is not None else build_channels(settings, clock=clock)
        self._owns_channels = channels is None
        self._audit = audit

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        notifications: NotificationRepository,
        incidents: IncidentRepository,
        clock: Clock,
        audit: AuditRepository | None = None,
    ) -> NotificationService:
        return cls(
            settings,
            notifications=notifications,
            incidents=incidents,
            clock=clock,
            audit=audit,
        )

    async def notify_report_ready(self, incident: Incident, report: DiagnosisReport) -> list[Notification]:
        """Enqueue one notification per enabled channel (idempotent by report/channel)."""

        now = self._clock.now()
        label = self._settings.notifications.status_labels.get(report.status.value, report.status.value)
        title = self._settings.notifications.title_template.format(
            severity=incident.severity.upper(),
            incident_number=incident.incident_number,
            title=incident.title,
        )
        summary = _truncate(
            report.summary or report.conclusion,
            self._settings.notifications.link.summary_max_chars,
        )
        path_template = self._settings.notifications.link.incident_path_template
        relative_link = path_template.format(incident_id=incident.id)
        created: list[Notification] = []
        for channel in (
            NotificationChannel.IN_APP,
            NotificationChannel.FEISHU,
        ):
            if channel not in self._channels:
                continue
            in_app = channel == NotificationChannel.IN_APP
            notification = Notification(
                id=new_id("ntf"),
                tenant_id=incident.tenant_id,
                incident_id=incident.id,
                incident_number=incident.incident_number,
                report_id=report.id,
                channel=channel,
                title=_truncate(title, 300),
                summary=summary,
                status_label=label,
                link=relative_link,
                dedupe_key=f"report_ready:{incident.tenant_id}:{report.id}:{channel.value}",
                status=NotificationStatus.SENT if in_app else NotificationStatus.PENDING,
                attempts=0,
                next_attempt_at=None if in_app else now,
                sent_at=now if in_app else None,
                created_at=now,
                updated_at=now,
            )
            stored, was_created = await self._notifications.create_if_absent(notification)
            if was_created:
                created.append(stored)
        return created

    async def dispatch_pending(self, *, limit: int | None = None) -> int:
        now = self._clock.now()
        batch_size = limit or self._settings.worker.notifications_batch_size
        lease_until = now + timedelta(seconds=self._settings.worker.notification_lease_seconds)
        claimed = await self._notifications.claim_due(now=now, lease_until=lease_until, limit=batch_size)
        processed = 0
        for notification in claimed:
            processed += 1
            max_attempts = self._max_attempts(notification.channel)
            if notification.attempts > max_attempts:
                await self._notifications.mark_failed(
                    notification.id,
                    error="Maximum delivery attempts exceeded while notification was leased",
                    next_attempt_at=None,
                    now=now,
                )
                continue
            channel = self._channels.get(notification.channel)
            if channel is None:
                await self._notifications.mark_failed(
                    notification.id,
                    error="Notification channel is disabled",
                    next_attempt_at=None,
                    now=now,
                )
                continue
            try:
                await channel.send(notification)
            except Exception as exc:  # noqa: BLE001 - channel failures are isolated and retried
                error_text = str(exc)[:500] or type(exc).__name__
                should_stop = notification.attempts >= max_attempts
                next_attempt = None
                if not should_stop:
                    next_attempt = now + timedelta(seconds=self._retry_delay_seconds(notification))
                await self._notifications.mark_failed(
                    notification.id,
                    error=error_text,
                    next_attempt_at=next_attempt,
                    now=now,
                )
                logger.warning(
                    "notification.delivery_failed",
                    notification_id=notification.id,
                    channel=notification.channel.value,
                    attempts=notification.attempts,
                    dead_letter=should_stop,
                )
                continue
            await self._notifications.mark_sent(notification.id, now=now)
            await self._audit_sent(notification, now)
        return processed

    async def list_notifications(
        self,
        actor: PrincipalSnapshot,
        *,
        limit: int,
        unread_only: bool = False,
    ) -> tuple[list[Notification], int]:
        scan_limit = min(500, max(100, limit * 5))
        recent = await self._notifications.list_recent(
            actor.tenant_id, channel=NotificationChannel.IN_APP, limit=scan_limit
        )
        accessible: list[Notification] = []
        for notification in recent:
            incident = await self._incidents.get_by_id(actor.tenant_id, notification.incident_id)
            if incident is None:
                continue
            if not service_in_scope(actor.allowed_services, incident.service):
                continue
            accessible.append(notification)
        unread = [notification for notification in accessible if actor.actor_id not in notification.read_by]
        items = unread if unread_only else accessible
        return items[:limit], len(unread)

    async def mark_read(self, actor: PrincipalSnapshot, notification_id: str) -> None:
        notification = await self._notifications.get_by_id(actor.tenant_id, notification_id)
        if notification is None or notification.channel != NotificationChannel.IN_APP:
            raise ObjectNotFoundError("Notification not found")
        incident = await self._incidents.get_by_id(actor.tenant_id, notification.incident_id)
        if incident is None or not service_in_scope(actor.allowed_services, incident.service):
            raise ObjectNotFoundError("Notification not found")
        updated = await self._notifications.mark_read(
            actor.tenant_id,
            notification_id,
            user_id=actor.actor_id,
            now=self._clock.now(),
        )
        if updated is None:
            raise ObjectNotFoundError("Notification not found")

    async def aclose(self) -> None:
        if self._owns_channels:
            for channel in self._channels.values():
                close = getattr(channel, "aclose", None)
                if close is not None:
                    await close()

    def _max_attempts(self, channel: NotificationChannel) -> int:
        if channel == NotificationChannel.FEISHU:
            return self._settings.notifications.feishu.max_attempts
        return 1

    def _retry_delay_seconds(self, notification: Notification) -> float:
        base = self._settings.notifications.feishu.base_backoff_seconds
        return base * (2 ** max(0, notification.attempts - 1))

    async def _audit_sent(self, notification: Notification, now: datetime) -> None:
        if self._audit is None:
            return
        try:
            await self._audit.append(
                AuditLog(
                    id=new_id("aud"),
                    tenant_id=notification.tenant_id,
                    occurred_at=now,
                    actor_type=ActorType.SERVICE,
                    actor_id="notification-dispatcher",
                    action="notification.sent",
                    object_type="notification",
                    object_id=notification.id,
                    incident_id=notification.incident_id,
                    summary="已发送站内/飞书通知",
                    metadata={"channel": notification.channel.value},
                    created_at=now,
                    updated_at=now,
                )
            )
        except Exception:  # noqa: BLE001 - audit failures must not trigger a duplicate send
            logger.warning("notification.audit_failed", notification_id=notification.id)


def _truncate(value: str, max_chars: int) -> str:
    text = " ".join(value.split())
    if len(text) <= max_chars:
        return text
    return text[: max(0, max_chars - 1)].rstrip() + "…"


__all__ = ["NotificationService"]
