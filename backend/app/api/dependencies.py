"""FastAPI dependencies resolving application services from the composition root."""

from __future__ import annotations

from fastapi import Request

from app.incidents.service import IncidentService
from app.notifications.service import NotificationService
from app.settings import Settings


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_incident_service(request: Request) -> IncidentService:
    return request.app.state.incident_service


def get_notification_service(request: Request) -> NotificationService:
    return request.app.state.notification_service


def get_request_id(request: Request) -> str:
    return getattr(request.state, "request_id", "") or ""
