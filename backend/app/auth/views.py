"""Pydantic transport views for the auth HTTP contract (``/api/v1/auth/*``)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class SessionUserView(BaseModel):
    """Server-side identity snapshot exposed to the browser (never client-supplied)."""

    id: str
    display_name: str
    email: str | None = None
    tenant_id: str
    roles: list[str]
    permissions: list[str]
    allowed_services: list[str] | None = None


class SessionView(BaseModel):
    """Response for ``GET /auth/session`` and ``POST /auth/dev/login``."""

    user: SessionUserView
    csrf_token: str
    expires_at: datetime


class DevUserView(BaseModel):
    """Public dev-login picker entry; deliberately excludes tenant/allowed_services/email."""

    id: str
    display_name: str
    roles: list[str]


class AuthConfigView(BaseModel):
    """Public auth bootstrap config (``GET /auth/config``)."""

    mode: Literal["dev", "oidc"]
    oidc_enabled: bool
    # Only populated in non-production dev mode; omitted from JSON otherwise.
    dev_users: list[DevUserView] | None = None


class DevLoginRequest(BaseModel):
    """``POST /auth/dev/login`` body: only ``user_id``; roles/tenant are never accepted."""

    model_config = ConfigDict(extra="forbid")

    user_id: str = Field(min_length=1, max_length=128)


__all__ = [
    "AuthConfigView",
    "DevLoginRequest",
    "DevUserView",
    "SessionUserView",
    "SessionView",
]
