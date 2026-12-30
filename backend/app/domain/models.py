"""Domain entities.

Field names are part of the Mongo schema and the API view contract. Evidence, reports,
tool invocations and audit entries are append-only: repositories never expose update/delete
operations for them.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.domain.enums import (
    ActorType,
    AlertStatus,
    BlackboardEntryType,
    Complexity,
    EvidenceClassification,
    FeedbackJudgement,
    IncidentStatus,
    NotificationChannel,
    NotificationStatus,
    ReportStatus,
    RequestType,
    RiskLevel,
    ToolInvocationStatus,
    WorkflowKind,
    WorkflowStatus,
)


class DomainModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ImmutableDomainModel(DomainModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PrincipalSnapshot(DomainModel):
    """Server-side identity snapshot captured when a workflow run is created."""

    actor_type: ActorType
    actor_id: str
    display_name: str | None = None
    tenant_id: str
    roles: list[str] = Field(default_factory=list)
    permissions: list[str] = Field(default_factory=list)
    allowed_services: list[str] | None = None
    auth_method: str | None = None


class TriageDecision(DomainModel):
    request_type: RequestType
    complexity: Complexity
    risk: RiskLevel
    scenario: str
    confidence: float = Field(ge=0, le=1)
    reasons: list[str] = Field(default_factory=list)
    matched_rules: list[str] = Field(default_factory=list)
    requires_clarification: bool = False
    clarification_question: str | None = None
    requires_human_approval: bool = False
    write_intent: bool = False
    classifier_used: bool = False
    classifier_degraded: bool = False
    # Phase 1 has no write path. This is always false and is stored for auditability.
    execution_permitted: bool = False


class Alert(DomainModel):
    id: str
    tenant_id: str
    source: str
    source_alert_id: str | None = None
    fingerprint: str
    alert_key: str
    status: AlertStatus = AlertStatus.FIRING
    alert_name: str
    title: str
    description: str | None = None
    service: str
    environment: str
    severity: str
    starts_at: datetime
    labels: dict[str, str] = Field(default_factory=dict)
    raw_payload_ref: str | None = None
    payload_hash: str
    received_at: datetime
    last_received_at: datetime
    resolved_at: datetime | None = None
    incident_id: str | None = None
    is_manual: bool = False
    is_simulated: bool = False
    created_at: datetime
    updated_at: datetime


class AlertPayload(ImmutableDomainModel):
    id: str
    tenant_id: str
    alert_id: str
    source: str
    payload: dict[str, Any]
    payload_hash: str
    received_at: datetime
    created_at: datetime


class Incident(DomainModel):
    id: str
    tenant_id: str
    incident_number: str
    title: str
    description: str | None = None
    service: str
    environment: str
    severity: str
    status: IncidentStatus = IncidentStatus.OPEN
    source: str
    fingerprint: str
    alert_state: AlertStatus = AlertStatus.FIRING
    active_incident_key: str | None = None
    alert_ids: list[str] = Field(default_factory=list)
    alert_count: int = 0
    primary_alert_id: str | None = None
    is_manual: bool = False
    is_simulated: bool = False
    first_seen_at: datetime
    last_seen_at: datetime
    last_alert_resolved_at: datetime | None = None
    latest_run_id: str | None = None
    latest_report_id: str | None = None
    latest_report_status: ReportStatus | None = None
    created_at: datetime
    updated_at: datetime
    version: int = 0


class BudgetUsage(DomainModel):
    tool_calls: int = 0
    model_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    wall_ms: int = 0


class WorkflowRun(DomainModel):
    id: str
    tenant_id: str
    incident_id: str
    kind: WorkflowKind = WorkflowKind.INITIAL
    request_text: str
    dedupe_key: str
    status: WorkflowStatus = WorkflowStatus.QUEUED
    principal: PrincipalSnapshot
    complexity: Complexity | None = None
    handler: str | None = None
    triage: TriageDecision | None = None
    allowed_tools: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)
    report_id: str | None = None
    trace_id: str | None = None
    stop_reason: str | None = None
    clarification_message: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    attempt: int = 0
    lease_owner: str | None = None
    lease_epoch: int = 0
    lease_expires_at: datetime | None = None
    available_at: datetime | None = None
    usage: BudgetUsage = Field(default_factory=BudgetUsage)
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    version: int = 0


class ToolInvocation(ImmutableDomainModel):
    id: str
    tenant_id: str
    incident_id: str
    run_id: str
    actor_type: ActorType
    actor_id: str
    tool_name: str
    tool_version: str
    arguments_digest: str
    redacted_arguments: dict[str, Any] = Field(default_factory=dict)
    status: ToolInvocationStatus
    cached: bool = False
    degraded: bool = False
    duration_ms: int = 0
    error_code: str | None = None
    error_message: str | None = None
    evidence_ids: list[str] = Field(default_factory=list)
    created_at: datetime


class Evidence(ImmutableDomainModel):
    id: str
    tenant_id: str
    incident_id: str
    run_id: str
    tool_invocation_id: str
    source_system: str
    tool_name: str
    tool_version: str
    service: str
    environment: str
    resource: str
    resource_version: str | None = None
    query: dict[str, Any] = Field(default_factory=dict)
    observed_at: datetime
    excerpt: str
    content: str
    content_hash: str
    classification: EvidenceClassification = EvidenceClassification.INTERNAL
    is_cached: bool = False
    is_stale: bool = False
    is_simulated: bool = False
    degraded: bool = False
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime


class Claim(DomainModel):
    claim: str
    evidence_ids: list[str] = Field(default_factory=list)


class Exclusion(DomainModel):
    candidate: str
    reason: str
    evidence_ids: list[str] = Field(default_factory=list)


class ReportDraft(DomainModel):
    status: ReportStatus
    summary: str
    conclusion: str
    causal_chain: list[Claim] = Field(default_factory=list)
    exclusions: list[Exclusion] = Field(default_factory=list)
    unconfirmed: list[str] = Field(default_factory=list)
    next_steps: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)


class GeneratedBy(DomainModel):
    model: str
    prompt_version: str


class ReportValidatorInfo(DomainModel):
    version: str
    warnings: list[str] = Field(default_factory=list)


class DiagnosisReport(ImmutableDomainModel):
    id: str
    tenant_id: str
    incident_id: str
    run_id: str
    status: ReportStatus
    summary: str
    conclusion: str
    causal_chain: list[Claim] = Field(default_factory=list)
    exclusions: list[Exclusion] = Field(default_factory=list)
    unconfirmed: list[str] = Field(default_factory=list)
    next_steps: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)
    validator: ReportValidatorInfo
    generated_by: GeneratedBy
    created_at: datetime
    updated_at: datetime


class Feedback(ImmutableDomainModel):
    id: str
    tenant_id: str
    incident_id: str
    report_id: str | None = None
    user_id: str
    conclusion_correct: FeedbackJudgement
    evidence_useful: FeedbackJudgement
    comment: str | None = None
    created_at: datetime
    updated_at: datetime


class Notification(DomainModel):
    id: str
    tenant_id: str
    incident_id: str
    incident_number: str
    report_id: str | None = None
    channel: NotificationChannel
    title: str
    summary: str
    status_label: str
    link: str
    dedupe_key: str
    status: NotificationStatus = NotificationStatus.PENDING
    attempts: int = 0
    next_attempt_at: datetime | None = None
    lease_expires_at: datetime | None = None
    last_error: str | None = None
    read_by: list[str] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime
    sent_at: datetime | None = None


class AuditLog(ImmutableDomainModel):
    id: str
    tenant_id: str
    occurred_at: datetime
    actor_type: ActorType
    actor_id: str
    action: str
    object_type: str
    object_id: str
    incident_id: str | None = None
    run_id: str | None = None
    trace_id: str | None = None
    request_id: str | None = None
    before_hash: str | None = None
    after_hash: str | None = None
    reason: str | None = None
    summary: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime


class Session(DomainModel):
    id: str
    token_hash: str
    user_id: str
    tenant_id: str
    display_name: str
    email: str | None = None
    roles: list[str] = Field(default_factory=list)
    allowed_services: list[str] | None = None
    auth_method: Literal["dev", "oidc"]
    csrf_token: str
    created_at: datetime
    updated_at: datetime
    expires_at: datetime
    last_seen_at: datetime


class UserIdentity(DomainModel):
    id: str
    display_name: str
    email: str | None = None
    tenant_id: str
    roles: list[str] = Field(default_factory=list)
    permissions: list[str] = Field(default_factory=list)
    allowed_services: list[str] | None = None
    auth_method: Literal["dev", "oidc"] = "dev"


class EvidenceReference(DomainModel):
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


class RunView(DomainModel):
    id: str
    kind: WorkflowKind
    status: WorkflowStatus
    request_text: str
    complexity: Complexity | None = None
    handler: str | None = None
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    error_code: str | None = None
    error_message: str | None = None
    clarification_message: str | None = None
    stop_reason: str | None = None
    trace_id: str | None = None
    attempt: int = 0
    usage: BudgetUsage = Field(default_factory=BudgetUsage)
    triage: TriageDecision | None = None


class BlackboardEntry(ImmutableDomainModel):
    """Append-only structured consultation ledger entry for multi-agent runs."""

    id: str
    tenant_id: str
    incident_id: str
    run_id: str
    task_id: str | None = None
    author_role: str
    type: BlackboardEntryType
    content: str = Field(max_length=1200)
    structured_data: dict[str, Any] = Field(default_factory=dict)
    evidence_ids: list[str] = Field(default_factory=list)
    supersedes_id: str | None = None
    created_at: datetime
