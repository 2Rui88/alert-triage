"""Authentication/authorization error types and fixed public OIDC failure codes."""

from __future__ import annotations

from app.core.errors import PermissionDeniedError

# Fixed, non-sensitive codes that may be reflected to the browser as
# ``/login?error=<code>``. Provider responses, exception text and token contents must
# never be placed in the redirect URL.
OIDC_STATE_INVALID = "oidc_state_invalid"
OIDC_FAILED = "oidc_failed"
OIDC_DENIED = "oidc_denied"
OIDC_UNAVAILABLE = "oidc_unavailable"

PUBLIC_OIDC_ERROR_CODES = frozenset({OIDC_STATE_INVALID, OIDC_FAILED, OIDC_DENIED, OIDC_UNAVAILABLE})


class CsrfValidationError(PermissionDeniedError):
    """A cookie-authenticated write request did not carry the session-bound CSRF token."""

    code = "CSRF_VALIDATION_FAILED"


class OIDCError(Exception):
    """OIDC login failure carrying only a fixed public code.

    ``str(exc)`` is intended for server-side diagnostics and may mention provider
    details; routes only ever use :attr:`public_code`.
    """

    def __init__(self, message: str, *, public_code: str = OIDC_FAILED) -> None:
        super().__init__(message)
        self.public_code = public_code if public_code in PUBLIC_OIDC_ERROR_CODES else OIDC_FAILED


class OIDCStateError(OIDCError):
    """The login-state cookie / state parameter is missing, tampered, stale or mismatched."""

    def __init__(self, message: str) -> None:
        super().__init__(message, public_code=OIDC_STATE_INVALID)


class OIDCProviderError(OIDCError):
    """Discovery, token exchange, JWKS or ID token validation failed."""

    def __init__(self, message: str, *, public_code: str = OIDC_FAILED) -> None:
        super().__init__(message, public_code=public_code)


class OIDCClaimsError(OIDCError):
    """The validated claims are insufficient or malformed for building a local identity."""

    def __init__(self, message: str) -> None:
        super().__init__(message, public_code=OIDC_FAILED)


__all__ = [
    "CsrfValidationError",
    "OIDCClaimsError",
    "OIDCError",
    "OIDCProviderError",
    "OIDCStateError",
    "OIDC_DENIED",
    "OIDC_FAILED",
    "OIDC_STATE_INVALID",
    "OIDC_UNAVAILABLE",
    "PUBLIC_OIDC_ERROR_CODES",
]
