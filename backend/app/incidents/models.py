"""Use-case input/output models for incident handling (not HTTP DTOs)."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.domain.enums import WorkflowStatus
from app.domain.models import DiagnosisReport, DomainModel, Incident, WorkflowRun


class AlertIngestResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    accepted: bool = True
    duplicate: bool
    alert_id: str
    incident_id: str | None = None
    incident_number: str | None = None
    run_id: str | None = None
    status: str


class ManualAlertInput(BaseModel):
    """Validated fields accepted by the manual-test-alert use case."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=300)
    service: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
    environment: str = Field(min_length=1, max_length=32)
    severity: str = Field(min_length=1, max_length=32)
    description: str | None = Field(default=None, max_length=8000)
    alert_name: str | None = Field(default=None, max_length=160)
    labels: dict[str, str] = Field(default_factory=dict)
    starts_at: datetime | None = None


class ManualIncidentResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    incident: Incident
    run_id: str


class IncidentPage(DomainModel):
    items: list[Incident]
    next_cursor: str | None = None


class IncidentDetail(DomainModel):
    incident: Incident
    latest_run: WorkflowRun | None = None
    report: DiagnosisReport | None = None


class QuestionSubmissionResult(DomainModel):
    run_id: str
    status: WorkflowStatus
    duplicate: bool = False


class FeedbackSubmissionResult(DomainModel):
    id: str
