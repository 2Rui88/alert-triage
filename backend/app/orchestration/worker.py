"""Orchestrator worker: durable lease claim, heartbeat, retry and outbox dispatch."""

from __future__ import annotations

import asyncio
import contextlib
import os
import socket
import traceback
from datetime import timedelta

import structlog

from app.core.clock import Clock, SystemClock, ensure_utc
from app.core.errors import WorkflowTransientError
from app.core.ids import new_id
from app.domain.enums import ActorType, IncidentStatus, WorkflowStatus
from app.domain.models import AuditLog, WorkflowRun
from app.domain.ports import AuditRepository, IncidentRepository, WorkflowRunRepository
from app.notifications.service import NotificationService
from app.orchestration.executor import LeaseLostError, OrchestratorExecutor
from app.settings import Settings

logger = structlog.get_logger(__name__)


class OrchestratorWorker:
    def __init__(
        self,
        settings: Settings,
        *,
        runs: WorkflowRunRepository,
        incidents: IncidentRepository,
        audit: AuditRepository,
        executor: OrchestratorExecutor,
        notifications: NotificationService,
        clock: Clock | None = None,
        worker_id: str | None = None,
    ) -> None:
        self.settings = settings
        self._runs = runs
        self._incidents = incidents
        self._audit = audit
        self._executor = executor
        self._notifications = notifications
        self._clock = clock or SystemClock()
        self.worker_id = worker_id or f"{socket.gethostname()}-{os.getpid()}-{new_id()[:8]}"

    async def poll_once(self) -> bool:
        """Dispatch due notifications and execute at most one claimed investigation."""
        await self._dispatch_notifications()
        now = ensure_utc(self._clock.now())
        exhausted = await self._runs.fail_exhausted(now=now, max_attempts=self.settings.worker.max_attempts)
        for failed_run in exhausted:
            await self._mark_exhausted_incident(failed_run, now=now)
        run = await self._runs.claim_next(
            self.worker_id,
            now=now,
            lease_seconds=self.settings.worker.lease_seconds,
            max_attempts=self.settings.worker.max_attempts,
        )
        if run is None:
            return False
        await self._process(run)
        return True

    async def _dispatch_notifications(self) -> None:
        try:
            await self._notifications.dispatch_pending()
        except Exception as exc:  # noqa: BLE001 - notifier failures do not block investigations
            await logger.awarning("notification.dispatch_error", error_type=type(exc).__name__)

    async def _process(self, run: WorkflowRun) -> None:
        if run.lease_epoch <= 0:
            raise RuntimeError("Claimed run has no lease epoch")
        heartbeat = asyncio.create_task(
            self._heartbeat(run),
            name=f"heartbeat:{run.id}",
        )
        try:
            await self._executor.execute(run, worker_id=self.worker_id, lease_epoch=run.lease_epoch)
        except LeaseLostError:
            await logger.awarning("workflow.lease_lost", run_id=run.id, lease_epoch=run.lease_epoch)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - classify and retain the durable run
            await self._retry_or_fail(run, exc)
        finally:
            heartbeat.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await heartbeat

    async def _heartbeat(self, run: WorkflowRun) -> None:
        interval = max(0.01, self.settings.worker.heartbeat_interval_seconds)
        while True:
            await asyncio.sleep(interval)
            now = ensure_utc(self._clock.now())
            renewed = await self._runs.renew_lease(
                run.id,
                worker_id=self.worker_id,
                lease_epoch=run.lease_epoch,
                new_expires_at=now + timedelta(seconds=self.settings.worker.lease_seconds),
                now=now,
            )
            if not renewed:
                return

    async def _retry_or_fail(self, run: WorkflowRun, exc: Exception) -> None:
        now = ensure_utc(self._clock.now())
        transient = isinstance(exc, (WorkflowTransientError, OSError, TimeoutError))
        from app.core.errors import ModelUnavailableError

        transient = transient or isinstance(exc, ModelUnavailableError)
        retryable = transient and run.attempt < self.settings.worker.max_attempts
        changes: dict[str, object] = {
            "error_code": "WORKFLOW_TRANSIENT_ERROR" if transient else "WORKFLOW_INTERNAL_ERROR",
            "error_message": "调查暂时无法完成，将按配置重试" if transient else "调查执行出现内部错误",
            "lease_owner": None,
            "lease_expires_at": None,
        }
        if retryable:
            changes.update(
                {
                    "status": WorkflowStatus.QUEUED.value,
                    "available_at": now + timedelta(seconds=self.settings.worker.retry_backoff_seconds),
                }
            )
        else:
            changes.update(
                {
                    "status": WorkflowStatus.FAILED.value,
                    "finished_at": now,
                    "stop_reason": "retry_exhausted" if transient else "internal_error",
                }
            )
        updated = await self._runs.update_owned(
            run.id,
            worker_id=self.worker_id,
            lease_epoch=run.lease_epoch,
            changes=changes,
            now=now,
        )
        if updated is None:
            await logger.awarning("workflow.retry_update_lease_lost", run_id=run.id)
            return
        await logger.awarning(
            "workflow.execution_failed",
            run_id=run.id,
            error_type=type(exc).__name__,
            retryable=retryable,
            attempt=run.attempt,
            traceback=traceback.format_exc(limit=12),
        )
        if not retryable:
            incident = await self._incidents.get_by_id(run.tenant_id, run.incident_id)
            if incident is not None:
                await self._incidents.update(
                    run.tenant_id,
                    run.incident_id,
                    expected_version=incident.version,
                    changes={"status": IncidentStatus.FAILED.value},
                    now=now,
                )
        await self._audit.append(
            AuditLog(
                id=new_id("aud"),
                tenant_id=run.tenant_id,
                occurred_at=now,
                actor_type=ActorType.AGENT,
                actor_id="orchestrator-worker",
                action="run.requeued" if retryable else "run.failed",
                object_type="workflow_run",
                object_id=run.id,
                incident_id=run.incident_id,
                run_id=run.id,
                trace_id=run.trace_id,
                summary="调查暂时失败并按配置重试" if retryable else "调查失败并保留现场",
                metadata={
                    "error_type": type(exc).__name__,
                    "attempt": run.attempt,
                    "retryable": retryable,
                },
                created_at=now,
                updated_at=now,
            )
        )

    async def _mark_exhausted_incident(self, run: WorkflowRun, *, now) -> None:
        for _ in range(4):
            incident = await self._incidents.get_by_id(run.tenant_id, run.incident_id)
            if incident is None or incident.latest_run_id != run.id:
                return
            updated = await self._incidents.update(
                run.tenant_id,
                run.incident_id,
                expected_version=incident.version,
                changes={"status": IncidentStatus.FAILED.value},
                now=now,
            )
            if updated is not None:
                await self._audit.append(
                    AuditLog(
                        id=new_id("aud"),
                        tenant_id=run.tenant_id,
                        occurred_at=now,
                        actor_type=ActorType.AGENT,
                        actor_id="orchestrator-worker",
                        action="run.retry_exhausted",
                        object_type="workflow_run",
                        object_id=run.id,
                        incident_id=run.incident_id,
                        run_id=run.id,
                        trace_id=run.trace_id,
                        summary="调查租约过期且重试预算耗尽，事件标记失败",
                        metadata={
                            "attempt": run.attempt,
                            "max_attempts": self.settings.worker.max_attempts,
                        },
                        created_at=now,
                        updated_at=now,
                    )
                )
                return

    async def run_forever(self, stop: asyncio.Event | None = None) -> None:
        stop_event = stop or asyncio.Event()
        try:
            while not stop_event.is_set():
                try:
                    worked = await self.poll_once()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - queue polling remains alive
                    await logger.awarning("worker.poll_error", error_type=type(exc).__name__)
                    worked = False
                if not worked:
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(
                            stop_event.wait(),
                            timeout=self.settings.worker.poll_interval_seconds,
                        )
        except asyncio.CancelledError:
            await logger.ainfo("worker.cancelled", worker_id=self.worker_id)
            raise


__all__ = ["OrchestratorWorker"]
