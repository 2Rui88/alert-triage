"""Persist triage/handler state and publish a validated investigation result."""

from __future__ import annotations

from collections.abc import Callable

import structlog

from app.core.clock import Clock, ensure_utc
from app.core.ids import new_id
from app.core.redaction_hooks import RedactionHookPipeline
from app.domain.enums import (
    ActorType,
    IncidentStatus,
    WorkflowStatus,
)
from app.domain.models import (
    AuditLog,
    DiagnosisReport,
    Incident,
    WorkflowRun,
)
from app.domain.ports import (
    AlertRepository,
    AuditRepository,
    BlackboardRepository,
    EvidenceRepository,
    IncidentRepository,
    ReportNotifierPort,
    ReportRepository,
    WorkflowRunRepository,
)
from app.domain.tooling import ToolGatewayPort
from app.infra.models.contracts import ModelPort
from app.orchestration.contracts import HandlerContext, HandlerResult
from app.orchestration.dispatcher import Dispatcher, DispatchPlan
from app.orchestration.risk_escalation import apply_risk_escalation
from app.reports.validator import ReportValidator
from app.settings import Settings, load_policy_config
from app.triage.service import TriageService

logger = structlog.get_logger(__name__)


class LeaseLostError(Exception):
    """The worker's lease epoch is no longer authoritative."""


