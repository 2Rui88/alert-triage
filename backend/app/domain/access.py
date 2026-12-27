"""Pure object-level access decisions shared by application services."""

from __future__ import annotations

from collections.abc import Sequence

from app.core.errors import ObjectNotFoundError, PermissionDeniedError
from app.domain.models import Incident, PrincipalSnapshot


def service_in_scope(allowed_services: Sequence[str] | None, service: str) -> bool:
    return allowed_services is None or service in allowed_services


def can_access_incident(actor: PrincipalSnapshot, incident: Incident) -> bool:
    if actor.tenant_id != incident.tenant_id:
        return False
    return service_in_scope(actor.allowed_services, incident.service)


def require_incident_access(actor: PrincipalSnapshot, incident: Incident) -> None:
    """Fail closed without leaking cross-tenant object existence."""

    if actor.tenant_id != incident.tenant_id:
        raise ObjectNotFoundError("Incident not found")
    if not service_in_scope(actor.allowed_services, incident.service):
        raise PermissionDeniedError("Your identity is not authorized for this service")
