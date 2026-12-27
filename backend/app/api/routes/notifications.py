"""In-app notification center API."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Response

from app.api.dependencies import get_notification_service
from app.api.schemas import (
    NotificationListResponse,
    notification_view,
)
from app.auth.dependencies import require_csrf, require_principal
from app.domain.models import PrincipalSnapshot
from app.notifications.service import NotificationService

router = APIRouter(prefix="/notifications", tags=["notifications"])


@router.get("", response_model=NotificationListResponse)
async def list_notifications(
    limit: int = Query(default=20, ge=1, le=100),
    unread_only: bool = Query(default=False),
    actor: PrincipalSnapshot = Depends(require_principal("notifications:read")),
    notification_service: NotificationService = Depends(get_notification_service),
) -> NotificationListResponse:
    items, unread_count = await notification_service.list_notifications(
        actor, limit=limit, unread_only=unread_only
    )
    return NotificationListResponse(
        items=[notification_view(item, actor) for item in items],
        unread_count=unread_count,
    )


@router.post("/{notification_id}/read", status_code=204)
async def mark_notification_read(
    notification_id: str,
    actor: PrincipalSnapshot = Depends(require_principal("notifications:mark_read")),
    _csrf: None = Depends(require_csrf),
    notification_service: NotificationService = Depends(get_notification_service),
) -> Response:
    await notification_service.mark_read(actor, notification_id)
    return Response(status_code=204)
