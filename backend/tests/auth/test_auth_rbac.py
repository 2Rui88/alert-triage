"""RBAC policy tests: matrix, inheritance, OIDC mapping, fail-closed defaults, automation."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from app.auth import (
    RBACConfigurationError,
    RBACPolicy,
    RoleDefinition,
    build_automation_principal,
    load_rbac,
    permissions_for_roles,
    resolve_oidc_roles,
)
from app.domain.enums import ActorType
from app.settings import Settings

VIEWER_PERMISSIONS = {"incidents:read", "notifications:read", "notifications:mark_read"}
RESPONDER_EXTRA = {
    "incidents:create_manual",
    "incidents:ask",
    "incidents:feedback",
    "tools:invoke",
    "tools:git:read",
    "tools:logs:read",
    "tools:mongo:read",
    "tools:feishu:read",
    "tools:fixture:read",
}
READ_TOOL_PERMISSIONS = {
    "tools:invoke",
    "tools:git:read",
    "tools:logs:read",
    "tools:mongo:read",
    "tools:feishu:read",
    "tools:fixture:read",
}
AUTOMATION_PERMISSIONS = {"incidents:read", "incidents:ask"} | READ_TOOL_PERMISSIONS
ADMIN_EXTRA = {"audit:read", "admin:tools:read"}


def _raw_policy(settings: Settings) -> dict[str, Any]:
    path = Path(settings.config_dir) / "policies" / "rbac.yaml"
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _write_policy(tmp_path: Path, settings: Settings, mutate: Any) -> Path:
    raw = _raw_policy(settings)
    mutate(raw)
    path = tmp_path / "rbac.yaml"
    path.write_text(yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return path


# -- shipped policy --------------------------------------------------------------------
def test_shipped_permission_matrix(rbac_policy: RBACPolicy) -> None:
    viewer = permissions_for_roles(rbac_policy, ["viewer"])
    responder = permissions_for_roles(rbac_policy, ["responder"])
    automation = permissions_for_roles(rbac_policy, ["automation"])
    admin = permissions_for_roles(rbac_policy, ["admin"])

    assert viewer == VIEWER_PERMISSIONS
    assert responder == VIEWER_PERMISSIONS | RESPONDER_EXTRA
    assert automation == AUTOMATION_PERMISSIONS
    assert admin == VIEWER_PERMISSIONS | RESPONDER_EXTRA | ADMIN_EXTRA

    # Inheritance direction: viewer ⊂ responder ⊂ admin.
    assert viewer < responder < admin
    # automation is independent: no notifications, no manual create/feedback, no audit/admin.
    assert "notifications:read" not in automation
    assert "notifications:mark_read" not in automation
    assert "incidents:create_manual" not in automation
    assert "incidents:feedback" not in automation
    assert "audit:read" not in automation
    assert "admin:tools:read" not in automation
    # Only admin gets audit/admin tools; responder does not.
    assert {"audit:read", "admin:tools:read"}.isdisjoint(responder)
    # Nothing in Phase 1 grants write/execute/approval style permissions.
    for permissions in (viewer, responder, automation, admin):
        assert not any(
            marker in permission
            for permission in permissions
            for marker in ("write", "execute", "approve", "delete", "admin:write")
        )


def test_shipped_role_definitions_and_metadata(rbac_policy: RBACPolicy) -> None:
    assert list(rbac_policy.roles) == ["viewer", "responder", "automation", "admin"]
    assert rbac_policy.roles["viewer"].inherits == ()
    assert rbac_policy.roles["responder"].inherits == ("viewer",)
    assert rbac_policy.roles["automation"].inherits == ()
    assert rbac_policy.roles["admin"].inherits == ("responder",)
    assert rbac_policy.roles["automation"].internal_only is True
    assert rbac_policy.roles["viewer"].internal_only is False
    assert rbac_policy.roles["responder"].internal_only is False
    assert rbac_policy.roles["admin"].internal_only is False
    assert rbac_policy.roles["admin"].tenant_wide is True
    assert rbac_policy.roles["viewer"].tenant_wide is False
    assert rbac_policy.roles["responder"].tenant_wide is False
    assert all(role.description for role in rbac_policy.roles.values())
    assert rbac_policy.automation_role == "automation"
    assert rbac_policy.automation == rbac_policy.roles["automation"]
    assert rbac_policy.automation_roles == ("automation",)
    assert rbac_policy.role_permissions["admin"] == frozenset(
        VIEWER_PERMISSIONS | RESPONDER_EXTRA | ADMIN_EXTRA
    )


def test_shipped_oidc_mapping_and_defaults(rbac_policy: RBACPolicy) -> None:
    assert dict(rbac_policy.role_mapping) == {
        "alert-triage-viewers": ("viewer",),
        "alert-triage-responders": ("responder",),
        "alert-triage-admins": ("admin",),
    }
    assert "automation" not in {role for targets in rbac_policy.role_mapping.values() for role in targets}
    assert rbac_policy.default_roles == ()
    assert rbac_policy.allow_automation is False
    assert set(rbac_policy.allowed_login_roles) == {"viewer", "responder", "admin"}
    assert rbac_policy.login_state_ttl_seconds == 600
    assert rbac_policy.http_timeout_seconds == 10.0
    assert rbac_policy.allowed_next_prefixes == ("/incidents", "/notifications")
    assert rbac_policy.default_next_path == "/incidents"


def test_unknown_roles_fail_closed(rbac_policy: RBACPolicy) -> None:
    assert permissions_for_roles(rbac_policy, []) == frozenset()
    assert permissions_for_roles(rbac_policy, ["superuser"]) == frozenset()
    assert permissions_for_roles(rbac_policy, ["admin", "superuser"]) == permissions_for_roles(
        rbac_policy, ["admin"]
    )
    assert permissions_for_roles(rbac_policy, ["viewer", "viewer"]) == VIEWER_PERMISSIONS
    assert permissions_for_roles(rbac_policy, ["viewer", "not-a-role"]) == VIEWER_PERMISSIONS
    # Non-string entries never explode or widen access.
    assert permissions_for_roles(rbac_policy, ["viewer", None, 42]) == VIEWER_PERMISSIONS  # type: ignore[list-item]
    assert rbac_policy.login_roles_allowed(["viewer", "superuser"]) is False
    assert rbac_policy.login_roles_allowed(["viewer"]) is True


def test_oidc_role_mapping_never_trusts_raw_role_names(rbac_policy: RBACPolicy) -> None:
    # Claim values equal to local role names are NOT mapped unless explicitly configured.
    assert resolve_oidc_roles(rbac_policy, ["admin", "responder", "viewer", "automation"]) == ()
    assert resolve_oidc_roles(rbac_policy, ["alert-triage-admins"]) == ("admin",)
    assert resolve_oidc_roles(rbac_policy, ["alert-triage-viewers"]) == ("viewer",)
    assert resolve_oidc_roles(rbac_policy, "alert-triage-viewers") == ("viewer",)
    assert resolve_oidc_roles(rbac_policy, None) == ()
    assert resolve_oidc_roles(rbac_policy, []) == ()
    # Unknown/unrelated groups are ignored, mapped ones still apply.
    assert resolve_oidc_roles(rbac_policy, ["engineering", "alert-triage-responders"]) == ("responder",)
    # Multiple mapped groups union; order follows the policy role order, no duplicates.
    assert rbac_policy.resolve_oidc_roles(
        ["alert-triage-admins", "alert-triage-viewers", "alert-triage-viewers"]
    ) == ("viewer", "admin")
    assert resolve_oidc_roles(rbac_policy, [None, 123, "alert-triage-viewers"]) == ("viewer",)  # type: ignore[list-item]


# -- configurable mapping / defaults ----------------------------------------------------
def test_custom_role_mapping_and_single_value_list(tmp_path: Path, base_settings: Settings) -> None:
    def mutate(raw: dict[str, Any]) -> None:
        raw["oidc"]["role_mapping"] = {
            "eng-oncall": ["responder", "viewer"],
            "auditors": "admin",
        }

    path = _write_policy(tmp_path, base_settings, mutate)
    policy = load_rbac(path=path)
    assert resolve_oidc_roles(policy, ["eng-oncall"]) == ("viewer", "responder")
    assert resolve_oidc_roles(policy, ["auditors"]) == ("admin",)
    # The shipped group names are no longer mapped after replacement.
    assert resolve_oidc_roles(policy, ["alert-triage-admins"]) == ()


def test_load_rbac_reads_settings_role_mapping_file(tmp_path: Path, base_settings: Settings) -> None:
    def mutate(raw: dict[str, Any]) -> None:
        raw["oidc"]["role_mapping"] = {"custom-group": "viewer"}

    path = _write_policy(tmp_path, base_settings, mutate)
    settings = base_settings.model_copy(
        update={
            "auth": base_settings.auth.model_copy(
                update={"oidc": base_settings.auth.oidc.model_copy(update={"role_mapping_file": str(path)})}
            )
        }
    )
    policy = load_rbac(settings=settings)
    assert resolve_oidc_roles(policy, ["custom-group"]) == ("viewer",)
    assert "alert-triage-admins" not in policy.role_mapping


def test_default_roles_can_be_configured_but_never_admin(tmp_path: Path, base_settings: Settings) -> None:
    def default_viewer(raw: dict[str, Any]) -> None:
        raw["oidc"]["default_roles"] = ["viewer"]

    policy = load_rbac(path=_write_policy(tmp_path, base_settings, default_viewer))
    assert policy.default_roles == ("viewer",)
    assert resolve_oidc_roles(policy, ["unmapped-group"]) == ("viewer",)
    # A mapped role still wins over defaults.
    assert resolve_oidc_roles(policy, ["alert-triage-responders"]) == ("responder",)

    def default_admin(raw: dict[str, Any]) -> None:
        raw["oidc"]["default_roles"] = ["admin"]

    with pytest.raises(RBACConfigurationError):
        load_rbac(path=_write_policy(tmp_path, base_settings, default_admin))


def test_unknown_role_mapping_target_rejected(tmp_path: Path, base_settings: Settings) -> None:
    def mutate(raw: dict[str, Any]) -> None:
        raw["oidc"]["role_mapping"]["ops"] = "superuser"

    with pytest.raises(RBACConfigurationError):
        load_rbac(path=_write_policy(tmp_path, base_settings, mutate))


def test_automation_not_mappable_or_default_by_default(tmp_path: Path, base_settings: Settings) -> None:
    def map_to_automation(raw: dict[str, Any]) -> None:
        raw["oidc"]["role_mapping"]["ops"] = "automation"

    with pytest.raises(RBACConfigurationError):
        load_rbac(path=_write_policy(tmp_path, base_settings, map_to_automation))

    def default_automation(raw: dict[str, Any]) -> None:
        raw["oidc"]["default_roles"] = ["automation"]

    with pytest.raises(RBACConfigurationError):
        load_rbac(path=_write_policy(tmp_path, base_settings, default_automation))

    def allow_login_automation(raw: dict[str, Any]) -> None:
        raw["oidc"]["allowed_login_roles"].append("automation")

    with pytest.raises(RBACConfigurationError):
        load_rbac(path=_write_policy(tmp_path, base_settings, allow_login_automation))


def test_automation_requires_explicit_allow_automation_opt_in(
    tmp_path: Path, base_settings: Settings
) -> None:
    def mutate(raw: dict[str, Any]) -> None:
        raw["oidc"]["allow_automation"] = True
        raw["oidc"]["role_mapping"]["ops-automation"] = "automation"
        raw["oidc"]["allowed_login_roles"].append("automation")

    policy = load_rbac(path=_write_policy(tmp_path, base_settings, mutate))
    assert policy.allow_automation is True
    assert resolve_oidc_roles(policy, ["ops-automation"]) == ("automation",)
    assert policy.login_roles_allowed(["automation"]) is True


def test_dev_login_rejects_automation_via_policy_flag(rbac_policy: RBACPolicy) -> None:
    # Default policy: internal-only roles are never interactive-login roles.
    assert rbac_policy.login_roles_allowed(["automation"]) is False
    assert rbac_policy.login_roles_allowed(["viewer", "automation"]) is False
    assert rbac_policy.login_roles_allowed(["viewer"]) is True
    assert rbac_policy.login_roles_allowed(["admin"]) is True


# -- structural validation --------------------------------------------------------------
def test_inheritance_validation_errors(tmp_path: Path, base_settings: Settings) -> None:
    def cycle(raw: dict[str, Any]) -> None:
        raw["roles"]["viewer"]["inherits"] = ["admin"]

    with pytest.raises(RBACConfigurationError):
        load_rbac(path=_write_policy(tmp_path, base_settings, cycle))

    def unknown_parent(raw: dict[str, Any]) -> None:
        raw["roles"]["responder"]["inherits"] = ["viewer", "ghost"]

    with pytest.raises(RBACConfigurationError):
        load_rbac(path=_write_policy(tmp_path, base_settings, unknown_parent))

    def self_inherit(raw: dict[str, Any]) -> None:
        raw["roles"]["viewer"]["inherits"] = ["viewer"]

    with pytest.raises(RBACConfigurationError):
        load_rbac(path=_write_policy(tmp_path, base_settings, self_inherit))


def test_automation_role_must_be_internal(tmp_path: Path, base_settings: Settings) -> None:
    def mutate(raw: dict[str, Any]) -> None:
        raw["roles"]["automation"]["internal_only"] = False

    with pytest.raises(RBACConfigurationError):
        load_rbac(path=_write_policy(tmp_path, base_settings, mutate))


def test_role_permission_shape_validation(tmp_path: Path, base_settings: Settings) -> None:
    def permissions_not_list(raw: dict[str, Any]) -> None:
        raw["roles"]["viewer"]["permissions"] = "incidents:read"

    with pytest.raises(RBACConfigurationError):
        load_rbac(path=_write_policy(tmp_path, base_settings, permissions_not_list))

    def missing_description(raw: dict[str, Any]) -> None:
        raw["roles"]["viewer"].pop("description")

    with pytest.raises(RBACConfigurationError):
        load_rbac(path=_write_policy(tmp_path, base_settings, missing_description))

    def unknown_top_level(raw: dict[str, Any]) -> None:
        raw["typo_section"] = {}

    with pytest.raises(RBACConfigurationError):
        load_rbac(path=_write_policy(tmp_path, base_settings, unknown_top_level))

    def unknown_role_key(raw: dict[str, Any]) -> None:
        raw["roles"]["viewer"]["permission"] = []

    with pytest.raises(RBACConfigurationError):
        load_rbac(path=_write_policy(tmp_path, base_settings, unknown_role_key))


def test_oidc_redirect_and_ttl_settings_validation(tmp_path: Path, base_settings: Settings) -> None:
    def bad_ttl(raw: dict[str, Any]) -> None:
        raw["oidc"]["login_state_ttl_seconds"] = 0

    with pytest.raises(RBACConfigurationError):
        load_rbac(path=_write_policy(tmp_path, base_settings, bad_ttl))

    def bad_prefix(raw: dict[str, Any]) -> None:
        raw["oidc"]["allowed_next_prefixes"] = ["incidents"]

    with pytest.raises(RBACConfigurationError):
        load_rbac(path=_write_policy(tmp_path, base_settings, bad_prefix))

    def default_outside_prefixes(raw: dict[str, Any]) -> None:
        raw["oidc"]["default_next_path"] = "/admin"

    with pytest.raises(RBACConfigurationError):
        load_rbac(path=_write_policy(tmp_path, base_settings, default_outside_prefixes))

    def absolute_default(raw: dict[str, Any]) -> None:
        raw["oidc"]["default_next_path"] = "https://evil.example/incidents"

    with pytest.raises(RBACConfigurationError):
        load_rbac(path=_write_policy(tmp_path, base_settings, absolute_default))


def test_load_rbac_missing_or_malformed_file(tmp_path: Path) -> None:
    with pytest.raises(RBACConfigurationError):
        load_rbac(path=tmp_path / "missing.yaml")
    with pytest.raises(RBACConfigurationError):
        load_rbac()
    malformed = tmp_path / "bad.yaml"
    malformed.write_text("- just\n- a\n- list\n", encoding="utf-8")
    with pytest.raises(RBACConfigurationError):
        load_rbac(path=malformed)


# -- internal automation principal factory ----------------------------------------------
def test_build_automation_principal(rbac_policy: RBACPolicy) -> None:
    principal = build_automation_principal(rbac_policy, "tenant-a")
    assert principal.actor_type == ActorType.SERVICE
    assert principal.actor_id == "alert-intake"
    assert principal.tenant_id == "tenant-a"
    assert principal.roles == ["automation"]
    assert principal.permissions == sorted(AUTOMATION_PERMISSIONS)
    assert principal.allowed_services is None  # system/internal identity may span services
    assert principal.auth_method == "internal_service"
    assert principal.display_name

    custom = build_automation_principal(
        rbac_policy,
        " tenant-b ",
        actor_id="webhook-intake",
        allowed_services=["checkout", "checkout", "payments"],
        display_name="Webhook intake",
    )
    assert custom.actor_id == "webhook-intake"
    assert custom.tenant_id == "tenant-b"
    assert custom.allowed_services == ["checkout", "payments"]
    assert custom.display_name == "Webhook intake"


def test_build_automation_principal_rejects_bad_inputs(rbac_policy: RBACPolicy) -> None:
    with pytest.raises(RBACConfigurationError):
        build_automation_principal(rbac_policy, "  ")
    with pytest.raises(RBACConfigurationError):
        build_automation_principal(rbac_policy, "tenant-a", allowed_services=[""])
    # A role that is not internal-only cannot be used as the automation identity.
    tampered = RBACPolicy(
        roles=_replace_automation(rbac_policy),
        role_permissions=rbac_policy.role_permissions,
        role_mapping=rbac_policy.role_mapping,
        default_roles=rbac_policy.default_roles,
        allowed_login_roles=rbac_policy.allowed_login_roles,
        automation_role="automation",
        allow_automation=rbac_policy.allow_automation,
        login_state_ttl_seconds=rbac_policy.login_state_ttl_seconds,
        http_timeout_seconds=rbac_policy.http_timeout_seconds,
        allowed_next_prefixes=rbac_policy.allowed_next_prefixes,
        default_next_path=rbac_policy.default_next_path,
    )
    with pytest.raises(RBACConfigurationError):
        build_automation_principal(tampered, "tenant-a")


def _replace_automation(policy: RBACPolicy) -> dict[str, RoleDefinition]:
    roles = dict(policy.roles)
    roles["automation"] = (
        roles["automation"].model_copy(update={"internal_only": False})
        if hasattr(roles["automation"], "model_copy")
        else RoleDefinition(
            name="automation",
            description="not internal",
            inherits=(),
            permissions=roles["automation"].permissions,
            internal_only=False,
        )
    )
    return roles
