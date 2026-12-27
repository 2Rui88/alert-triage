"""HTTP routes for the authentication contract (``/api/v1/auth/*``).

Mounting: this module exports ``router = APIRouter(prefix="/auth", tags=["auth"])``. The
lead includes it with ``app.include_router(auth_router, prefix=settings.app.api_prefix)``
so the final paths are ``/api/v1/auth/config``, ``/auth/session``, etc.

The router resolves ``AuthService`` from ``request.app.state.auth_service`` (see
``app.auth.dependencies.get_auth_service``). Errors are raised as
``app.core.errors.ApplicationError`` subclasses and mapped by the lead's unified handler:
- ``FeatureDisabledError`` (503, ``FEATURE_DISABLED``) when dev login / OIDC login is not
  enabled for the configured environment/mode (production never exposes dev login);
- ``AuthenticationRequiredError`` (401, ``AUTHENTICATION_REQUIRED``) for missing/expired/
  unknown session cookies and unknown dev users (no user enumeration);
- ``CsrfValidationError`` (403, ``CSRF_VALIDATION_FAILED``) for missing/wrong CSRF header
  on logout; the session is only deleted after CSRF verification succeeds.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import RedirectResponse

from app.auth.dependencies import get_auth_service, verify_csrf
from app.auth.errors import OIDC_DENIED, OIDCError
from app.auth.service import AuthService
from app.auth.sessions import (
    clear_oidc_state_cookie,
    clear_session_cookie,
    read_oidc_state_cookie,
    read_session_token,
    set_oidc_state_cookie,
    set_session_cookie,
)
from app.auth.views import AuthConfigView, DevLoginRequest, SessionView
from app.core.errors import AuthenticationRequiredError, FeatureDisabledError

router = APIRouter(prefix="/auth", tags=["auth"])


@router.get("/config", response_model=AuthConfigView, response_model_exclude_none=True)
async def get_auth_config(
    service: AuthService = Depends(get_auth_service),
) -> AuthConfigView:
    """Public bootstrap config. ``dev_users`` is present only in non-production dev mode."""

    return service.auth_config()


@router.get("/oidc/login", response_class=RedirectResponse)
async def oidc_login(
    next_path: str | None = Query(default=None, alias="next"),
    service: AuthService = Depends(get_auth_service),
) -> RedirectResponse:
    """Start the OIDC authorization-code + PKCE flow and redirect to the IdP."""

    try:
        start = await service.start_oidc_login(next_path)
    except OIDCError as exc:
        # Discovery/network failure: fixed error code only, never provider details.
        response = RedirectResponse(url=service.build_login_error_redirect(exc.public_code), status_code=302)
        clear_oidc_state_cookie(response, security=service.settings.security)
        return response
    response = RedirectResponse(url=start.authorization_url, status_code=302)
    set_oidc_state_cookie(
        response,
        security=service.settings.security,
        value=start.state_cookie,
        max_age=start.state_ttl_seconds,
    )
    return response


@router.get("/oidc/callback", response_class=RedirectResponse)
async def oidc_callback(
    request: Request,
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
    service: AuthService = Depends(get_auth_service),
) -> RedirectResponse:
    """Validate the OIDC callback, create a session cookie and redirect to the frontend.

    The encrypted state cookie is always cleared. Failures redirect to
    ``{frontend_base_url}/login?error=<fixed code>`` without reflecting IdP error details.
    """

    if not service.oidc_login_enabled:
        raise FeatureDisabledError("OIDC login is disabled in this environment")
    state_cookie = read_oidc_state_cookie(request)

    def _failure(public_code: str) -> RedirectResponse:
        response = RedirectResponse(url=service.build_login_error_redirect(public_code), status_code=302)
        clear_oidc_state_cookie(response, security=service.settings.security)
        return response

    if error:
        # The IdP reported an error (e.g. access_denied). Do not echo its text.
        return _failure(OIDC_DENIED)
    try:
        completion = await service.complete_oidc_callback(code=code, state=state, state_cookie=state_cookie)
    except OIDCError as exc:
        return _failure(exc.public_code)

    response = RedirectResponse(url=service.build_frontend_redirect(completion.next_path), status_code=302)
    clear_oidc_state_cookie(response, security=service.settings.security)
    set_session_cookie(response, security=service.settings.security, token=completion.issued.token)
    return response


@router.post("/dev/login", response_model=SessionView)
async def dev_login(
    payload: DevLoginRequest,
    response: Response,
    service: AuthService = Depends(get_auth_service),
) -> SessionView:
    """Sign in a configured development user (non-production dev mode only)."""

    issued = await service.login_dev(payload.user_id)
    set_session_cookie(response, security=service.settings.security, token=issued.token)
    return service.session_view(issued.session)


@router.get("/session", response_model=SessionView)
async def get_session(
    request: Request,
    service: AuthService = Depends(get_auth_service),
) -> SessionView:
    """Return the current session view; 401 when the cookie is missing/expired/invalid."""

    token = read_session_token(request, security=service.settings.security)
    session = await service.authenticate_cookie(token)
    if session is None:
        raise AuthenticationRequiredError("Authentication is required")
    return service.session_view(session)


@router.post("/logout", status_code=204)
async def logout(
    request: Request,
    service: AuthService = Depends(get_auth_service),
) -> Response:
    """Delete the current session after CSRF verification and clear the cookie."""

    token = read_session_token(request, security=service.settings.security)
    session = await service.authenticate_cookie(token)
    if session is None:
        raise AuthenticationRequiredError("Authentication is required")
    verify_csrf(session, request.headers.get(service.settings.security.csrf_header_name))
    if token is not None:
        await service.logout(token)
    response = Response(status_code=204)
    clear_session_cookie(response, security=service.settings.security)
    return response


__all__ = ["router"]
