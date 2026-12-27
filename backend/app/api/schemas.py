"""HTTP request/response DTOs and domain-to-view mappings.

Domain entities are never returned directly; this avoids leaking infrastructure fields
(leases, raw payload references, fingerprint keys) and keeps the API contract explicit.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.domain.enums import (
    Complexity,
    FeedbackJudgement,
    IncidentStatus,
    ReportStatus,
    WorkflowStatus,
)
from app.domain.models import (
    AuditLog,
    Claim,
    DiagnosisReport,
    Evidence,
    EvidenceReference,
    Exclusion,
    GeneratedBy,
    Incident,
    Notification,
    PrincipalSnapshot,
    ReportValidatorInfo,
    RunView,
    TriageDecision,
    WorkflowRun,
)


class IncidentView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    incident_number: str
    title: str
    description: str | None = None
    service: str
    environment: str
    severity: str
    status: IncidentStatus
    source: str
    is_manual: bool
    is_simulated: bool
    alert_state: str
    alert_count: int
    first_seen_at: datetime
    last_seen_at: datetime
    created_at: datetime
    updated_at: datetime
    latest_run_id: str | None = None
    latest_report_status: ReportStatus | None = None


def incident_view(incident: Incident) -> IncidentView:
    return IncidentView(
        id=incident.id,
        incident_number=incident.incident_number,
        title=incident.title,
        description=incident.description,
        service=incident.service,
        environment=incident.environment,
        severity=incident.severity,
        status=incident.status,
        source=incident.source,
        is_manual=incident.is_manual,
        is_simulated=incident.is_simulated,
        alert_state=incident.alert_state.value,
        alert_count=incident.alert_count,
        first_seen_at=incident.first_seen_at,
        last_seen_at=incident.last_seen_at,
        created_at=incident.created_at,
        updated_at=incident.updated_at,
        latest_run_id=incident.latest_run_id,
        latest_report_status=incident.latest_report_status,
    )


def run_view(run: WorkflowRun) -> RunView:
    """Map the durable workflow entity to the deliberately smaller API contract."""
    return RunView(
        id=run.id,
        kind=run.kind,
        status=run.status,
        request_text=run.request_text,
        complexity=run.complexity,
        handler=run.handler,
        created_at=run.created_at,
        started_at=run.started_at,
        finished_at=run.finished_at,
        error_code=run.error_code,
        error_message=run.error_message,
        clarification_message=run.clarification_message,
        stop_reason=run.stop_reason,
        trace_id=run.trace_id,
        attempt=run.attempt,
        usage=run.usage,
        triage=run.triage,
    )


class EvidenceReferenceView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    evidence_id: str
    source_system: str
    tool_name: str
    resource: str
    version: str | None = None
    observed_at: datetime
    is_cached: bool = False
    is_stale: bool = False
    is_simulated: bool = False
    degraded: bool = False
    excerpt: str


def evidence_reference_view(evidence: Evidence) -> EvidenceReferenceView:
    return EvidenceReferenceView(
        evidence_id=evidence.id,
        source_system=evidence.source_system,
        tool_name=evidence.tool_name,
        resource=evidence.resource,
        version=evidence.resource_version,
        observed_at=evidence.observed_at,
        is_cached=evidence.is_cached,
        is_stale=evidence.is_stale,
        is_simulated=evidence.is_simulated,
        degraded=evidence.degraded,
        excerpt=evidence.excerpt,
    )


class EvidenceDetailView(EvidenceReferenceView):
    incident_id: str
    run_id: str
    tool_version: str
    service: str
    environment: str
    query: dict[str, Any]
    content: str
    content_hash: str
    classification: str
    metadata: dict[str, Any]
    created_at: datetime


def evidence_detail_view(evidence: Evidence) -> EvidenceDetailView:
    return EvidenceDetailView(
        evidence_id=evidence.id,
        incident_id=evidence.incident_id,
        run_id=evidence.run_id,
        tool_name=evidence.tool_name,
        tool_version=evidence.tool_version,
        source_system=evidence.source_system,
        service=evidence.service,
        environment=evidence.environment,
        resource=evidence.resource,
        version=evidence.resource_version,
        query=evidence.query,
        observed_at=evidence.observed_at,
        excerpt=evidence.excerpt,
        content=evidence.content,
        content_hash=evidence.content_hash,
        classification=evidence.classification.value,
        is_cached=evidence.is_cached,
        is_stale=evidence.is_stale,
        is_simulated=evidence.is_simulated,
        degraded=evidence.degraded,
        metadata=evidence.metadata,
        created_at=evidence.created_at,
    )


class ReportView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    incident_id: str
    run_id: str
    status: ReportStatus
    summary: str
    conclusion: str
    causal_chain: list[Claim]
    exclusions: list[Exclusion]
    unconfirmed: list[str]
    next_steps: list[str]
    limitations: list[str]
    evidence_refs: list[EvidenceReferenceView]
    validator: ReportValidatorInfo
    generated_by: GeneratedBy
    created_at: datetime


def report_view(report: DiagnosisReport, evidence: list[Evidence]) -> ReportView:
    return ReportView(
        id=report.id,
        incident_id=report.incident_id,
        run_id=report.run_id,
        status=report.status,
        summary=report.summary,
        conclusion=report.conclusion,
        causal_chain=report.causal_chain,
        exclusions=report.exclusions,
        unconfirmed=report.unconfirmed,
        next_steps=report.next_steps,
        limitations=report.limitations,
        evidence_refs=[evidence_reference_view(item) for item in evidence],
        validator=report.validator,
        generated_by=report.generated_by,
        created_at=report.created_at,
    )


class IncidentDetailView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    incident: IncidentView
    latest_run: RunView | None = None
    report: ReportView | None = None


class IncidentListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[IncidentView]
    next_cursor: str | None = None


class TimelineItemView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    occurred_at: datetime
    action: str
    title: str
    actor_type: str
    actor_id: str
    run_id: str | None = None
    evidence_ids: list[str] = Field(default_factory=list)
    summary: str | None = None


def timeline_item_view(entry: AuditLog) -> TimelineItemView:
    evidence_ids = entry.metadata.get("evidence_ids") if entry.metadata else None
    if not isinstance(evidence_ids, list):
        evidence_ids = []
    return TimelineItemView(
        id=entry.id,
        occurred_at=entry.occurred_at,
        action=entry.action,
        title=entry.summary or entry.action,
        actor_type=entry.actor_type.value,
        actor_id=entry.actor_id,
        run_id=entry.run_id,
        evidence_ids=[str(item) for item in evidence_ids],
        summary=entry.summary,
    )


class NotificationView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    incident_id: str
    incident_number: str
    title: str
    summary: str
    status_label: str
    created_at: datetime
    read_at: datetime | None = None
    link: str


def notification_view(notification: Notification, actor: PrincipalSnapshot) -> NotificationView:
    is_read = actor.actor_id in notification.read_by
    return NotificationView(
        id=notification.id,
        incident_id=notification.incident_id,
        incident_number=notification.incident_number,
        title=notification.title,
        summary=notification.summary,
        status_label=notification.status_label,
        created_at=notification.created_at,
        read_at=notification.updated_at if is_read else None,
        link=notification.link,
    )


class NotificationListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[NotificationView]
    unread_count: int


class ManualIncidentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=300)
    service: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
    environment: str = Field(min_length=1, max_length=32)
    severity: str = Field(min_length=1, max_length=32)
    description: str | None = Field(default=None, max_length=8000)
    alert_name: str | None = Field(default=None, max_length=160)
    labels: dict[str, str] = Field(default_factory=dict)
    starts_at: datetime | None = None

    @field_validator("labels")
    @classmethod
    def _limit_labels(cls, value: dict[str, str]) -> dict[str, str]:
        if len(value) > 50:
            raise ValueError("labels must contain at most 50 entries")
        for key, item in value.items():
            if len(str(key)) > 100 or len(str(item)) > 500:
                raise ValueError("label key/value is too long")
        return value


class ManualIncidentResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    incident: IncidentView
    run_id: str


class AlertIngestResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    accepted: bool
    duplicate: bool
    alert_id: str
    incident_id: str | None = None
    incident_number: str | None = None
    run_id: str | None = None
    status: str


class QuestionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=4000)

    @field_validator("question")
    @classmethod
    def _strip(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("question must not be blank")
        return stripped


class QuestionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    status: WorkflowStatus
    duplicate: bool = False


class FeedbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    report_id: str | None = None
    conclusion_correct: FeedbackJudgement
    evidence_useful: FeedbackJudgement
    comment: str | None = Field(default=None, max_length=2000)


class FeedbackResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str


__all__ = [
    "AlertIngestResponse",
    "Complexity",
    "EvidenceDetailView",
    "EvidenceReference",
    "FeedbackRequest",
    "FeedbackResponse",
    "IncidentDetailView",
    "IncidentListResponse",
    "IncidentView",
    "ManualIncidentRequest",
    "ManualIncidentResponse",
    "NotificationListResponse",
    "NotificationView",
    "QuestionRequest",
    "QuestionResponse",
    "ReportView",
    "TriageDecision",
    "evidence_detail_view",
    "evidence_reference_view",
    "incident_view",
    "notification_view",
    "report_view",
    "run_view",
    "timeline_item_view",
]
