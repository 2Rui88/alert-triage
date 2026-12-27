"""Session token primitives and browser cookie helpers.

Design choices:
- The raw bearer token is generated from 256 bits of CSPRNG entropy, returned to the
  browser exactly once and never stored. Only its SHA-256 hex digest is persisted.
- The CSRF token is a second independent random value bound to the session row; browser
  code reads it from ``SessionView`` and echoes it in the configured header on writes.
- Session expiry is stored on the document (``expires_at``) and validated on every read
  by ``AuthService``; the Mongo TTL index is only a cleanup mechanism.
"""

from __future__ import annotations

import secrets
from datetime import datetime, timedelta

from starlette.requests import Request
from starlette.responses import Response

from app.core.clock import ensure_utc
from app.core.hashing import sha256_text
from app.core.ids import new_id
from app.domain.models import Session, UserIdentity
from app.settings import SecurityConfig

SESSION_TOKEN_BYTES = 32  # 256 bits of entropy -> 43 URL-safe characters
CSRF_TOKEN_BYTES = 32

SESSION_COOKIE_PATH = "/"
# Short-lived encrypted login-state cookie (state/nonce/PKCE verifier/next) for OIDC.
OIDC_STATE_COOKIE_NAME = "alert_oidc_state"
OIDC_STATE_COOKIE_PATH = "/"


def generate_session_token() -> str:
    """Return a fresh 256-bit URL-safe session token (never persisted in plaintext)."""

    return secrets.token_urlsafe(SESSION_TOKEN_BYTES)


def generate_csrf_token() -> str:
    """Return a fresh session-bound CSRF token."""

    return secrets.token_urlsafe(CSRF_TOKEN_BYTES)


def hash_session_token(raw_token: str) -> str:
    """Hash a raw session token with SHA-256 for storage/lookup."""

    return sha256_text(raw_token)


def create_session(*, user: UserIdentity, now: datetime, ttl_seconds: int) -> tuple[Session, str]:
    """Create a new domain ``Session`` plus the raw bearer token.

    The returned raw token is the only copy; the ``Session`` holds only its SHA-256 hash.
    """

    if ttl_seconds <= 0:
        raise ValueError("session ttl_seconds must be positive")
    issued_at = ensure_utc(now)
    raw_token = generate_session_token()
    session = Session(
        id=new_id("sess"),
        token_hash=hash_session_token(raw_token),
        user_id=user.id,
        tenant_id=user.tenant_id,
        display_name=user.display_name,
        email=user.email,
        roles=list(user.roles),
        allowed_services=list(user.allowed_services) if user.allowed_services is not None else None,
        auth_method=user.auth_method,
        csrf_token=generate_csrf_token(),
        created_at=issued_at,
        updated_at=issued_at,
        expires_at=issued_at + timedelta(seconds=ttl_seconds),
        last_seen_at=issued_at,
    )
    return session, raw_token


def is_session_expired(session: Session, now: datetime) -> bool:
    """True when the session has reached/passed ``expires_at`` (UTC-aware comparison)."""

    return ensure_utc(session.expires_at) <= ensure_utc(now)


# -- browser cookies -------------------------------------------------------------
def read_session_token(request: Request, *, security: SecurityConfig) -> str | None:
    value = request.cookies.get(security.session_cookie_name)
    return value if value else None


def set_session_cookie(response: Response, *, security: SecurityConfig, token: str) -> None:
    """Set the HttpOnly session cookie with the configured lifetime/flags."""

    response.set_cookie(
        key=security.session_cookie_name,
        value=token,
        max_age=security.session_ttl_seconds,
        path=SESSION_COOKIE_PATH,
        secure=security.session_cookie_secure,
        httponly=True,
        samesite=security.session_cookie_samesite,
    )


def clear_session_cookie(response: Response, *, security: SecurityConfig) -> None:
    response.delete_cookie(
        key=security.session_cookie_name,
        path=SESSION_COOKIE_PATH,
        secure=security.session_cookie_secure,
        httponly=True,
        samesite=security.session_cookie_samesite,
    )


def read_oidc_state_cookie(request: Request) -> str | None:
    value = request.cookies.get(OIDC_STATE_COOKIE_NAME)
    return value if value else None


def set_oidc_state_cookie(response: Response, *, security: SecurityConfig, value: str, max_age: int) -> None:
    """Set the short-lived encrypted OIDC login-state cookie."""

    response.set_cookie(
        key=OIDC_STATE_COOKIE_NAME,
        value=value,
        max_age=max_age,
        path=OIDC_STATE_COOKIE_PATH,
        secure=security.session_cookie_secure,
        httponly=True,
        samesite="lax",
    )


def clear_oidc_state_cookie(response: Response, *, security: SecurityConfig) -> None:
    response.delete_cookie(
        key=OIDC_STATE_COOKIE_NAME,
        path=OIDC_STATE_COOKIE_PATH,
        secure=security.session_cookie_secure,
        httponly=True,
        samesite="lax",
    )


__all__ = [
    "CSRF_TOKEN_BYTES",
    "OIDC_STATE_COOKIE_NAME",
    "OIDC_STATE_COOKIE_PATH",
    "SESSION_COOKIE_PATH",
    "SESSION_TOKEN_BYTES",
    "clear_oidc_state_cookie",
    "clear_session_cookie",
    "create_session",
    "generate_csrf_token",
    "generate_session_token",
    "hash_session_token",
    "is_session_expired",
    "read_oidc_state_cookie",
    "read_session_token",
    "set_oidc_state_cookie",
    "set_session_cookie",
]
