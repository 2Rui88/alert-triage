"""YAML-backed RBAC policy (pure policy code, no FastAPI/Mongo/HTTP dependencies).

Everything security-relevant about roles lives in ``config/policies/rbac.yaml``:
role inheritance, permission sets, which roles are tenant-wide, which roles are internal
service identities, the OIDC claim-value -> local-role mapping, the fail-closed default
roles and the login/redirect hardening knobs.

Rules enforced here:
- Permissions are computed only from server-side role definitions. Unknown role names
  contribute no permissions (fail closed); the shipped login paths reject unknown roles
  before a session is created.
- OIDC claim values are mapped *only* through ``oidc.role_mapping``. A claim value such as
  ``"admin"`` is not a role unless an operator explicitly maps it.
- ``automation`` (``automation_role``) is an internal service identity. With the default
  ``oidc.allow_automation: false`` the loader rejects policy files that map login claims
  or default roles to internal roles, and dev/OIDC login never issues that role.
- ``allowed_services=null`` (all services in a tenant) is only honoured for OIDC users
  holding a ``tenant_wide`` role (admin) or for internal service principals; this module
  exposes :meth:`RBACPolicy.has_tenant_wide_access` for that decision.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

from app.auth.redirects import normalise_allowed_prefixes, sanitize_next_path
from app.domain.enums import ActorType
from app.domain.models import PrincipalSnapshot
from app.settings import (
    ConfigurationError,
    Settings,
    load_policy_config,
    load_yaml_mapping,
)

_CONFIG_TOP_LEVEL_KEYS = frozenset({"version", "automation_role", "roles", "oidc"})
_ROLE_KEYS = frozenset({"description", "inherits", "permissions", "internal_only", "tenant_wide"})
_OIDC_KEYS = frozenset(
    {
        "role_mapping",
        "default_roles",
        "allowed_login_roles",
        "allow_automation",
        "login_state_ttl_seconds",
        "http_timeout_seconds",
        "allowed_next_prefixes",
        "default_next_path",
    }
)

_DEFAULT_AUTOMATION_ROLE = "automation"
_DEFAULT_LOGIN_STATE_TTL_SECONDS = 600
_DEFAULT_HTTP_TIMEOUT_SECONDS = 10.0
_DEFAULT_NEXT_PREFIXES = ("/incidents", "/notifications")
_DEFAULT_NEXT_PATH = "/incidents"


class RBACConfigurationError(ConfigurationError):
    """Raised when the RBAC policy file is missing, malformed or unsafe."""


@dataclass(frozen=True)
class RoleDefinition:
    """A single local role as declared in YAML."""

    name: str
    description: str
    inherits: tuple[str, ...] = ()
    permissions: tuple[str, ...] = ()
    internal_only: bool = False
    tenant_wide: bool = False


@dataclass(frozen=True)
class RBACPolicy:
    """Validated, immutable RBAC policy.

    ``role_mapping`` maps raw OIDC claim values to tuples of local role names. Effective
    permissions (inheritance resolved) are cached in ``role_permissions``.
    """

    roles: Mapping[str, RoleDefinition]
    role_permissions: Mapping[str, frozenset[str]]
    role_mapping: Mapping[str, tuple[str, ...]]
    default_roles: tuple[str, ...]
    allowed_login_roles: tuple[str, ...]
    automation_role: str
    allow_automation: bool
    login_state_ttl_seconds: int
    http_timeout_seconds: float
    allowed_next_prefixes: tuple[str, ...]
    default_next_path: str

    # -- role/permission helpers -------------------------------------------------
    def permissions_for_roles(self, roles: Iterable[str]) -> frozenset[str]:
        return permissions_for_roles(self, roles)

    def permissions_for_role(self, role: str) -> frozenset[str]:
        return self.role_permissions.get(role, frozenset())

    @property
    def automation(self) -> RoleDefinition:
        return self.roles[self.automation_role]

    @property
    def automation_roles(self) -> tuple[str, ...]:
        return tuple(name for name, role in self.roles.items() if role.internal_only)

    def is_internal_only(self, role: str) -> bool:
        definition = self.roles.get(role)
        return bool(definition and definition.internal_only)

    def has_tenant_wide_access(self, roles: Iterable[str]) -> bool:
        """Whether any of these local roles may hold ``allowed_services=None``."""

        return any(self.roles[role].tenant_wide for role in roles if role in self.roles)

    def login_roles_allowed(self, roles: Iterable[str]) -> bool:
        """Whether an interactive login may be issued exactly these local roles.

        Unknown roles are rejected and internal-only roles require the explicit
        ``allow_automation`` escape hatch (off by default).
        """

        for role in roles:
            definition = self.roles.get(role)
            if definition is None:
                return False
            if definition.internal_only and not self.allow_automation:
                return False
        return True

    # -- OIDC claim mapping ------------------------------------------------------
    def resolve_oidc_roles(self, claim_values: Iterable[str] | str | None) -> tuple[str, ...]:
        return resolve_oidc_roles(self, claim_values)


# Backwards/forwards friendly spelling requested by API consumers.
RbacPolicy = RBACPolicy


def permissions_for_roles(policy: RBACPolicy, roles: Iterable[str]) -> frozenset[str]:
    """Union of effective permissions for ``roles``, resolving inheritance.

    Unknown role names are ignored: they never widen access. Role definitions and
    inheritance were validated when the policy was loaded.
    """

    granted: set[str] = set()
    for role in roles:
        if not isinstance(role, str):
            continue
        granted.update(policy.role_permissions.get(role, frozenset()))
    return frozenset(granted)


def _normalise_claim_values(claim_values: Iterable[str] | str | None) -> tuple[str, ...]:
    if claim_values is None:
        return ()
    if isinstance(claim_values, str):
        return (claim_values,)
    try:
        return tuple(value for value in claim_values if isinstance(value, str))
    except TypeError:
        return ()


def resolve_oidc_roles(policy: RBACPolicy, claim_values: Iterable[str] | str | None) -> tuple[str, ...]:
    """Map OIDC role/group claim values to local roles (fail closed).

    Only claim values present as keys in ``policy.role_mapping`` are considered; raw
    local role names are never accepted. The result is restricted to
    ``allowed_login_roles``. When nothing maps, the configured ``default_roles`` are
    returned (shipped policy: empty list, i.e. zero permissions).
    """

    mapped: set[str] = set()
    for value in _normalise_claim_values(claim_values):
        mapped.update(policy.role_mapping.get(value, ()))
    resolved = tuple(role for role in policy.roles if role in mapped and role in policy.allowed_login_roles)
    if resolved:
        return resolved
    return tuple(role for role in policy.default_roles if role in policy.allowed_login_roles)


def normalise_allowed_services(value: Sequence[str] | None) -> list[str] | None:
    """Validate/normalise a service allow-list. ``None`` means tenant-wide scope."""

    if value is None:
        return None
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise ValueError("allowed_services must be null or a list of service names")
    services: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise ValueError("allowed_services entries must be strings")
        name = item.strip()
        if not name:
            raise ValueError("allowed_services entries must be non-empty")
        if name not in services:
            services.append(name)
    return services


# -- policy loading / validation --------------------------------------------------
def _require_mapping(value: Any, *, context: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise RBACConfigurationError(f"{context} must be a mapping")
    return value


def _require_keys(value: Mapping[str, Any], allowed: frozenset[str], *, context: str) -> None:
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise RBACConfigurationError(f"{context} has unknown keys: {', '.join(map(str, unknown))}")


def _string_list(value: Any, *, context: str, allow_none: bool = False) -> tuple[str, ...]:
    if value is None:
        if allow_none:
            return ()
        raise RBACConfigurationError(f"{context} must be a list of strings")
    if not isinstance(value, list):
        raise RBACConfigurationError(f"{context} must be a list of strings")
    items: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise RBACConfigurationError(f"{context} entries must be non-empty strings")
        cleaned = item.strip()
        if cleaned not in items:
            items.append(cleaned)
    return tuple(items)


def _strict_bool(value: Any, *, context: str) -> bool:
    if not isinstance(value, bool):
        raise RBACConfigurationError(f"{context} must be a boolean")
    return value


def _positive_int(value: Any, *, context: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise RBACConfigurationError(f"{context} must be a positive integer")
    return value


def _positive_number(value: Any, *, context: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise RBACConfigurationError(f"{context} must be a positive number")
    return float(value)


def _parse_roles(raw_roles: Any) -> tuple[dict[str, RoleDefinition], dict[str, frozenset[str]]]:
    roles_raw = _require_mapping(raw_roles, context="roles")
    if not roles_raw:
        raise RBACConfigurationError("roles must not be empty")
    definitions: dict[str, RoleDefinition] = {}
    for name, raw in roles_raw.items():
        if not isinstance(name, str) or not name.strip():
            raise RBACConfigurationError("role names must be non-empty strings")
        role_raw = _require_mapping(raw, context=f"roles.{name}")
        _require_keys(role_raw, _ROLE_KEYS, context=f"roles.{name}")
        description = role_raw.get("description")
        if not isinstance(description, str) or not description.strip():
            raise RBACConfigurationError(f"roles.{name}.description must be a non-empty string")
        inherits = _string_list(role_raw.get("inherits", []), context=f"roles.{name}.inherits")
        permissions = _string_list(role_raw.get("permissions", []), context=f"roles.{name}.permissions")
        definitions[name] = RoleDefinition(
            name=name,
            description=description.strip(),
            inherits=inherits,
            permissions=permissions,
            internal_only=_strict_bool(
                role_raw.get("internal_only", False), context=f"roles.{name}.internal_only"
            ),
            tenant_wide=_strict_bool(role_raw.get("tenant_wide", False), context=f"roles.{name}.tenant_wide"),
        )

    for definition in definitions.values():
        for parent in definition.inherits:
            if parent not in definitions:
                raise RBACConfigurationError(f"roles.{definition.name} inherits unknown role {parent!r}")

    resolved: dict[str, frozenset[str]] = {}

    def _resolve(name: str, stack: tuple[str, ...]) -> frozenset[str]:
        if name in resolved:
            return resolved[name]
        if name in stack:
            cycle = " -> ".join((*stack, name))
            raise RBACConfigurationError(f"role inheritance cycle detected: {cycle}")
        definition = definitions[name]
        granted = set(definition.permissions)
        for parent in definition.inherits:
            granted.update(_resolve(parent, (*stack, name)))
        resolved[name] = frozenset(granted)
        return resolved[name]

    for name in definitions:
        _resolve(name, ())
    return definitions, resolved


def _parse_oidc_config(
    raw_oidc: Any,
    *,
    roles: Mapping[str, RoleDefinition],
    automation_role: str,
) -> dict[str, Any]:
    oidc = _require_mapping(raw_oidc, context="oidc")
    _require_keys(oidc, _OIDC_KEYS, context="oidc")

    allow_automation = _strict_bool(oidc.get("allow_automation", False), context="oidc.allow_automation")
    if not (roles[automation_role].internal_only):
        raise RBACConfigurationError(
            f"automation_role {automation_role!r} must reference a role with internal_only: true"
        )

    declared_login_roles: tuple[str, ...] | None = None
    if "allowed_login_roles" in oidc:
        declared_login_roles = _string_list(oidc["allowed_login_roles"], context="oidc.allowed_login_roles")
        for role in declared_login_roles:
            if role not in roles:
                raise RBACConfigurationError(f"oidc.allowed_login_roles references unknown role {role!r}")
            if roles[role].internal_only and not allow_automation:
                raise RBACConfigurationError(
                    f"oidc.allowed_login_roles must not include internal role {role!r} "
                    "unless oidc.allow_automation is explicitly true"
                )
    candidates = declared_login_roles if declared_login_roles is not None else tuple(roles)
    allowed_login_roles = tuple(
        role for role in candidates if role in roles and (allow_automation or not roles[role].internal_only)
    )

    raw_mapping = _require_mapping(oidc.get("role_mapping", {}), context="oidc.role_mapping")
    role_mapping: dict[str, tuple[str, ...]] = {}
    for claim_value, target in raw_mapping.items():
        if not isinstance(claim_value, str) or not claim_value.strip():
            raise RBACConfigurationError("oidc.role_mapping keys must be non-empty strings")
        targets = _string_list(
            [target] if isinstance(target, str) else target,
            context=f"oidc.role_mapping[{claim_value!r}]",
        )
        if not targets:
            raise RBACConfigurationError(f"oidc.role_mapping[{claim_value!r}] must map to a role")
        for role in targets:
            if role not in roles:
                raise RBACConfigurationError(
                    f"oidc.role_mapping[{claim_value!r}] maps to unknown role {role!r}"
                )
            if roles[role].internal_only and not allow_automation:
                raise RBACConfigurationError(
                    f"oidc.role_mapping[{claim_value!r}] must not target internal role {role!r} "
                    "unless oidc.allow_automation is explicitly true"
                )
            if role not in allowed_login_roles:
                raise RBACConfigurationError(
                    f"oidc.role_mapping[{claim_value!r}] targets role {role!r} that is not in "
                    "oidc.allowed_login_roles"
                )
        role_mapping[claim_value.strip()] = targets

    default_roles = _string_list(oidc.get("default_roles", []), context="oidc.default_roles")
    for role in default_roles:
        if role not in roles:
            raise RBACConfigurationError(f"oidc.default_roles references unknown role {role!r}")
        if role not in allowed_login_roles:
            raise RBACConfigurationError(f"oidc.default_roles role {role!r} is not allowed for OIDC login")
        if roles[role].tenant_wide:
            raise RBACConfigurationError(
                f"oidc.default_roles must not grant tenant-wide role {role!r}; admin is never automatic"
            )

    login_state_ttl_seconds = _positive_int(
        oidc.get("login_state_ttl_seconds", _DEFAULT_LOGIN_STATE_TTL_SECONDS),
        context="oidc.login_state_ttl_seconds",
    )
    http_timeout_seconds = _positive_number(
        oidc.get("http_timeout_seconds", _DEFAULT_HTTP_TIMEOUT_SECONDS),
        context="oidc.http_timeout_seconds",
    )

    raw_prefixes = oidc.get("allowed_next_prefixes", list(_DEFAULT_NEXT_PREFIXES))
    prefixes = normalise_allowed_prefixes(raw_prefixes if isinstance(raw_prefixes, list) else [])
    if not prefixes or len(prefixes) != len(raw_prefixes if isinstance(raw_prefixes, list) else []):
        raise RBACConfigurationError(
            "oidc.allowed_next_prefixes must be a non-empty list of absolute path prefixes such as /incidents"
        )
    default_next_path = oidc.get("default_next_path", _DEFAULT_NEXT_PATH)
    if not isinstance(default_next_path, str) or not default_next_path:
        raise RBACConfigurationError("oidc.default_next_path must be a non-empty string")
    safe_default = sanitize_next_path(
        default_next_path,
        allowed_prefixes=prefixes,
        default_path=default_next_path,
    )
    if safe_default != default_next_path:
        raise RBACConfigurationError(
            "oidc.default_next_path must be a safe path under oidc.allowed_next_prefixes"
        )

    return {
        "role_mapping": role_mapping,
        "default_roles": default_roles,
        "allowed_login_roles": allowed_login_roles,
        "allow_automation": allow_automation,
        "login_state_ttl_seconds": login_state_ttl_seconds,
        "http_timeout_seconds": http_timeout_seconds,
        "allowed_next_prefixes": prefixes,
        "default_next_path": default_next_path,
    }


def parse_rbac_policy(raw: Mapping[str, Any], *, source: str = "<memory>") -> RBACPolicy:
    """Validate an already-parsed policy mapping and return an :class:`RBACPolicy`."""

    if not isinstance(raw, Mapping):
        raise RBACConfigurationError(f"RBAC policy {source} must be a mapping")
    _require_keys(raw, _CONFIG_TOP_LEVEL_KEYS, context=f"RBAC policy {source}")
    version = raw.get("version", 1)
    if isinstance(version, bool) or version not in (1, "1"):
        raise RBACConfigurationError(f"Unsupported RBAC policy version {version!r} in {source}")

    roles, role_permissions = _parse_roles(raw.get("roles"))

    automation_role = raw.get("automation_role", _DEFAULT_AUTOMATION_ROLE)
    if not isinstance(automation_role, str) or not automation_role.strip():
        raise RBACConfigurationError("automation_role must be a non-empty string")
    automation_role = automation_role.strip()
    if automation_role not in roles:
        raise RBACConfigurationError(
            f"automation_role {automation_role!r} is not defined in the roles section"
        )

    oidc = _parse_oidc_config(raw.get("oidc", {}), roles=roles, automation_role=automation_role)

    return RBACPolicy(
        roles=MappingProxyType(roles),
        role_permissions=MappingProxyType(role_permissions),
        role_mapping=MappingProxyType(oidc["role_mapping"]),
        default_roles=oidc["default_roles"],
        allowed_login_roles=oidc["allowed_login_roles"],
        automation_role=automation_role,
        allow_automation=oidc["allow_automation"],
        login_state_ttl_seconds=oidc["login_state_ttl_seconds"],
        http_timeout_seconds=oidc["http_timeout_seconds"],
        allowed_next_prefixes=oidc["allowed_next_prefixes"],
        default_next_path=oidc["default_next_path"],
    )


def load_rbac(settings: Settings | None = None, *, path: str | Path | None = None) -> RBACPolicy:
    """Load and validate the RBAC/OIDC-mapping YAML.

    With ``settings`` the file is ``settings.config_dir / settings.auth.oidc.role_mapping_file``
    (environment placeholders expanded). ``path`` loads an explicit file instead.
    """

    try:
        if path is not None:
            resolved = Path(path).resolve()
            raw = load_yaml_mapping(resolved)
        else:
            if settings is None:
                raise RBACConfigurationError("load_rbac requires settings or an explicit path")
            relative = settings.auth.oidc.role_mapping_file
            resolved = (settings.config_dir / relative).resolve()
            raw = load_policy_config(settings, relative)
    except RBACConfigurationError:
        raise
    except ConfigurationError as exc:
        raise RBACConfigurationError(f"Cannot load RBAC policy: {exc}") from exc
    return parse_rbac_policy(raw, source=str(resolved))


# -- internal automation service principal ----------------------------------------
def build_automation_principal(
    policy: RBACPolicy,
    tenant_id: str,
    *,
    actor_id: str = "alert-intake",
    allowed_services: Sequence[str] | None = None,
    display_name: str | None = None,
) -> PrincipalSnapshot:
    """Build the server-side principal for webhook-triggered automatic investigations.

    The caller (webhook/intake code) must pass a server-derived tenant id; browsers never
    supply it. This is the only supported way to obtain the internal automation role: the
    role must be declared with ``internal_only: true`` and interactive login paths refuse
    it (see :meth:`RBACPolicy.login_roles_allowed` and :func:`resolve_oidc_roles`).
    """

    if not isinstance(tenant_id, str) or not tenant_id.strip():
        raise RBACConfigurationError("tenant_id is required to build the automation principal")
    definition = policy.roles.get(policy.automation_role)
    if definition is None or not definition.internal_only:
        raise RBACConfigurationError(
            f"automation role {policy.automation_role!r} is not configured as internal_only"
        )
    try:
        services = normalise_allowed_services(allowed_services)
    except ValueError as exc:
        raise RBACConfigurationError(str(exc)) from exc
    return PrincipalSnapshot(
        actor_type=ActorType.SERVICE,
        actor_id=actor_id,
        display_name=display_name or "Alert intake automation",
        tenant_id=tenant_id.strip(),
        roles=[policy.automation_role],
        permissions=sorted(permissions_for_roles(policy, [policy.automation_role])),
        allowed_services=services,
        auth_method="internal_service",
    )


__all__ = [
    "RBACConfigurationError",
    "RBACPolicy",
    "RbacPolicy",
    "RoleDefinition",
    "build_automation_principal",
    "load_rbac",
    "normalise_allowed_services",
    "parse_rbac_policy",
    "permissions_for_roles",
    "resolve_oidc_roles",
]
