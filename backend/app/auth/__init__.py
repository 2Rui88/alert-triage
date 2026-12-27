"""Authentication, RBAC and session security for the alert triage platform.

Public integration surface for bootstrap / API routes / webhook intake:

- :func:`create_auth_service` (``AuthService`` / alias ``AuthRuntime``): sessions, dev
  login, OIDC login, principal construction. Bootstrap stores it as
  ``app.state.auth_service``.
- :class:`MongoSessionRepository` / :class:`InMemorySessionRepository` and
  :func:`ensure_session_indexes`: session persistence (indexes use the same names as
  migration ``0001_initial_indexes``; ``ensure_indexes`` is idempotent).
- :func:`load_rbac`, :class:`RBACPolicy`, :func:`permissions_for_roles`,
  :func:`resolve_oidc_roles`, :func:`build_automation_principal`: YAML policy and the
  internal automation principal factory.
- :mod:`app.auth.dependencies`: ``AuthDependencies``, ``current_session``,
  ``current_principal``, ``require_permission``, ``require_principal``, ``require_csrf``,
  ``verify_csrf``, ``get_auth_service``.
- :mod:`app.auth.oidc`: ``OIDCService``, ``OIDCStateCodec``, ``resolve_oidc_identity``,
  ``generate_pkce_pair`` (protocol logic, injectable ``httpx.AsyncClient``).
- :mod:`app.auth.sessions`: token/cookie helpers.
- :mod:`app.auth.views`: ``SessionView``, ``SessionUserView``, ``AuthConfigView``,
  ``DevUserView``, ``DevLoginRequest``.
"""

from app.auth.dependencies import (
    AuthDependencies,
    csrf_matches,
    current_principal,
    current_session,
    get_auth_service,
    require_csrf,
    require_permission,
    require_principal,
    verify_csrf,
)
from app.auth.errors import (
    CsrfValidationError,
    OIDCClaimsError,
    OIDCError,
    OIDCProviderError,
    OIDCStateError,
)
from app.auth.oidc import (
    OIDCCallbackResult,
    OIDCIdentity,
    OIDCLoginStart,
    OIDCLoginState,
    OIDCService,
    OIDCStateCodec,
    generate_pkce_pair,
    resolve_oidc_identity,
)
from app.auth.rbac import (
    RBACConfigurationError,
    RBACPolicy,
    RbacPolicy,
    RoleDefinition,
    build_automation_principal,
    load_rbac,
    normalise_allowed_services,
    parse_rbac_policy,
    permissions_for_roles,
    resolve_oidc_roles,
)
from app.auth.redirects import (
    build_frontend_url,
    build_login_error_path,
    normalise_allowed_prefixes,
    sanitize_next_path,
)
from app.auth.service import (
    AuthRuntime,
    AuthService,
    IssuedSession,
    OIDCLoginCompletion,
    create_auth_service,
)
from app.auth.session_repository import (
    InMemorySessionRepository,
    MongoSessionRepository,
    ensure_session_indexes,
)
from app.auth.sessions import (
    OIDC_STATE_COOKIE_NAME,
    clear_oidc_state_cookie,
    clear_session_cookie,
    set_oidc_state_cookie,
    set_session_cookie,
)
from app.auth.views import (
    AuthConfigView,
    DevLoginRequest,
    DevUserView,
    SessionUserView,
    SessionView,
)

__all__ = [
    "AuthConfigView",
    "AuthDependencies",
    "AuthRuntime",
    "AuthService",
    "CsrfValidationError",
    "DevLoginRequest",
    "DevUserView",
    "InMemorySessionRepository",
    "IssuedSession",
    "MongoSessionRepository",
    "OIDCCallbackResult",
    "OIDCClaimsError",
    "OIDCError",
    "OIDCIdentity",
    "OIDCLoginCompletion",
    "OIDCLoginStart",
    "OIDCLoginState",
    "OIDCProviderError",
    "OIDCService",
    "OIDCStateCodec",
    "OIDCStateError",
    "OIDC_STATE_COOKIE_NAME",
    "RBACConfigurationError",
    "RBACPolicy",
    "RbacPolicy",
    "RoleDefinition",
    "SessionUserView",
    "SessionView",
    "build_automation_principal",
    "build_frontend_url",
    "build_login_error_path",
    "clear_oidc_state_cookie",
    "clear_session_cookie",
    "create_auth_service",
    "csrf_matches",
    "current_principal",
    "current_session",
    "ensure_session_indexes",
    "generate_pkce_pair",
    "get_auth_service",
    "load_rbac",
    "normalise_allowed_prefixes",
    "normalise_allowed_services",
    "parse_rbac_policy",
    "permissions_for_roles",
    "require_csrf",
    "require_permission",
    "require_principal",
    "resolve_oidc_identity",
    "resolve_oidc_roles",
    "sanitize_next_path",
    "set_oidc_state_cookie",
    "set_session_cookie",
    "verify_csrf",
]
