"""Phase 1 incident use cases.

The service owns alert ingestion idempotency, incident lifecycle transitions, follow-up
question intake and feedback capture. It never runs investigations synchronously; it only
enqueues durable ``WorkflowRun`` records for the orchestrator worker.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from app.core.clock import Clock
from app.core.errors import (
    ConflictError,
    ObjectNotFoundError,
    ReportNotFoundError,
    ValidationFailedError,
)
from app.core.hashing import sha256_json, sha256_text
from app.core.ids import new_id
from app.domain.access import require_incident_access
from app.domain.enums import (
    AlertStatus,
    FeedbackJudgement,
    IncidentStatus,
    WorkflowKind,
    WorkflowStatus,
)
from app.domain.models import (
    Alert,
    AlertPayload,
    AuditLog,
    DiagnosisReport,
    Evidence,
    Feedback,
    Incident,
    PrincipalSnapshot,
    WorkflowRun,
)
from app.domain.ports import (
    AlertRepository,
    AuditRepository,
    EvidenceRepository,
    FeedbackRepository,
    IncidentRepository,
    ReportRepository,
    WorkflowRunRepository,
)
from app.incidents.alert_sources import (
    AlertSourceRegistry,
    AlertTrigger,
    parse_alert_trigger,
    parse_raw_json,
    verify_webhook_signature,
)
from app.incidents.models import (
    AlertIngestResult,
    FeedbackSubmissionResult,
    IncidentDetail,
    IncidentPage,
    ManualAlertInput,
    QuestionSubmissionResult,
)
from app.settings import Settings

AutomationPrincipalFactory = Callable[[str], PrincipalSnapshot]


class IncidentService:
    def __init__(
        self,
        settings: Settings,
        *,
        alerts: AlertRepository,
        incidents: IncidentRepository,
        workflow_runs: WorkflowRunRepository,
        reports: ReportRepository,
        feedback: FeedbackRepository,
        evidence: EvidenceRepository,
        audit: AuditRepository,
        alert_sources: AlertSourceRegistry,
        clock: Clock,
        automation_principal_factory: AutomationPrincipalFactory,
    ) -> None:
        self._settings = settings
        self._alerts = alerts
        self._incidents = incidents
        self._runs = workflow_runs
        self._reports = reports
        self._feedback = feedback
        self._evidence = evidence
        self._audit_repo = audit
        self._sources = alert_sources
        self._clock = clock
        self._automation_principal_factory = automation_principal_factory

    # ------------------------------------------------------------------ ingestion

    async def ingest_webhook(
        self,
        source_name: str,
        raw_body: bytes,
        headers: Mapping[str, str],
        *,
        request_id: str | None = None,
    ) -> AlertIngestResult:
        source = self._sources.get(source_name)
        if source is None:
            raise ObjectNotFoundError("Unknown alert source")
        now = self._clock.now()
        verify_webhook_signature(source, headers, raw_body, now=now)
        payload = parse_raw_json(raw_body)
        trigger = parse_alert_trigger(source, payload, now=now)
        principal = self._automation_principal_factory(trigger.tenant_id)
        return await self._ingest_trigger(trigger, principal=principal, now=now, request_id=request_id)

    async def create_manual(
        self,
        actor: PrincipalSnapshot,
        data: ManualAlertInput,
        *,
        request_id: str | None = None,
    ) -> AlertIngestResult:
        now = self._clock.now()
        environment = data.environment.strip().lower()
        severity = data.severity.strip().lower()
        if environment not in self._settings.alerts.manual_allowed_environments:
            raise ValidationFailedError("Environment is not allowed for manual samples")
        if severity not in self._settings.alerts.manual_allowed_severities:
            raise ValidationFailedError("Severity is not allowed for manual samples")
        starts_at = data.starts_at or now
        if starts_at.tzinfo is None:
            starts_at = starts_at.replace(tzinfo=UTC)
        starts_at = starts_at.astimezone(UTC)
        if starts_at > now + timedelta(minutes=5):
            raise ValidationFailedError("starts_at is too far in the future")
        fingerprint = f"manual:{new_id()}"
        raw_payload = data.model_dump(mode="json")
        trigger = AlertTrigger(
            tenant_id=actor.tenant_id,
            source=self._settings.alerts.manual_source,
            source_alert_id=new_id("manual"),
            fingerprint=fingerprint,
            status=AlertStatus.FIRING,
            alert_name=(data.alert_name or self._settings.alerts.manual_alert_name).strip(),
            title=data.title.strip(),
            description=data.description.strip() if data.description else None,
            service=data.service.strip(),
            environment=environment,
            severity=severity,
            starts_at=starts_at,
            labels={str(k): str(v) for k, v in data.labels.items()},
            raw_payload=raw_payload,
            is_manual=True,
            is_simulated=True,
        )
        return await self._ingest_trigger(trigger, principal=actor, now=now, request_id=request_id)

    async def _ingest_trigger(
        self,
        trigger: AlertTrigger,
        *,
        principal: PrincipalSnapshot,
        now: datetime,
        request_id: str | None,
    ) -> AlertIngestResult:
        tenant_id = trigger.tenant_id
        alert_key = self._alert_key(trigger)
        alert_id = new_id("alt")
        payload_id = new_id("pl")
        alert = Alert(
            id=alert_id,
            tenant_id=tenant_id,
            source=trigger.source,
            source_alert_id=trigger.source_alert_id,
            fingerprint=trigger.fingerprint,
            alert_key=alert_key,
            status=trigger.status,
            alert_name=trigger.alert_name,
            title=trigger.title,
            description=trigger.description,
            service=trigger.service,
            environment=trigger.environment,
            severity=trigger.severity,
            starts_at=trigger.starts_at,
            labels=trigger.labels,
            raw_payload_ref=payload_id,
            payload_hash=sha256_json(trigger.raw_payload),
            received_at=now,
            last_received_at=now,
            resolved_at=now if trigger.status == AlertStatus.RESOLVED else None,
            is_manual=trigger.is_manual,
            is_simulated=trigger.is_simulated,
            created_at=now,
            updated_at=now,
        )
        payload = AlertPayload(
            id=payload_id,
            tenant_id=tenant_id,
            alert_id=alert_id,
            source=trigger.source,
            payload=trigger.raw_payload,
            payload_hash=alert.payload_hash,
            received_at=now,
            created_at=now,
        )
        stored_alert, created = await self._alerts.upsert_alert(alert, payload)
        request_id = request_id or new_id("req")

        if trigger.status == AlertStatus.RESOLVED:
            return await self._handle_resolved_alert(
                stored_alert,
                trigger=trigger,
                principal=principal,
                now=now,
                created=created,
                request_id=request_id,
            )

        if not created:
            await self._audit(
                principal=principal,
                action="alert.duplicate_received",
                object_type="alert",
                object_id=stored_alert.id,
                tenant_id=tenant_id,
                incident_id=stored_alert.incident_id,
                summary="收到重复告警，已幂等处理",
                metadata={"alert_key": alert_key, "source": trigger.source},
                now=now,
                request_id=request_id,
            )
            if stored_alert.incident_id:
                incident = await self._incidents.get_by_id(tenant_id, stored_alert.incident_id)
                if incident is not None:
                    run = await self._ensure_initial_run(incident, trigger, principal, now)
                    incident = await self._incidents.get_by_id(tenant_id, incident.id) or incident
                    return self._ingest_result(
                        stored_alert,
                        incident=incident,
                        run=run,
                        duplicate=True,
                        status=run.status.value if run else stored_alert.status.value,
                    )
            # An orphaned firing alert: recover by ensuring its incident exists.
            incident, run, _ = await self._ensure_firing_incident(
                stored_alert,
                trigger=trigger,
                principal=principal,
                now=now,
                new_alert=False,
                request_id=request_id,
            )
            return self._ingest_result(
                stored_alert,
                incident=incident,
                run=run,
                duplicate=True,
                status=run.status.value if run else stored_alert.status.value,
            )

        incident, run, created_incident = await self._ensure_firing_incident(
            stored_alert,
            trigger=trigger,
            principal=principal,
            now=now,
            new_alert=True,
            request_id=request_id,
        )
        return self._ingest_result(
            stored_alert,
            incident=incident,
            run=run,
            duplicate=False,
            status=run.status.value if run else "queued",
        )

    async def _ensure_firing_incident(
        self,
        alert: Alert,
        *,
        trigger: AlertTrigger,
        principal: PrincipalSnapshot,
        now: datetime,
        new_alert: bool,
        request_id: str,
    ) -> tuple[Incident, WorkflowRun | None, bool]:
        tenant_id = trigger.tenant_id
        active_key = self._active_incident_key(trigger)
        incident = await self._incidents.find_active_by_key(tenant_id, active_key)
        created_incident = False
        if incident is None:
            candidate = self._new_incident(trigger, active_key=active_key, now=now)
            incident, created_incident = await self._incidents.create_if_active_absent(candidate)
        if incident is None:
            raise RuntimeError("Failed to create or load active incident")
        if created_incident or new_alert or alert.incident_id is None:
            incident = (
                await self._incidents.add_alert(
                    tenant_id,
                    incident.id,
                    alert.id,
                    alert.status.value,
                    now,
                )
                or incident
            )
        await self._alerts.attach_to_incident(tenant_id, alert.id, incident.id, now)
        if created_incident:
            await self._audit(
                principal=principal,
                action="incident.created",
                object_type="incident",
                object_id=incident.id,
                tenant_id=tenant_id,
                incident_id=incident.id,
                summary="新建故障事件",
                metadata={
                    "incident_number": incident.incident_number,
                    "service": incident.service,
                    "environment": incident.environment,
                },
                now=now,
                request_id=request_id,
            )
        await self._audit(
            principal=principal,
            action="alert.received",
            object_type="alert",
            object_id=alert.id,
            tenant_id=tenant_id,
            incident_id=incident.id,
            summary="收到外部告警" if not trigger.is_manual else "创建人工演练告警",
            metadata={
                "source": trigger.source,
                "alert_name": trigger.alert_name,
                "service": trigger.service,
                "environment": trigger.environment,
                "severity": trigger.severity,
                "is_manual": trigger.is_manual,
            },
            now=now,
            request_id=request_id,
        )
        run = await self._ensure_initial_run(incident, trigger, principal, now)
        refreshed = await self._incidents.get_by_id(tenant_id, incident.id)
        return refreshed or incident, run, created_incident

    async def _handle_resolved_alert(
        self,
        alert: Alert,
        *,
        trigger: AlertTrigger,
        principal: PrincipalSnapshot,
        now: datetime,
        created: bool,
        request_id: str,
    ) -> AlertIngestResult:
        tenant_id = trigger.tenant_id
        active_key = self._active_incident_key(trigger)
        incident: Incident | None = None
        if alert.incident_id:
            incident = await self._incidents.get_by_id(tenant_id, alert.incident_id)
        if incident is None:
            incident = await self._incidents.find_active_by_key(tenant_id, active_key)
        if incident is None:
            await self._audit(
                principal=principal,
                action="alert.duplicate_received" if not created else "alert.received",
                object_type="alert",
                object_id=alert.id,
                tenant_id=tenant_id,
                incident_id=None,
                summary="收到恢复通知，未找到对应活动事件",
                metadata={"source": trigger.source, "status": AlertStatus.RESOLVED.value},
                now=now,
                request_id=request_id,
            )
            return self._ingest_result(
                alert,
                incident=None,
                run=None,
                duplicate=not created,
                status=AlertStatus.RESOLVED.value,
            )
        await self._audit(
            principal=principal,
            action="alert.duplicate_received" if not created else "alert.received",
            object_type="alert",
            object_id=alert.id,
            tenant_id=tenant_id,
            incident_id=incident.id,
            summary="收到恢复通知",
            metadata={"source": trigger.source, "status": AlertStatus.RESOLVED.value},
            now=now,
            request_id=request_id,
        )
        if created or alert.incident_id is None:
            incident = (
                await self._incidents.add_alert(
                    tenant_id,
                    incident.id,
                    alert.id,
                    alert.status.value,
                    now,
                )
                or incident
            )
            await self._alerts.attach_to_incident(tenant_id, alert.id, incident.id, now)
        if incident.active_incident_key is not None:
            firing_count = await self._alerts.count_firing_by_incident(tenant_id, incident.id)
            if firing_count == 0:
                incident = (
                    await self._incidents.mark_all_alerts_resolved(tenant_id, incident.id, now) or incident
                )
                await self._audit(
                    principal=principal,
                    action="incident.alert_resolved",
                    object_type="incident",
                    object_id=incident.id,
                    tenant_id=tenant_id,
                    incident_id=incident.id,
                    summary="告警恢复，事件解除活动告警标记",
                    metadata={"alert_id": alert.id},
                    now=now,
                    request_id=request_id,
                )
        run = await self._ensure_initial_run(incident, trigger, principal, now)
        refreshed = await self._incidents.get_by_id(tenant_id, incident.id) or incident
        return self._ingest_result(
            alert,
            incident=refreshed,
            run=run,
            duplicate=not created,
            status=run.status.value if run else AlertStatus.RESOLVED.value,
        )

    # ------------------------------------------------------------------ queries

    async def list_incidents(
        self,
        actor: PrincipalSnapshot,
        *,
        limit: int,
        cursor: str | None = None,
        status: str | None = None,
        service: str | None = None,
        environment: str | None = None,
        severity: str | None = None,
    ) -> IncidentPage:
        incidents, next_cursor = await self._incidents.list_for_tenant(
            actor.tenant_id,
            allowed_services=actor.allowed_services,
            limit=limit,
            cursor=cursor,
            status=status,
            service=service,
            environment=environment,
            severity=severity,
        )
        return IncidentPage(items=incidents, next_cursor=next_cursor)

    async def get_incident_detail(self, actor: PrincipalSnapshot, incident_id: str) -> IncidentDetail:
        incident = await self._load_incident(actor, incident_id)
        latest_run = await self._load_latest_run(actor.tenant_id, incident)
        report = await self._load_latest_report(actor.tenant_id, incident)
        return IncidentDetail(incident=incident, latest_run=latest_run, report=report)

    async def get_report(self, actor: PrincipalSnapshot, incident_id: str) -> DiagnosisReport:
        incident = await self._load_incident(actor, incident_id)
        report = await self._load_latest_report(actor.tenant_id, incident)
        if report is None:
            raise ReportNotFoundError("No report is available for this incident")
        return report

    async def get_report_evidence(
        self, actor: PrincipalSnapshot, incident_id: str, report: DiagnosisReport
    ) -> list[Evidence]:
        """Load the immutable evidence referenced by a report.

        Every reference must belong to the same tenant/incident; a mismatch is treated as
        missing evidence rather than exposed.
        """

        incident = await self._load_incident(actor, incident_id)
        if report.incident_id != incident.id or report.tenant_id != actor.tenant_id:
            raise ObjectNotFoundError("Report not found for this incident")
        all_ids: list[str] = list(report.evidence_ids)
        for claim in report.causal_chain:
            all_ids.extend(claim.evidence_ids)
        for exclusion in report.exclusions:
            all_ids.extend(exclusion.evidence_ids)
        referenced = list(dict.fromkeys(all_ids))
        evidence = await self._evidence.get_by_ids(actor.tenant_id, referenced)
        by_id = {item.id: item for item in evidence}
        ordered: list[Evidence] = []
        for evidence_id in referenced:
            item = by_id.get(evidence_id)
            if item is None or item.incident_id != incident.id:
                raise ObjectNotFoundError("Referenced evidence not found")
            ordered.append(item)
        return ordered

    async def get_evidence(self, actor: PrincipalSnapshot, incident_id: str, evidence_id: str) -> Evidence:
        incident = await self._load_incident(actor, incident_id)
        evidence = await self._evidence.get_by_id(actor.tenant_id, evidence_id)
        if evidence is None or evidence.incident_id != incident.id:
            raise ObjectNotFoundError("Evidence not found")
        return evidence

    async def get_timeline(self, actor: PrincipalSnapshot, incident_id: str) -> list[AuditLog]:
        incident = await self._load_incident(actor, incident_id)
        return await self._audit_repo.list_by_incident(actor.tenant_id, incident.id)

    # ------------------------------------------------------------------ follow-up / feedback

    async def ask_question(
        self,
        actor: PrincipalSnapshot,
        incident_id: str,
        question: str,
        *,
        idempotency_key: str | None = None,
        request_id: str | None = None,
    ) -> QuestionSubmissionResult:
        incident = await self._load_incident(actor, incident_id)
        question = question.strip()
        if not question:
            raise ValidationFailedError("Question must not be empty")
        now = self._clock.now()
        if idempotency_key:
            dedupe_key = f"question:{incident.id}:{actor.actor_id}:{sha256_text(idempotency_key)}"
        else:
            dedupe_key = f"question:{incident.id}:{new_id('q')}"
        run = WorkflowRun(
            id=new_id("run"),
            tenant_id=actor.tenant_id,
            incident_id=incident.id,
            kind=WorkflowKind.FOLLOW_UP,
            request_text=question,
            dedupe_key=dedupe_key,
            status=WorkflowStatus.QUEUED,
            principal=actor,
            available_at=now,
            trace_id=new_id("trace"),
            created_at=now,
            updated_at=now,
        )
        stored_run, created = await self._runs.create_if_absent(run)
        if not created:
            if stored_run.principal.actor_id != actor.actor_id:
                raise ConflictError("Idempotency key was already used by another requester")
            if stored_run.request_text != question:
                raise ConflictError("Idempotency key was already used with a different question")
            return QuestionSubmissionResult(run_id=stored_run.id, status=stored_run.status, duplicate=True)
        request_id = request_id or new_id("req")
        await self._update_incident(
            actor.tenant_id,
            incident.id,
            {
                "latest_run_id": stored_run.id,
                "status": IncidentStatus.INVESTIGATING.value,
            },
            now=now,
        )
        await self._audit(
            principal=actor,
            action="question.submitted",
            object_type="incident",
            object_id=incident.id,
            tenant_id=actor.tenant_id,
            incident_id=incident.id,
            run_id=stored_run.id,
            trace_id=stored_run.trace_id,
            summary="收到追问，已排队继续调查",
            metadata={"run_id": stored_run.id},
            now=now,
            request_id=request_id,
        )
        await self._audit(
            principal=actor,
            action="run.queued",
            object_type="workflow_run",
            object_id=stored_run.id,
            tenant_id=actor.tenant_id,
            incident_id=incident.id,
            run_id=stored_run.id,
            trace_id=stored_run.trace_id,
            summary="只读调查任务进入队列",
            metadata={"kind": WorkflowKind.FOLLOW_UP.value},
            now=now,
            request_id=request_id,
        )
        return QuestionSubmissionResult(run_id=stored_run.id, status=stored_run.status)

    async def submit_feedback(
        self,
        actor: PrincipalSnapshot,
        incident_id: str,
        *,
        report_id: str | None,
        conclusion_correct: FeedbackJudgement,
        evidence_useful: FeedbackJudgement,
        comment: str | None,
        request_id: str | None = None,
    ) -> FeedbackSubmissionResult:
        incident = await self._load_incident(actor, incident_id)
        if report_id:
            report = await self._reports.get_by_id(actor.tenant_id, report_id)
            if report is None or report.incident_id != incident.id:
                raise ReportNotFoundError("Report not found for this incident")
        else:
            report = await self._load_latest_report(actor.tenant_id, incident)
            if report is None:
                raise ReportNotFoundError("No report is available for feedback")
        now = self._clock.now()
        conclusion_correct = FeedbackJudgement(conclusion_correct)
        evidence_useful = FeedbackJudgement(evidence_useful)
        feedback = Feedback(
            id=new_id("fb"),
            tenant_id=actor.tenant_id,
            incident_id=incident.id,
            report_id=report.id if report else None,
            user_id=actor.actor_id,
            conclusion_correct=conclusion_correct,
            evidence_useful=evidence_useful,
            comment=comment.strip() if comment and comment.strip() else None,
            created_at=now,
            updated_at=now,
        )
        await self._feedback.append(feedback)
        await self._audit(
            principal=actor,
            action="feedback.submitted",
            object_type="report",
            object_id=feedback.report_id or incident.id,
            tenant_id=actor.tenant_id,
            incident_id=incident.id,
            run_id=None,
            summary="收到报告反馈",
            metadata={
                "feedback_id": feedback.id,
                "conclusion_correct": conclusion_correct.value,
                "evidence_useful": evidence_useful.value,
            },
            now=now,
            request_id=request_id or new_id("req"),
        )
        return FeedbackSubmissionResult(id=feedback.id)

    # ------------------------------------------------------------------ internal helpers

    def _alert_key(self, trigger: AlertTrigger) -> str:
        if trigger.source_alert_id:
            basis = f"{trigger.tenant_id}|{trigger.source}|{trigger.source_alert_id}|{trigger.fingerprint}"
        else:
            basis = f"{trigger.tenant_id}|{trigger.source}|{trigger.fingerprint}"
        return sha256_text(basis)

    def _active_incident_key(self, trigger: AlertTrigger) -> str:
        return sha256_text(f"{trigger.tenant_id}|{trigger.source}|{trigger.fingerprint}")

    def _new_incident(self, trigger: AlertTrigger, *, active_key: str, now: datetime) -> Incident:
        date_part = now.astimezone(UTC).strftime("%Y%m%d")
        incident_id = new_id("inc")
        number = f"{self._settings.alerts.incident_number_prefix}-{date_part}-{secrets.token_hex(4).upper()}"
        return Incident(
            id=incident_id,
            tenant_id=trigger.tenant_id,
            incident_number=number,
            title=trigger.title,
            description=trigger.description,
            service=trigger.service,
            environment=trigger.environment,
            severity=trigger.severity,
            status=IncidentStatus.OPEN,
            source=trigger.source,
            fingerprint=trigger.fingerprint,
            alert_state=AlertStatus.FIRING,
            active_incident_key=active_key,
            alert_ids=[],
            alert_count=0,
            primary_alert_id=None,
            is_manual=trigger.is_manual,
            is_simulated=trigger.is_simulated,
            first_seen_at=min(trigger.starts_at, now),
            last_seen_at=now,
            created_at=now,
            updated_at=now,
        )

    async def _ensure_initial_run(
        self,
        incident: Incident,
        trigger: AlertTrigger,
        principal: PrincipalSnapshot,
        now: datetime,
    ) -> WorkflowRun:
        dedupe_key = f"initial:{incident.id}"
        existing = await self._runs.get_by_dedupe_key(incident.tenant_id, dedupe_key)
        if existing is not None:
            if incident.latest_run_id != existing.id:
                await self._update_incident(
                    incident.tenant_id,
                    incident.id,
                    {
                        "latest_run_id": existing.id,
                        "status": IncidentStatus.INVESTIGATING.value,
                    },
                    now=now,
                )
            return existing
        template = (
            self._settings.alerts.manual_request_template
            if trigger.is_manual
            else self._settings.alerts.initial_request_template
        )
        request_text = template.format(
            title=incident.title,
            service=incident.service,
            environment=incident.environment,
            source=incident.source,
        )
        run = WorkflowRun(
            id=new_id("run"),
            tenant_id=incident.tenant_id,
            incident_id=incident.id,
            kind=WorkflowKind.INITIAL,
            request_text=request_text,
            dedupe_key=dedupe_key,
            status=WorkflowStatus.QUEUED,
            principal=principal,
            available_at=now,
            trace_id=new_id("trace"),
            created_at=now,
            updated_at=now,
        )
        stored_run, created = await self._runs.create_if_absent(run)
        if created:
            await self._update_incident(
                incident.tenant_id,
                incident.id,
                {
                    "latest_run_id": stored_run.id,
                    "status": IncidentStatus.INVESTIGATING.value,
                },
                now=now,
            )
            await self._audit(
                principal=principal,
                action="run.queued",
                object_type="workflow_run",
                object_id=stored_run.id,
                tenant_id=incident.tenant_id,
                incident_id=incident.id,
                run_id=stored_run.id,
                trace_id=stored_run.trace_id,
                summary="只读调查任务进入队列",
                metadata={"kind": WorkflowKind.INITIAL.value},
                now=now,
                request_id=new_id("req"),
            )
        return stored_run

    async def _update_incident(
        self,
        tenant_id: str,
        incident_id: str,
        changes: Mapping[str, Any],
        *,
        now: datetime,
    ) -> Incident:
        last_error: Exception | None = None
        for _ in range(4):
            current = await self._incidents.get_by_id(tenant_id, incident_id)
            if current is None:
                raise ObjectNotFoundError("Incident not found")
            updated = await self._incidents.update(
                tenant_id,
                incident_id,
                expected_version=current.version,
                changes=changes,
                now=now,
            )
            if updated is not None:
                return updated
            last_error = ConflictError("Incident was updated concurrently")
        raise last_error or ConflictError("Could not update incident")

    async def _load_incident(self, actor: PrincipalSnapshot, incident_id: str) -> Incident:
        incident = await self._incidents.get_by_id(actor.tenant_id, incident_id)
        if incident is None:
            raise ObjectNotFoundError("Incident not found")
        require_incident_access(actor, incident)
        return incident

    async def _load_latest_run(self, tenant_id: str, incident: Incident) -> WorkflowRun | None:
        if incident.latest_run_id:
            run = await self._runs.get_by_id(tenant_id, incident.latest_run_id)
            if run is not None:
                return run
        runs = await self._runs.list_by_incident(tenant_id, incident.id, limit=1)
        return runs[0] if runs else None

    async def _load_latest_report(self, tenant_id: str, incident: Incident) -> DiagnosisReport | None:
        if incident.latest_report_id:
            report = await self._reports.get_by_id(tenant_id, incident.latest_report_id)
            if report is not None:
                return report
        return await self._reports.get_latest_by_incident(tenant_id, incident.id)

    def _ingest_result(
        self,
        alert: Alert,
        *,
        incident: Incident | None,
        run: WorkflowRun | None,
        duplicate: bool,
        status: str,
    ) -> AlertIngestResult:
        return AlertIngestResult(
            duplicate=duplicate,
            alert_id=alert.id,
            incident_id=incident.id if incident else None,
            incident_number=incident.incident_number if incident else None,
            run_id=run.id if run else None,
            status=status,
        )

    async def _audit(
        self,
        *,
        principal: PrincipalSnapshot,
        action: str,
        object_type: str,
        object_id: str,
        tenant_id: str,
        summary: str,
        now: datetime,
        incident_id: str | None = None,
        run_id: str | None = None,
        trace_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        request_id: str | None = None,
    ) -> None:
        await self._audit_repo.append(
            AuditLog(
                id=new_id("aud"),
                tenant_id=tenant_id,
                occurred_at=now,
                actor_type=principal.actor_type,
                actor_id=principal.actor_id,
                action=action,
                object_type=object_type,
                object_id=object_id,
                incident_id=incident_id,
                run_id=run_id,
                trace_id=trace_id,
                request_id=request_id,
                summary=summary,
                metadata=metadata or {},
                created_at=now,
                updated_at=now,
            )
        )


__all__ = ["IncidentService"]
