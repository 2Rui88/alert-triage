"""Authenticated external alert webhook endpoint."""

from __future__ import annotations

from fastapi import APIRouter, Request, Response

from app.api.dependencies import get_incident_service, get_request_id, get_settings
from app.api.schemas import AlertIngestResponse
from app.core.errors import PayloadTooLargeError

router = APIRouter(prefix="/webhooks", tags=["webhooks"])


@router.post("/alerts/{source}", response_model=AlertIngestResponse)
async def receive_alert(source: str, request: Request, response: Response) -> AlertIngestResponse:
    settings = get_settings(request)
    raw_body = await request.body()
    if len(raw_body) > settings.server.max_request_body_bytes:
        raise PayloadTooLargeError("Webhook body exceeds the configured limit")
    headers: dict[str, str] = {key: value for key, value in request.headers.items()}
    service = get_incident_service(request)
    result = await service.ingest_webhook(
        source,
        raw_body,
        headers,
        request_id=get_request_id(request),
    )
    response.status_code = 200 if result.duplicate else 202
    return AlertIngestResponse.model_validate(result.model_dump())
