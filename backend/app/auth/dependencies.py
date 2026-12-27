"""Reusable FastAPI dependencies and CSRF helpers for cookie-authenticated routes.

Two equivalent styles are supported:

1. Module-level dependencies backed by ``request.app.state.auth_service``::

       @router.get("/incidents")
       async def list_incidents(session: Session = Depends(current_session)): ...

       @router.get("/incidents")
       async def list_incidents(
           principal: PrincipalSnapshot = Depends(require_permission("incidents:read")),
       ): ...

       @router.post("/incidents/manual", dependencies=[Depends(require_csrf)])
       async def create_manual(
           principal: PrincipalSnapshot = Depends(require_principal("incidents:create_manual")),
       ): ...

2. Explicit ``AuthDependencies(service)`` (e.g. constructed in ``app/api/dependencies.py``
   when the service is not stored on ``app.state``)::

       deps = AuthDependencies(auth_service)
       session = await deps.current_session(request)
       principal = await deps.current_principal(request)
       await deps.require_csrf(request)          # or Depends(deps.require_csrf)
       dep = deps.require_permission("incidents:read")  # Depends(dep) -> Session

Return types (deliberately explicit):
- ``current_session`` / ``require_permission`` -> :class:`app.domain.models.Session`
- ``current_principal`` / ``require_principal`` -> :class:`app.domain.models.PrincipalSnapshot`
- ``current_session`` caches the authenticated session on ``request.state.auth_session`` so
  multiple dependencies in one request do not re-read/update the session row repeatedly.

CSRF: every cookie-authenticated write route must call ``verify_csrf`` (directly or via
``require_csrf``). The header name comes from ``settings.security.csrf_header_name`` and the
expected value is the session-bound ``csrf_token``. Missing or mismatched tokens raise
``CsrfValidationError`` (403, code ``CSRF_VALIDATION_FAILED``). Webhooks do not use cookies
and therefore never use these dependencies.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from fastapi import Depends, Request

from app.auth.errors import CsrfValidationError
from app.auth.rbac import permissions_for_roles
from app.auth.service import AuthService
from app.core.errors import AuthenticationRequiredError, PermissionDeniedError
from app.core.hashing import constant_time_equals
from app.domain.models import PrincipalSnapshot, Session

_CSRF_FAILED_MESSAGE = "CSRF token is missing or invalid"
_PERMISSION_FAILED_MESSAGE = "Your identity does not have the required permission"


def get_auth_service(request: Request) -> AuthService:
    """FastAPI dependency returning the bootstrap-provided ``AuthService``."""

    service = getattr(request.app.state, "auth_service", None)
    if service is None:
        raise RuntimeError("AuthService is not configured on app.state.auth_service")
    return service


def csrf_matches(session: Session, header_value: str | None) -> bool:
    """Constant-time comparison of the CSRF header with the session-bound token."""

    if not header_value or not session.csrf_token:
        return False
    return constant_time_equals(session.csrf_token, header_value)


def verify_csrf(session: Session, header_value: str | None) -> None:
    """Raise ``CsrfValidationError`` (403) unless the header equals the session token."""

    if not csrf_matches(session, header_value):
        raise CsrfValidationError(_CSRF_FAILED_MESSAGE)


async def _resolve_session(request: Request, service: AuthService) -> Session:
    cached = getattr(request.state, "auth_session", None)
    if isinstance(cached, Session):
        return cached
    token = request.cookies.get(service.settings.security.session_cookie_name)
    session = await service.authenticate_cookie(token)
    if session is None:
        raise AuthenticationRequiredError("Authentication is required")
    request.state.auth_session = session
    return session


def _check_permission(service: AuthService, session: Session, permission: str) -> None:
    if permission not in permissions_for_roles(service.rbac, session.roles):
        raise PermissionDeniedError(_PERMISSION_FAILED_MESSAGE)


# -- module-level FastAPI dependencies ------------------------------------------------
async def current_session(request: Request, service: AuthService = Depends(get_auth_service)) -> Session:
    """Return the authenticated ``Session`` or raise 401 ``AUTHENTICATION_REQUIRED``."""

    return await _resolve_session(request, service)


async def current_principal(
    request: Request, service: AuthService = Depends(get_auth_service)
) -> PrincipalSnapshot:
    """Return the server-derived ``PrincipalSnapshot`` for the current session."""

    session = await _resolve_session(request, service)
    return service.principal_for_session(session)


def require_permission(permission: str) -> Callable[..., Awaitable[Session]]:
    """Build a dependency returning ``Session`` after checking ``permission``.

    Permission is computed from the session's server-side roles; a missing permission
    raises 403 ``PERMISSION_DENIED``. Authentication failures raise 401 first.
    """

    async def dependency(request: Request, service: AuthService = Depends(get_auth_service)) -> Session:
        session = await _resolve_session(request, service)
        _check_permission(service, session, permission)
        return session

    return dependency


def require_principal(permission: str) -> Callable[..., Awaitable[PrincipalSnapshot]]:
    """Build a dependency returning ``PrincipalSnapshot`` after checking ``permission``."""

    async def dependency(
        request: Request, service: AuthService = Depends(get_auth_service)
    ) -> PrincipalSnapshot:
        session = await _resolve_session(request, service)
        _check_permission(service, session, permission)
        return service.principal_for_session(session)

    return dependency


async def require_csrf(request: Request, service: AuthService = Depends(get_auth_service)) -> None:
    """FastAPI dependency: require a valid cookie session *and* a valid CSRF header.

    Use as ``dependencies=[Depends(require_csrf)]`` on cookie-authenticated write routes,
    or in a route parameter. Authentication fails with 401 before checking CSRF.
    """

    session = await _resolve_session(request, service)
    verify_csrf(session, request.headers.get(service.settings.security.csrf_header_name))


# -- explicit service wrapper -----------------------------------------------------------
class AuthDependencies:
    """Dependency helpers bound to an explicit ``AuthService`` instance."""

    def __init__(self, service: AuthService) -> None:
        self.service = service

    async def current_session(self, request: Request) -> Session:
        return await _resolve_session(request, self.service)

    async def current_principal(self, request: Request) -> PrincipalSnapshot:
        session = await self.current_session(request)
        return self.service.principal_for_session(session)

    def require_permission(self, permission: str) -> Callable[..., Awaitable[Session]]:
        async def dependency(request: Request) -> Session:
            session = await self.current_session(request)
            _check_permission(self.service, session, permission)
            return session

        return dependency

    def require_principal(self, permission: str) -> Callable[..., Awaitable[PrincipalSnapshot]]:
        async def dependency(request: Request) -> PrincipalSnapshot:
            session = await self.current_session(request)
            _check_permission(self.service, session, permission)
            return self.service.principal_for_session(session)

        return dependency

    async def require_csrf(self, request: Request) -> None:
        """Check CSRF for the current request; works as a direct call or ``Depends(...)``."""

        session = await self.current_session(request)
        verify_csrf(session, request.headers.get(self.service.settings.security.csrf_header_name))


__all__ = [
    "AuthDependencies",
    "csrf_matches",
    "current_principal",
    "current_session",
    "get_auth_service",
    "require_csrf",
    "require_permission",
    "require_principal",
    "verify_csrf",
]
