"""Authentication application service (dev login, OIDC login, sessions, principals).

Transport-agnostic: no FastAPI types are imported here. The auth router and reusable
dependencies in ``app.auth.dependencies`` call this service.

Bootstrap wiring::

    auth_service = create_auth_service(
        settings,
        repository_set.sessions,           # anything matching SessionRepository
        clock=SystemClock(),
        http_client=None,                  # optional injected httpx.AsyncClient
    )
    app.state.auth_service = auth_service
    await auth_service.ensure_indexes()    # idempotent; optional if migrations ran
    ...
    await auth_service.aclose()            # close an internally created httpx client

Security rules:
- Dev login exists only when ``settings.app.environment != "production"`` and
  ``settings.auth.mode == "dev"``; it looks the user up in trusted server-side YAML and
  rejects unknown users, unknown roles and any internal-only (automation) role.
- OIDC login exists only when ``settings.auth.mode == "oidc"`` and the OIDC config is
  complete. Identity comes from verified ID-token claims; role mapping comes from
  ``rbac.yaml``; the tenant and service scope are server-derived.
- Every session read validates ``expires_at`` against the injected clock (TTL indexes are
  only cleanup); expired sessions are deleted and reported as unauthenticated.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import httpx

from app.auth.oidc import OIDCLoginStart, OIDCService
from app.auth.rbac import (
    RBACPolicy,
    build_automation_principal,
    load_rbac,
    normalise_allowed_services,
    permissions_for_roles,
)
from app.auth.redirects import build_frontend_url, build_login_error_path, sanitize_next_path
from app.auth.sessions import (
    create_session,
    hash_session_token,
    is_session_expired,
)
from app.auth.views import AuthConfigView, DevUserView, SessionUserView, SessionView
from app.core.clock import Clock, SystemClock, ensure_utc
from app.core.errors import (
    AuthenticationRequiredError,
    FeatureDisabledError,
    PermissionDeniedError,
)
from app.core.hashing import constant_time_equals
from app.domain.enums import ActorType
from app.domain.models import PrincipalSnapshot, Session, UserIdentity
from app.domain.ports import SessionRepository
from app.settings import Settings


@dataclass(frozen=True, slots=True)
class IssuedSession:
    """A newly created session. ``token`` is the raw cookie value and is never stored."""

    session: Session
    token: str


@dataclass(frozen=True, slots=True)
class OIDCLoginCompletion:
    """Result of a successful OIDC callback: an issued session plus the safe next path."""

    issued: IssuedSession
    next_path: str


class AuthService:
    """Server-side authentication, session lifecycle and principal construction."""

    def __init__(
        self,
        settings: Settings,
        session_repository: SessionRepository,
        *,
        clock: Clock | None = None,
        rbac: RBACPolicy | None = None,
        oidc_service: OIDCService | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings
        self.clock: Clock = clock or SystemClock()
        self.rbac: RBACPolicy = rbac or load_rbac(settings=settings)
        self.session_repository = session_repository
        self._external_http_client = http_client
        if oidc_service is not None:
            self.oidc: OIDCService | None = oidc_service
        elif self.oidc_login_enabled:
            self.oidc = OIDCService(
                oidc=settings.auth.oidc,
                policy=self.rbac,
                clock=self.clock,
                http_client=http_client,
            )
        else:
            self.oidc = None

    # -- capability flags ---------------------------------------------------------------
    @property
    def oidc_configured(self) -> bool:
        oidc = self.settings.auth.oidc
        return bool(oidc.issuer and oidc.client_id and oidc.client_secret and oidc.redirect_uri)

    @property
    def oidc_login_enabled(self) -> bool:
        return self.settings.auth.mode == "oidc" and self.oidc_configured

    @property
    def dev_login_enabled(self) -> bool:
        return self.settings.app.environment != "production" and self.settings.auth.mode == "dev"

    # -- public config view -------------------------------------------------------------
    def auth_config(self) -> AuthConfigView:
        """Public ``GET /auth/config`` payload. Dev users are exposed only in dev mode."""

        dev_users: list[DevUserView] | None = None
        if self.dev_login_enabled:
            # Only identities that are actually allowed to sign in are advertised; an
            # accidental automation entry in dev_users never appears in the picker.
            dev_users = [
                DevUserView(id=user.id, display_name=user.display_name, roles=list(user.roles))
                for user in self.settings.auth.dev_users
                if self.rbac.login_roles_allowed(user.roles)
            ]
        return AuthConfigView(
            mode=self.settings.auth.mode,
            oidc_enabled=self.oidc_login_enabled,
            dev_users=dev_users,
        )

    # -- dev login ----------------------------------------------------------------------
    async def login_dev(self, user_id: str) -> IssuedSession:
        """Sign in a configured dev user. Only available in non-production dev mode."""

        if not self.dev_login_enabled:
            raise FeatureDisabledError("Development login is disabled in this environment")
        user = next((item for item in self.settings.auth.dev_users if item.id == user_id), None)
        if user is None:
            # Do not confirm whether an id exists.
            raise AuthenticationRequiredError("Login failed")
        if not user.tenant_id.strip():
            raise PermissionDeniedError("This identity is not allowed to sign in interactively")
        if not self.rbac.login_roles_allowed(user.roles):
            # Unknown roles or internal-only roles (automation) are never issued a session.
            raise PermissionDeniedError("This identity is not allowed to sign in interactively")
        try:
            allowed_services = normalise_allowed_services(user.allowed_services)
        except ValueError as exc:
            raise PermissionDeniedError("This identity is not allowed to sign in interactively") from exc
        roles = list(user.roles)
        identity = UserIdentity(
            id=user.id,
            display_name=user.display_name,
            email=user.email,
            tenant_id=user.tenant_id.strip(),
            roles=roles,
            permissions=sorted(permissions_for_roles(self.rbac, roles)),
            allowed_services=allowed_services,
            auth_method="dev",
        )
        return await self._issue_session(identity)

    # -- OIDC login ---------------------------------------------------------------------
    async def start_oidc_login(self, next_path: str | None = None) -> OIDCLoginStart:
        if not self.oidc_login_enabled or self.oidc is None:
            raise FeatureDisabledError("OIDC login is disabled in this environment")
        return await self.oidc.start_login(next_path)

    async def complete_oidc_callback(
        self,
        *,
        code: str | None,
        state: str | None,
        state_cookie: str | None,
    ) -> OIDCLoginCompletion:
        if not self.oidc_login_enabled or self.oidc is None:
            raise FeatureDisabledError("OIDC login is disabled in this environment")
        result = await self.oidc.complete_callback(code=code, state=state, state_cookie=state_cookie)
        identity = result.identity
        user_identity = UserIdentity(
            id=identity.user_id,
            display_name=identity.display_name,
            email=identity.email,
            tenant_id=identity.tenant_id,
            roles=list(identity.roles),
            permissions=list(identity.permissions),
            allowed_services=(
                list(identity.allowed_services) if identity.allowed_services is not None else None
            ),
            auth_method="oidc",
        )
        issued = await self._issue_session(user_identity)
        return OIDCLoginCompletion(issued=issued, next_path=result.next_path)

    # -- redirects ----------------------------------------------------------------------
    def build_frontend_redirect(self, next_path: str | None) -> str:
        """Build the absolute frontend URL for a sanitised post-login/next path."""

        safe = sanitize_next_path(
            next_path,
            allowed_prefixes=self.rbac.allowed_next_prefixes,
            default_path=self.rbac.default_next_path,
        )
        return build_frontend_url(self.settings.app.frontend_base_url, safe)

    def build_login_error_redirect(self, public_code: str) -> str:
        """Build ``{frontend_base_url}/login?error=<fixed code>``."""

        return build_frontend_url(self.settings.app.frontend_base_url, build_login_error_path(public_code))

    # -- session issue / read / revoke --------------------------------------------------
    async def _issue_session(self, identity: UserIdentity) -> IssuedSession:
        now = ensure_utc(self.clock.now())
        session, raw_token = create_session(
            user=identity,
            now=now,
            ttl_seconds=self.settings.security.session_ttl_seconds,
        )
        await self.session_repository.create(session)
        return IssuedSession(session=session, token=raw_token)

    async def resolve_session(self, raw_token: str | None) -> Session | None:
        """Resolve a raw cookie token to a live session, or ``None``.

        Checks the SHA-256 hash, compares hashes defensively, and *always* validates
        ``expires_at`` against the injected clock. Expired rows are deleted eagerly.
        """

        if not raw_token or not isinstance(raw_token, str):
            return None
        token_hash = hash_session_token(raw_token)
        session = await self.session_repository.get_by_token_hash(token_hash)
        if session is None:
            return None
        if not constant_time_equals(session.token_hash, token_hash):
            return None
        now = ensure_utc(self.clock.now())
        if is_session_expired(session, now):
            await self.session_repository.delete_by_token_hash(token_hash)
            return None
        await self.session_repository.update_last_seen(session.id, now=now)
        return session.model_copy(update={"last_seen_at": now, "updated_at": now})

    async def authenticate_cookie(self, raw_token: str | None) -> Session | None:
        """Alias of :meth:`resolve_session` for cookie-authenticated requests."""

        return await self.resolve_session(raw_token)

    async def logout(self, raw_token: str | None) -> bool:
        """Delete the session bound to this raw token; returns whether a row was removed."""

        if not raw_token or not isinstance(raw_token, str):
            return False
        return await self.session_repository.delete_by_token_hash(hash_session_token(raw_token))

    # -- views / principals -------------------------------------------------------------
    def session_view(self, session: Session) -> SessionView:
        """Build ``SessionView`` with permissions recomputed from current RBAC config."""

        return SessionView(
            user=SessionUserView(
                id=session.user_id,
                display_name=session.display_name,
                email=session.email,
                tenant_id=session.tenant_id,
                roles=list(session.roles),
                permissions=sorted(permissions_for_roles(self.rbac, session.roles)),
                allowed_services=(
                    list(session.allowed_services) if session.allowed_services is not None else None
                ),
            ),
            csrf_token=session.csrf_token,
            expires_at=ensure_utc(session.expires_at),
        )

    def principal_for_session(self, session: Session) -> PrincipalSnapshot:
        """Server-derived principal snapshot used by workflow runs and audit records."""

        return PrincipalSnapshot(
            actor_type=ActorType.USER,
            actor_id=session.user_id,
            display_name=session.display_name,
            tenant_id=session.tenant_id,
            roles=list(session.roles),
            permissions=sorted(permissions_for_roles(self.rbac, session.roles)),
            allowed_services=(
                list(session.allowed_services) if session.allowed_services is not None else None
            ),
            auth_method=session.auth_method,
        )

    def build_service_principal(
        self,
        *,
        actor_id: str = "alert-intake",
        tenant_id: str,
        allowed_services: Sequence[str] | None = None,
        display_name: str | None = None,
    ) -> PrincipalSnapshot:
        """Build the internal automation (webhook auto-investigation) principal."""

        return build_automation_principal(
            self.rbac,
            tenant_id,
            actor_id=actor_id,
            allowed_services=allowed_services,
            display_name=display_name,
        )

    # -- maintenance --------------------------------------------------------------------
    async def ensure_indexes(self) -> None:
        """Call the repository's idempotent ``ensure_indexes`` when it exposes one."""

        ensure = getattr(self.session_repository, "ensure_indexes", None)
        if callable(ensure):
            await ensure()

    async def aclose(self) -> None:
        """Release the internally owned HTTP client (injected clients stay caller-owned)."""

        if self.oidc is not None:
            await self.oidc.aclose()


# The lead's bootstrap may refer to the runtime/factory by either name.
AuthRuntime = AuthService


def create_auth_service(
    settings: Settings,
    session_repository: SessionRepository,
    *,
    clock: Clock | None = None,
    rbac: RBACPolicy | None = None,
    oidc_service: OIDCService | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> AuthService:
    """Factory used by bootstrap: ``app.state.auth_service = create_auth_service(...)``."""

    return AuthService(
        settings=settings,
        session_repository=session_repository,
        clock=clock,
        rbac=rbac,
        oidc_service=oidc_service,
        http_client=http_client,
    )


__all__ = [
    "AuthRuntime",
    "AuthService",
    "IssuedSession",
    "OIDCLoginCompletion",
    "create_auth_service",
]