class OrchestratorExecutor:
    def __init__(
        self,
        settings: Settings,
        *,
        incidents: IncidentRepository,
        alerts: AlertRepository,
        runs: WorkflowRunRepository,
        evidence: EvidenceRepository,
        reports: ReportRepository,
        audit: AuditRepository,
        gateway: ToolGatewayPort,
        model: ModelPort,
        validator: ReportValidator,
        clock: Clock,
        notifier: ReportNotifierPort | None = None,
        checkpointer: object | None = None,
        blackboard: BlackboardRepository | None = None,
        redaction_hooks: RedactionHookPipeline | None = None,
    ) -> None:
        self.settings = settings
        self._incidents = incidents
        self._alerts = alerts
        self._runs = runs
        self._evidence = evidence
        self._reports = reports
        self._audit = audit
        self._gateway = gateway
        self._model = model
        self._validator = validator
        self._clock = clock
        self._notifier = notifier
        self._checkpointer = checkpointer
        self._blackboard = blackboard
        self._redaction_hooks = redaction_hooks
        self._triage = TriageService(settings, model=model)
        c1_config = load_policy_config(settings, settings.orchestration.c1_scenarios_path)
        self.dispatcher = Dispatcher(gateway, c1_scenarios=c1_config)

    async def execute(self, run: WorkflowRun, *, worker_id: str, lease_epoch: int) -> WorkflowRun:
        incident = await self._incidents.get_by_id(run.tenant_id, run.incident_id)
        if incident is None:
            raise RuntimeError("Workflow incident disappeared")
        alert = await self._load_primary_alert(incident)
        triage = await self._triage.decide(incident=incident, run=run, alert=alert)
        plan = self.dispatcher.plan(triage.complexity, triage.scenario)
        # A C1 rule with no configured deterministic scenario falls back to C2; keep the
        # persisted decision and handler contract truthful about the effective route.
        if triage.complexity != plan.complexity:
            triage = triage.model_copy(update={"complexity": plan.complexity})
        if triage.requires_clarification:
            plan = DispatchPlan(
                handler=plan.handler,
                complexity=plan.complexity,
                allowed_tools=[],
            )
        now = ensure_utc(self._clock.now())
        changes: dict[str, object] = {
            "status": WorkflowStatus.RUNNING.value,
            "complexity": triage.complexity.value,
            "handler": plan.handler,
            "allowed_tools": plan.allowed_tools,
            "triage": triage.model_dump(mode="python"),
            "started_at": run.started_at or now,
        }
        if triage.requires_clarification:
            clarification = (
                triage.clarification_question or self.settings.orchestration.messages.clarification
            )
            changes.update(
                {
                    "clarification_message": clarification,
                }
            )
        claimed = await self._runs.update_owned(
            run.id,
            worker_id=worker_id,
            lease_epoch=lease_epoch,
            changes=changes,
            now=now,
        )
        if claimed is None:
            raise LeaseLostError("Workflow lease was lost before triage persisted")
        await self._audit_run(claimed, "run.triaged", "完成分诊与只读路径选择", now, plan=plan)

        if triage.requires_clarification:
            result = HandlerResult(
                status=WorkflowStatus.NEEDS_CLARIFICATION,
                stop_reason="needs_clarification",
                clarification_message=changes["clarification_message"],
            )
        else:
            latest_report = await self._reports.get_latest_by_incident(claimed.tenant_id, claimed.incident_id)
            context = HandlerContext(
                settings=self.settings,
                incident=incident,
                run=claimed,
                triage=triage,
                alert=alert,
                gateway=self._gateway,
                validator=self._validator,
                model=self._model,
                evidence=self._evidence,
                clock=self._clock,
                latest_report=latest_report,
                checkpointer=self._checkpointer,
                blackboard=self._blackboard,
                redaction_hooks=self._redaction_hooks,
            )
            result = await self.dispatcher.handle(context, plan)
        return await self._finish(claimed, incident, result, worker_id=worker_id, lease_epoch=lease_epoch)

    async def _finish(
        self,
        run: WorkflowRun,
        incident: Incident,
        result: HandlerResult,
        *,
        worker_id: str,
        lease_epoch: int,
    ) -> WorkflowRun:
        now = ensure_utc(self._clock.now())
        report: DiagnosisReport | None = None
        refreshed_incident: Incident | None = None
        if result.report is not None:
            if result.status == WorkflowStatus.FAILED:
                raise RuntimeError("Failed workflow result must not publish a report")
            report, created = await self._reports.insert_if_absent(result.report)

            def report_changes(current: Incident) -> dict[str, object]:
                changes: dict[str, object] = {
                    "latest_report_id": report.id,
                    "latest_report_status": report.status.value,
                }
                # A follow-up may already have been queued while this run was finishing.
                # The older run still fills the latest report, but must never move the
                # incident's primary run pointer backwards or clear "investigating".
                if current.latest_run_id in {None, run.id}:
                    changes.update(
                        {
                            "latest_run_id": run.id,
                            "status": (
                                IncidentStatus.EVIDENCE_INSUFFICIENT.value
                                if result.status == WorkflowStatus.EVIDENCE_INSUFFICIENT
                                else IncidentStatus.REPORT_READY.value
                            ),
                        }
                    )
                return changes

            refreshed_incident = await self._update_incident(
                incident,
                report_changes,
                now=now,
            )
            if created:
                await self._audit_run(
                    run,
                    "report.published",
                    "发布通过硬校验的诊断报告",
                    now,
                    object_type="report",
                    object_id=report.id,
                    metadata={
                        "report_id": report.id,
                        "report_status": report.status.value,
                        "evidence_ids": result.evidence_ids,
                    },
                )
            if self._notifier is not None:
                try:
                    refreshed = (
                        await self._incidents.get_by_id(incident.tenant_id, incident.id)
                        or refreshed_incident
                        or incident
                    )
                    await self._notifier.notify_report_ready(refreshed, report)
                except Exception as exc:  # noqa: BLE001 - outbox failure never changes report truth
                    logger.warning(
                        "notification.enqueue_failed",
                        incident_id=incident.id,
                        report_id=report.id,
                        error_type=type(exc).__name__,
                    )
        else:
            incident_status = {
                WorkflowStatus.NEEDS_CLARIFICATION: IncidentStatus.NEEDS_CLARIFICATION,
                WorkflowStatus.OUT_OF_SCOPE: IncidentStatus.OUT_OF_SCOPE,
                WorkflowStatus.FAILED: IncidentStatus.FAILED,
                WorkflowStatus.EVIDENCE_INSUFFICIENT: IncidentStatus.EVIDENCE_INSUFFICIENT,
            }.get(result.status, IncidentStatus.OPEN)

            def no_report_changes(current: Incident) -> dict[str, object]:
                if current.latest_run_id not in {None, run.id}:
                    return {}
                return {"latest_run_id": run.id, "status": incident_status.value}

            await self._update_incident(incident, no_report_changes, now=now)
        final_changes: dict[str, object] = {
            "status": result.status.value,
            "report_id": report.id if report else None,
            "evidence_ids": result.evidence_ids,
            "stop_reason": result.stop_reason,
            "clarification_message": result.clarification_message or run.clarification_message,
            "error_code": result.error_code,
            "error_message": None,
            "finished_at": now,
            "usage": result.usage.model_dump(mode="python"),
            "lease_owner": None,
            "lease_expires_at": None,
        }
        if result.escalated_risk is not None and run.triage is not None:
            from app.orchestration.risk_escalation import RiskEscalationResult

            escalated_triage = apply_risk_escalation(
                run.triage,
                RiskEscalationResult(
                    escalated=True,
                    effective_risk=result.escalated_risk,
                    write_intent=result.write_intent_detected or run.triage.write_intent,
                    requires_human_approval=True,
                    execution_permitted=False,
                    reasons=result.escalation_reasons,
                ),
            )
            final_changes["triage"] = escalated_triage.model_dump(mode="python")
            await self._audit_run(
                run,
                "run.risk_escalated",
                "运行中检测到风险升级，已重评估策略并锁定只读边界",
                now,
                metadata={
                    "previous_risk": run.triage.risk.value,
                    "effective_risk": escalated_triage.risk.value,
                    "reasons": result.escalation_reasons,
                },
            )
        updated = await self._runs.update_owned(
            run.id,
            worker_id=worker_id,
            lease_epoch=lease_epoch,
            changes=final_changes,
            now=now,
        )
        if updated is None:
            raise LeaseLostError("Workflow lease was lost before result persisted")
        await self._audit_run(
            updated,
            "run.finished",
            "只读调查结束",
            now,
            metadata={
                "status": result.status.value,
                "stop_reason": result.stop_reason,
                "evidence_ids": result.evidence_ids,
                "report_id": report.id if report else None,
            },
        )
        return updated

    async def _load_primary_alert(self, incident: Incident):
        alert_id = incident.primary_alert_id
        if alert_id is None and incident.alert_ids:
            alert_id = incident.alert_ids[0]
        if alert_id is None:
            return None
        return await self._alerts.get_by_id(incident.tenant_id, alert_id)

    async def _update_incident(
        self,
        incident: Incident,
        changes: dict[str, object] | Callable[[Incident], dict[str, object]],
        *,
        now,
    ) -> Incident:
        for _ in range(5):
            current = await self._incidents.get_by_id(incident.tenant_id, incident.id)
            if current is None:
                raise RuntimeError("Incident disappeared during workflow completion")
            resolved_changes = changes(current) if callable(changes) else changes
            updated = await self._incidents.update(
                incident.tenant_id,
                incident.id,
                expected_version=current.version,
                changes=resolved_changes,
                now=now,
            )
            if updated is not None:
                return updated
        raise RuntimeError("Incident update conflicted repeatedly")

    async def _audit_run(
        self,
        run: WorkflowRun,
        action: str,
        summary: str,
        now,
        *,
        object_type: str = "workflow_run",
        object_id: str | None = None,
        plan: DispatchPlan | None = None,
        metadata: dict | None = None,
    ) -> None:
        details = dict(metadata or {})
        if plan is not None:
            details.update(
                {
                    "handler": plan.handler,
                    "complexity": plan.complexity.value,
                    "allowed_tools": plan.allowed_tools,
                }
            )
        await self._audit.append(
            AuditLog(
                id=new_id("aud"),
                tenant_id=run.tenant_id,
                occurred_at=now,
                actor_type=ActorType.AGENT,
                actor_id="orchestrator-worker",
                action=action,
                object_type=object_type,
                object_id=object_id or run.id,
                incident_id=run.incident_id,
                run_id=run.id,
                trace_id=run.trace_id,
                summary=summary,
                metadata=details,
                created_at=now,
                updated_at=now,
            )
        )


__all__ = ["LeaseLostError", "OrchestratorExecutor"]
