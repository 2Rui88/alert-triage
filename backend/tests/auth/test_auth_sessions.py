"""Session token/cookie primitives and the in-memory repository double."""

from __future__ import annotations

import base64
import re
from datetime import UTC, datetime, timedelta

import pytest
from starlette.responses import Response

from app.auth.session_repository import InMemorySessionRepository
from app.auth.sessions import (
    OIDC_STATE_COOKIE_NAME,
    clear_oidc_state_cookie,
    clear_session_cookie,
    create_session,
    generate_csrf_token,
    generate_session_token,
    hash_session_token,
    is_session_expired,
    set_oidc_state_cookie,
    set_session_cookie,
)
from app.core.errors import AuthenticationRequiredError, FeatureDisabledError, PermissionDeniedError
from app.domain.models import UserIdentity
from app.settings import DevUserConfig, Settings

NOW = datetime(2026, 1, 15, 12, 0, 0, tzinfo=UTC)


def _identity(roles: list[str] | None = None, services: list[str] | None = None) -> UserIdentity:
    return UserIdentity(
        id="user-1",
        display_name="User One",
        email="user1@example.test",
        tenant_id="tenant-a",
        roles=roles if roles is not None else ["viewer"],
        permissions=["incidents:read"],
        allowed_services=services,
        auth_method="dev",
    )


def _set_cookie_header(response: Response) -> str:
    headers = response.headers.getlist("set-cookie")
    assert len(headers) == 1, headers
    return headers[0]


def test_session_tokens_are_256_bit_and_random() -> None:
    token = generate_session_token()
    assert len(token) == 43  # base64url of 32 bytes without padding
    assert re.fullmatch(r"[A-Za-z0-9_-]{43}", token)
    padded = token + "=" * (-len(token) % 4)
    assert len(base64.urlsafe_b64decode(padded)) == 32  # 256 bits
    tokens = {generate_session_token() for _ in range(200)}
    assert len(tokens) == 200
    csrf_tokens = {generate_csrf_token() for _ in range(200)}
    assert len(csrf_tokens) == 200
    assert not (tokens & csrf_tokens)


def test_hash_session_token_is_sha256_hex() -> None:
    token = generate_session_token()
    digest = hash_session_token(token)
    assert re.fullmatch(r"[0-9a-f]{64}", digest)
    assert digest == hash_session_token(token)
    assert digest != hash_session_token(generate_session_token())


def test_create_session_never_contains_raw_token() -> None:
    session, raw_token = create_session(user=_identity(), now=NOW, ttl_seconds=3600)
    assert session.token_hash == hash_session_token(raw_token)
    assert session.token_hash != raw_token
    assert raw_token not in session.model_dump_json()
    assert session.csrf_token and session.csrf_token != raw_token
    assert session.csrf_token != session.token_hash
    assert session.auth_method == "dev"
    assert session.user_id == "user-1"
    assert session.tenant_id == "tenant-a"
    assert session.display_name == "User One"
    assert session.email == "user1@example.test"
    assert session.roles == ["viewer"]
    assert session.allowed_services is None
    assert session.created_at == NOW
    assert session.updated_at == NOW
    assert session.last_seen_at == NOW
    assert session.expires_at == NOW + timedelta(seconds=3600)
    assert session.id.startswith("sess_")


def test_create_session_uses_identity_fields_and_fresh_values() -> None:
    identity = _identity(roles=["responder", "viewer"], services=["checkout"])
    first, first_token = create_session(user=identity, now=NOW, ttl_seconds=60)
    second, second_token = create_session(user=identity, now=NOW, ttl_seconds=60)
    assert first.id != second.id
    assert first_token != second_token
    assert first.token_hash != second.token_hash
    assert first.csrf_token != second.csrf_token
    assert first.allowed_services == ["checkout"]
    assert first.roles == ["responder", "viewer"]
    assert first.expires_at == NOW + timedelta(seconds=60)
    with pytest.raises(ValueError):
        create_session(user=identity, now=NOW, ttl_seconds=0)


def test_session_expiry_boundary() -> None:
    session, _ = create_session(user=_identity(), now=NOW, ttl_seconds=60)
    assert is_session_expired(session, NOW) is False
    assert is_session_expired(session, NOW + timedelta(seconds=59)) is False
    assert is_session_expired(session, NOW + timedelta(seconds=60)) is True
    assert is_session_expired(session, NOW + timedelta(seconds=61)) is True
    # Naive expires_at (e.g. from a driver without tz_aware) is treated as UTC.
    naive = session.model_copy(update={"expires_at": NOW.replace(tzinfo=None) + timedelta(seconds=60)})
    assert is_session_expired(naive, NOW + timedelta(seconds=61)) is True
    assert is_session_expired(naive, NOW + timedelta(seconds=1)) is False


