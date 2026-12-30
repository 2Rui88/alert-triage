"""Controlled vocabularies shared across domain, application and API layers."""

from __future__ import annotations

from enum import StrEnum


class Complexity(StrEnum):
    C1 = "c1"
    C2 = "c2"
    C3 = "c3"


class RiskLevel(StrEnum):
    R0 = "r0"
    R1 = "r1"
    R2 = "r2"


class RequestType(StrEnum):
    STATUS_QUERY = "status_query"
    TROUBLESHOOTING = "troubleshooting"
    ADVISORY = "advisory"
    CHANGE_INTENT = "change_intent"
    OTHER = "other"


class AlertStatus(StrEnum):
    FIRING = "firing"
    RESOLVED = "resolved"


class IncidentStatus(StrEnum):
    OPEN = "open"
    INVESTIGATING = "investigating"
    REPORT_READY = "report_ready"
    EVIDENCE_INSUFFICIENT = "evidence_insufficient"
    NEEDS_CLARIFICATION = "needs_clarification"
    OUT_OF_SCOPE = "out_of_scope"
    FAILED = "failed"


class WorkflowStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    NEEDS_CLARIFICATION = "needs_clarification"
    COMPLETED = "completed"
    EVIDENCE_INSUFFICIENT = "evidence_insufficient"
    OUT_OF_SCOPE = "out_of_scope"
    FAILED = "failed"
    CANCELLED = "cancelled"


TERMINAL_WORKFLOW_STATUSES = frozenset(
    {
        WorkflowStatus.NEEDS_CLARIFICATION,
        WorkflowStatus.COMPLETED,
        WorkflowStatus.EVIDENCE_INSUFFICIENT,
        WorkflowStatus.OUT_OF_SCOPE,
        WorkflowStatus.FAILED,
        WorkflowStatus.CANCELLED,
    }
)


class WorkflowKind(StrEnum):
    INITIAL = "initial"
    FOLLOW_UP = "follow_up"


class ReportStatus(StrEnum):
    CONFIRMED = "confirmed"
    HIGHLY_SUSPECTED = "highly_suspected"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"


class EvidenceClassification(StrEnum):
    PUBLIC = "public"
    INTERNAL = "internal"
    CONFIDENTIAL = "confidential"
    RESTRICTED = "restricted"


class ToolInvocationStatus(StrEnum):
    OK = "ok"
    CACHED = "cached"
    STALE = "stale"
    DEGRADED = "degraded"
    DENIED = "denied"
    RATE_LIMITED = "rate_limited"
    CIRCUIT_OPEN = "circuit_open"
    INVALID_ARGUMENTS = "invalid_arguments"
    FAILED = "failed"


class ActorType(StrEnum):
    USER = "user"
    SERVICE = "service"
    AGENT = "agent"
    SYSTEM = "system"


class NotificationChannel(StrEnum):
    IN_APP = "in_app"
    FEISHU = "feishu"


class NotificationStatus(StrEnum):
    PENDING = "pending"
    SENDING = "sending"
    SENT = "sent"
    DEAD_LETTER = "dead_letter"


class FeedbackJudgement(StrEnum):
    YES = "yes"
    NO = "no"
    UNSURE = "unsure"


class InvestigationStopReason(StrEnum):
    REPORT_SUBMITTED = "report_submitted"
    BUDGET_EXHAUSTED = "budget_exhausted"
    WALL_TIME_EXHAUSTED = "wall_time_exhausted"
    MODEL_OUTPUT_INVALID = "model_output_invalid"
    VALIDATION_FAILED = "validation_failed"
    TOOL_UNAVAILABLE = "tool_unavailable"
    OUT_OF_SCOPE = "out_of_scope"


class BlackboardEntryType(StrEnum):
    OBSERVATION = "observation"
    HYPOTHESIS = "hypothesis"
    OPEN_QUESTION = "open_question"
    CONFLICT = "conflict"
    SUBTASK_CONCLUSION = "subtask_conclusion"
    VALIDATION_DECISION = "validation_decision"
