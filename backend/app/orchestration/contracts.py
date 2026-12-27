"""Shared contracts for the three independent control-flow handlers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.core.clock import Clock
from app.domain.models import (
    Alert,
    BudgetUsage,
    DiagnosisReport,
    DomainModel,
    Incident,
    TriageDecision,
    WorkflowRun,
    WorkflowStatus,
)
from app.domain.ports import EvidenceRepository
from app.domain.tooling import ToolGatewayPort
from app.infra.models.contracts import ModelPort
from app.reports.validator import ReportValidator
from app.settings import Settings


@dataclass(slots=True)
class HandlerContext:
    settings: Settings
    incident: Incident
    run: WorkflowRun
    triage: TriageDecision
    alert: Alert | None
    gateway: ToolGatewayPort
    validator: ReportValidator
    model: ModelPort
    evidence: EvidenceRepository
    clock: Clock
    latest_report: DiagnosisReport | None = None
    checkpointer: Any = None


class HandlerResult(DomainModel):
    status: WorkflowStatus
    report: DiagnosisReport | None = None
    evidence_ids: list[str] = []
    stop_reason: str | None = None
    clarification_message: str | None = None
    error_code: str | None = None
    usage: BudgetUsage = BudgetUsage()


__all__ = ["HandlerContext", "HandlerResult"]