def test_session_cookie_flags_from_settings(base_settings: Settings) -> None:
    security = base_settings.security
    response = Response()
    set_session_cookie(response, security=security, token="tok-value")
    header = _set_cookie_header(response)
    assert header.startswith(f"{security.session_cookie_name}=tok-value;")
    assert "HttpOnly" in header
    assert "Path=/" in header
    assert "SameSite=lax" in header
    assert f"Max-Age={security.session_ttl_seconds}" in header
    assert "Secure" not in header  # test config: session_cookie_secure=false
    assert "Domain=" not in header

    secure_security = security.model_copy(update={"session_cookie_secure": True})
    secure_response = Response()
    set_session_cookie(secure_response, security=secure_security, token="tok-value")
    assert "Secure" in _set_cookie_header(secure_response)


def test_clear_session_cookie_uses_same_attributes(base_settings: Settings) -> None:
    security = base_settings.security
    response = Response()
    clear_session_cookie(response, security=security)
    header = _set_cookie_header(response)
    assert header.startswith(f'{security.session_cookie_name}="";')
    assert "HttpOnly" in header
    assert "Path=/" in header
    assert "SameSite=lax" in header
    assert "Max-Age=0" in header
    assert "Secure" not in header


def test_oidc_state_cookie_is_httponly_lax_and_short_lived(base_settings: Settings) -> None:
    security = base_settings.security
    response = Response()
    set_oidc_state_cookie(response, security=security, value="encrypted-state", max_age=600)
    header = _set_cookie_header(response)
    assert header.startswith(f"{OIDC_STATE_COOKIE_NAME}=encrypted-state;")
    assert "HttpOnly" in header
    assert "Path=/" in header
    assert "SameSite=lax" in header
    assert "Max-Age=600" in header
    assert "Secure" not in header

    secure = Response()
    secure_security = security.model_copy(update={"session_cookie_secure": True})
    set_oidc_state_cookie(secure, security=secure_security, value="v", max_age=60)
    assert "Secure" in _set_cookie_header(secure)

    cleared = Response()
    clear_oidc_state_cookie(cleared, security=security)
    clear_header = _set_cookie_header(cleared)
    assert clear_header.startswith(f'{OIDC_STATE_COOKIE_NAME}="";')
    assert "Max-Age=0" in clear_header
    assert "HttpOnly" in clear_header


async def test_in_memory_repository_roundtrip_and_isolation() -> None:
    repo = InMemorySessionRepository()
    session, raw_token = create_session(user=_identity(), now=NOW, ttl_seconds=3600)
    created = await repo.create(session)
    assert created.id == session.id
    fetched = await repo.get_by_token_hash(session.token_hash)
    assert fetched is not None
    assert fetched.id == session.id
    # Returned copies are isolated from the store.
    fetched.roles.append("admin")
    again = await repo.get_by_token_hash(session.token_hash)
    assert again is not None and again.roles == ["viewer"]

    later = NOW + timedelta(seconds=30)
    await repo.update_last_seen(session.id, now=later)
    updated = await repo.get_by_token_hash(session.token_hash)
    assert updated is not None
    assert updated.last_seen_at == later
    assert updated.updated_at == later
    assert updated.created_at == NOW

    # Unknown session id is a no-op.
    await repo.update_last_seen("sess_missing", now=later)
    # Unknown token hash returns None.
    assert await repo.get_by_token_hash(raw_token) is None  # raw token is not the stored hash

    assert await repo.delete_by_token_hash(session.token_hash) is True
    assert await repo.get_by_token_hash(session.token_hash) is None
    assert await repo.delete_by_token_hash(session.token_hash) is False
    # Deleting one session does not affect another.
    other, _ = create_session(user=_identity(), now=NOW, ttl_seconds=60)
    await repo.create(other)
    await repo.delete_by_token_hash(other.token_hash)
    with pytest.raises(ValueError):
        duplicated = session.model_copy(update={"id": "sess_dup"})
        await repo.create(session)
        await repo.create(duplicated)


def test_auth_errors_inherit_expected_taxonomy() -> None:
    # Guardrails for lead's unified error handler mapping.
    assert AuthenticationRequiredError.code == "AUTHENTICATION_REQUIRED"
    assert AuthenticationRequiredError.http_status == 401
    assert PermissionDeniedError.code == "PERMISSION_DENIED"
    assert PermissionDeniedError.http_status == 403
    assert FeatureDisabledError.code == "FEATURE_DISABLED"
    assert FeatureDisabledError.http_status == 503


# These imports exist so an accidental settings change that removes dev users is caught
# early by this module's fixtures (base_settings is loaded by conftest for every test).
def test_dev_fixture_users_available(base_settings: Settings) -> None:
    ids = [user.id for user in base_settings.auth.dev_users]
    assert {"dev-viewer", "dev-responder", "dev-admin"} <= set(ids)
    assert all(isinstance(user, DevUserConfig) for user in base_settings.auth.dev_users)
