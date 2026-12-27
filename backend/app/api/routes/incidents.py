"""Incident workbench API: read, manual sample, follow-up and feedback."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request

from app.api.dependencies import get_incident_service, get_request_id
from app.api.schemas import (
    EvidenceDetailView,
    FeedbackRequest,
    FeedbackResponse,
    IncidentDetailView,
    IncidentListResponse,
    ManualIncidentRequest,
    ManualIncidentResponse,
    QuestionRequest,
    QuestionResponse,
    ReportView,
    TimelineItemView,
    evidence_detail_view,
    incident_view,
    report_view,
    run_view,
    timeline_item_view,
)
from app.auth.dependencies import require_csrf, require_principal
from app.domain.enums import IncidentStatus
from app.domain.models import PrincipalSnapshot
from app.incidents.models import ManualAlertInput
from app.incidents.service import IncidentService

router = APIRouter(prefix="/incidents", tags=["incidents"])


async def _build_report_view(
    service: IncidentService,
    actor: PrincipalSnapshot,
    incident_id: str,
    report: object,
) -> ReportView:
    evidence = await service.get_report_evidence(actor, incident_id, report)  # type: ignore[arg-type]
    return report_view(report, evidence)  # type: ignore[arg-type]


@router.get("", response_model=IncidentListResponse)
async def list_incidents(
    cursor: str | None = Query(default=None, max_length=512),
    limit: int = Query(default=20, ge=1, le=100),
    status: IncidentStatus | None = Query(default=None),
    service_name: str | None = Query(default=None, alias="service", max_length=64),
    environment: str | None = Query(default=None, max_length=32),
    severity: str | None = Query(default=None, max_length=32),
    actor: PrincipalSnapshot = Depends(require_principal("incidents:read")),
    incident_service: IncidentService = Depends(get_incident_service),
) -> IncidentListResponse:
    page = await incident_service.list_incidents(
        actor,
        limit=limit,
        cursor=cursor,
        status=status.value if status else None,
        service=service_name,
        environment=environment,
        severity=severity,
    )
    return IncidentListResponse(
        items=[incident_view(item) for item in page.items],
        next_cursor=page.next_cursor,
    )


@router.post("/manual", response_model=ManualIncidentResponse, status_code=201)
async def create_manual_incident(
    payload: ManualIncidentRequest,
    request: Request,
    actor: PrincipalSnapshot = Depends(require_principal("incidents:create_manual")),
    _csrf: None = Depends(require_csrf),
    incident_service: IncidentService = Depends(get_incident_service),
) -> ManualIncidentResponse:
    result = await incident_service.create_manual(
        actor,
        ManualAlertInput.model_validate(payload.model_dump()),
        request_id=get_request_id(request),
    )
    if result.incident_id is None or result.run_id is None:
        raise RuntimeError("Manual sample did not create an incident and run")
    detail = await incident_service.get_incident_detail(actor, result.incident_id)
    return ManualIncidentResponse(
        incident=incident_view(detail.incident),
        run_id=result.run_id,
    )


@router.get("/{incident_id}", response_model=IncidentDetailView)
async def get_incident(
    incident_id: str,
    actor: PrincipalSnapshot = Depends(require_principal("incidents:read")),
    incident_service: IncidentService = Depends(get_incident_service),
) -> IncidentDetailView:
    detail = await incident_service.get_incident_detail(actor, incident_id)
    report = None
    if detail.report is not None:
        report = await _build_report_view(incident_service, actor, detail.incident.id, detail.report)
    return IncidentDetailView(
        incident=incident_view(detail.incident),
        latest_run=run_view(detail.latest_run) if detail.latest_run is not None else None,
        report=report,
    )


@router.get("/{incident_id}/report", response_model=ReportView)
async def get_report(
    incident_id: str,
    actor: PrincipalSnapshot = Depends(require_principal("incidents:read")),
    incident_service: IncidentService = Depends(get_incident_service),
) -> ReportView:
    report = await incident_service.get_report(actor, incident_id)
    return await _build_report_view(incident_service, actor, incident_id, report)


@router.get("/{incident_id}/evidence/{evidence_id}", response_model=EvidenceDetailView)
async def get_evidence(
    incident_id: str,
    evidence_id: str,
    actor: PrincipalSnapshot = Depends(require_principal("incidents:read")),
    incident_service: IncidentService = Depends(get_incident_service),
) -> EvidenceDetailView:
    evidence = await incident_service.get_evidence(actor, incident_id, evidence_id)
    return evidence_detail_view(evidence)


@router.get("/{incident_id}/timeline")
async def get_timeline(
    incident_id: str,
    actor: PrincipalSnapshot = Depends(require_principal("incidents:read")),
    incident_service: IncidentService = Depends(get_incident_service),
) -> dict[str, list[TimelineItemView]]:
    entries = await incident_service.get_timeline(actor, incident_id)
    return {"items": [timeline_item_view(entry) for entry in entries]}


@router.post("/{incident_id}/questions", response_model=QuestionResponse, status_code=202)
async def ask_question(
    incident_id: str,
    payload: QuestionRequest,
    request: Request,
    actor: PrincipalSnapshot = Depends(require_principal("incidents:ask")),
    _csrf: None = Depends(require_csrf),
    incident_service: IncidentService = Depends(get_incident_service),
) -> QuestionResponse:
    idempotency_key = request.headers.get("Idempotency-Key")
    if idempotency_key is not None:
        idempotency_key = idempotency_key.strip()
        if not idempotency_key or len(idempotency_key) > 200:
            from app.core.errors import ValidationFailedError

            raise ValidationFailedError("Idempotency-Key must be 1–200 characters")
    result = await incident_service.ask_question(
        actor,
        incident_id,
        payload.question,
        idempotency_key=idempotency_key,
        request_id=get_request_id(request),
    )
    return QuestionResponse(run_id=result.run_id, status=result.status, duplicate=result.duplicate)


@router.post("/{incident_id}/feedback", response_model=FeedbackResponse, status_code=201)
async def submit_feedback(
    incident_id: str,
    payload: FeedbackRequest,
    request: Request,
    actor: PrincipalSnapshot = Depends(require_principal("incidents:feedback")),
    _csrf: None = Depends(require_csrf),
    incident_service: IncidentService = Depends(get_incident_service),
) -> FeedbackResponse:
    result = await incident_service.submit_feedback(
        actor,
        incident_id,
        report_id=payload.report_id,
        conclusion_correct=payload.conclusion_correct,
        evidence_useful=payload.evidence_useful,
        comment=payload.comment,
        request_id=get_request_id(request),
    )
    return FeedbackResponse(id=result.id)
