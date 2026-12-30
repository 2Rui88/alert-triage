"""Typed application settings loaded from layered YAML and environment variables.

Configuration ownership:
- operational settings live in ``config/base.yaml`` and profile overlays;
- policy/catalog files are referenced by path and loaded by their owning module;
- secrets are only referenced through ``${ENV_NAME}`` placeholders.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Any, Literal

import yaml
from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, model_validator

EnvironmentName = Literal["development", "test", "production"]

_ENV_PLACEHOLDER = re.compile(r"\$\{([A-Z][A-Z0-9_]*)(?::-([^}]*))?\}")
_CONFIG_ROOT = Path(__file__).resolve().parents[2]


class ConfigurationError(ValueError):
    """Raised when configuration is missing, malformed or unsafe for the environment."""


def deep_merge(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge mappings; lists and scalars in the overlay replace the base."""

    merged = dict(base)
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def resolve_env_placeholders(value: Any, environ: dict[str, str] | None = None) -> Any:
    """Expand ``${NAME}`` and ``${NAME:-fallback}`` in YAML-derived strings."""

    if isinstance(value, str):

        def _replace(match: re.Match[str]) -> str:
            name, fallback = match.group(1), match.group(2)
            env_value = (environ if environ is not None else os.environ).get(name)
            if env_value is not None:
                return env_value
            if fallback is not None:
                return fallback
            raise ConfigurationError(f"Required environment variable {name} is not set")

        return _ENV_PLACEHOLDER.sub(_replace, value)
    if isinstance(value, list):
        return [resolve_env_placeholders(item, environ) for item in value]
    if isinstance(value, dict):
        return {key: resolve_env_placeholders(item, environ) for key, item in value.items()}
    return value


def load_yaml_mapping(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise ConfigurationError(f"Configuration file does not exist: {path}")
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:  # pragma: no cover - defensive branch
        raise ConfigurationError(f"Invalid YAML in {path}: {exc}") from exc
    if loaded is None:
        return {}
    if not isinstance(loaded, dict):
        raise ConfigurationError(f"Top-level YAML in {path} must be a mapping")
    return loaded


def load_policy_config(settings: Settings, relative_path: str) -> dict[str, Any]:
    """Load a policy/catalog YAML file and expand environment placeholders."""

    path = (settings.config_dir / relative_path).resolve()
    return resolve_env_placeholders(load_yaml_mapping(path))


def resolve_config_path(settings: Settings, relative_path: str) -> Path:
    return (settings.config_dir / relative_path).resolve()


class AppConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    version: str
    environment: EnvironmentName
    api_prefix: str
    frontend_base_url: str
    docs_enabled: bool
    log_level: str
    log_json: bool


class ServerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    host: str
    port: int = Field(ge=1, le=65535)
    cors_origins: list[str]
    request_id_header: str
    max_request_body_bytes: int = Field(gt=0)


class SecurityConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_cookie_name: str
    session_ttl_seconds: int = Field(gt=0)
    session_cookie_secure: bool
    session_cookie_samesite: Literal["lax", "strict", "none"]
    csrf_header_name: str
    security_headers_enabled: bool


class OidcConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    issuer: str = ""
    client_id: str = ""
    client_secret: str = ""
    redirect_uri: str = ""
    scopes: list[str] = Field(default_factory=list)
    subject_claim: str = "sub"
    display_name_claim: str = "name"
    email_claim: str = "email"
    roles_claim: str = "groups"
    tenant_claim: str = "tenant_id"
    allowed_services_claim: str = "allowed_services"
    default_tenant_id: str = "default"
    jwks_cache_seconds: int = 300
    clock_skew_seconds: int = 60
    role_mapping_file: str = "policies/rbac.yaml"


class DevUserConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    display_name: str
    email: str | None = None
    tenant_id: str
    roles: list[str]
    allowed_services: list[str] | None = None


class AuthConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["dev", "oidc"]
    oidc: OidcConfig
    dev_users: list[DevUserConfig] = Field(default_factory=list)


class MongoConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    uri: str
    database: str
    server_selection_timeout_ms: int = Field(gt=0)
    connect_timeout_ms: int = Field(gt=0)


class RedisConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str
    key_prefix: str
    socket_timeout_seconds: float = Field(gt=0)
    enabled: bool


class ModelConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: Literal["openai_compatible", "scripted"]
    model_name: str
    base_url: str
    api_key: str = ""
    timeout_seconds: float = Field(gt=0)
    max_retries: int = Field(ge=0, le=10)
    retry_backoff_seconds: float = Field(ge=0)
    temperature: float = Field(ge=0, le=2)
    max_tokens: int = Field(gt=0)
    json_response_format: bool
    prompt_version: str
    scripted_script_path: str | None = None


class LangfuseConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    host: str = ""
    public_key: str = ""
    secret_key: str = ""
    timeout_seconds: float = Field(gt=0)
    release: str = ""


class TracingConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: Literal["noop", "langfuse"]
    service_name: str
    langfuse: LangfuseConfig


class ToolCacheSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key_prefix: str
    stale_grace_seconds: int = Field(ge=0)


class ToolRateLimitSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fail_open_on_store_error: bool


class ToolCircuitSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool


class ToolsSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fixture_tools_enabled: bool
    catalog_path: str
    redaction_path: str
    mcp_servers_path: str
    cache: ToolCacheSettings
    rate_limit: ToolRateLimitSettings
    circuit_breaker: ToolCircuitSettings


class AlertSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sources_path: str
    manual_source: str
    manual_alert_name: str
    manual_allowed_environments: list[str]
    manual_allowed_severities: list[str]
    incident_number_prefix: str
    initial_request_template: str
    manual_request_template: str


class ClassifierSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool
    prompt_file: str
    max_parse_retries: int = Field(ge=0, le=5)
    clarify_below_confidence: float = Field(ge=0, le=1)
    conservative_complexity: Literal["c1", "c2", "c3"]
    invalid_output_complexity: Literal["c1", "c2", "c3"]


class TriageSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rules_path: str
    prompts_dir: str
    classifier: ClassifierSettings


class BudgetsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    c2_max_tool_calls: int = Field(gt=0, le=30)
    c2_max_model_calls: int = Field(gt=0, le=40)
    c2_max_format_retries: int = Field(ge=0, le=10)
    c2_max_repair_attempts: int = Field(ge=0, le=10)
    c2_max_wall_seconds: int = Field(gt=0)
    max_tool_result_chars_in_context: int = Field(gt=0)
    max_observations_in_context: int = Field(gt=0)
    c1_max_tool_calls: int = Field(gt=0, le=30)
    c3_max_parallel_branches: int = Field(default=3, gt=0, le=8)
    c3_max_follow_up_rounds: int = Field(default=2, ge=0, le=6)
    c3_expert_max_tool_calls: int = Field(default=4, gt=0, le=15)
    c3_max_tool_calls: int = Field(default=15, gt=0, le=60)
    c3_max_model_calls: int = Field(default=20, gt=0, le=80)
    c3_max_repair_attempts: int = Field(default=2, ge=0, le=10)
    c3_max_wall_seconds: int = Field(default=120, gt=0)


class OrchestrationMessages(BaseModel):
    model_config = ConfigDict(extra="forbid")

    clarification: str
    out_of_scope_c3: str
    failed_run: str


class OrchestrationSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prompts_dir: str
    c1_scenarios_path: str
    c2_system_prompt: str
    c3_supervisor_system_prompt: str = "c3_supervisor_system.md"
    c3_expert_system_prompt: str = "c3_expert_system.md"
    c3_semantic_review_prompt: str = "c3_semantic_review_system.md"
    c3_semantic_review_enabled: bool = True
    report_policy_path: str
    budgets: BudgetsConfig
    messages: OrchestrationMessages


class WorkerSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    poll_interval_seconds: float = Field(gt=0)
    lease_seconds: int = Field(gt=0)
    heartbeat_interval_seconds: float = Field(gt=0)
    notification_lease_seconds: int = Field(gt=0)
    max_attempts: int = Field(ge=1, le=20)
    retry_backoff_seconds: float = Field(ge=0)
    notifications_batch_size: int = Field(gt=0, le=500)


class FeishuNotificationSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool
    webhook_url: str = ""
    secret: str = ""
    timeout_seconds: float = Field(gt=0)
    max_attempts: int = Field(ge=1, le=20)
    base_backoff_seconds: float = Field(ge=0)


class NotificationLinkSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    incident_path_template: str
    summary_max_chars: int = Field(gt=0, le=2000)


class NotificationSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    in_app_enabled: bool
    title_template: str
    status_labels: dict[str, str]
    status_colors: dict[str, str]
    feishu: FeishuNotificationSettings
    link: NotificationLinkSettings


class Settings(BaseModel):
    """Validated, immutable-by-convention application settings."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    app: AppConfig
    server: ServerConfig
    security: SecurityConfig
    auth: AuthConfig
    mongo: MongoConfig
    redis: RedisConfig
    model: ModelConfig
    tracing: TracingConfig
    tools: ToolsSettings
    alerts: AlertSettings
    triage: TriageSettings
    orchestration: OrchestrationSettings
    worker: WorkerSettings
    notifications: NotificationSettings
    config_dir: Path
    project_root: Path

    @model_validator(mode="after")
    def _validate_runtime_safety(self) -> Settings:
        if self.app.environment == "production":
            self._validate_production()
        elif self.auth.mode == "oidc":
            self._require_oidc()
        if self.auth.mode == "dev" and not self.auth.dev_users:
            raise ConfigurationError("dev auth mode requires at least one dev_users entry")
        if self.model.provider == "scripted" and self.app.environment == "production":
            raise ConfigurationError("scripted model provider is forbidden in production")
        return self

    def _require_oidc(self) -> None:
        missing = [
            field
            for field in ("issuer", "client_id", "client_secret", "redirect_uri")
            if not getattr(self.auth.oidc, field)
        ]
        if missing:
            raise ConfigurationError(f"OIDC configuration missing fields: {', '.join(missing)}")
        if not self.auth.oidc.issuer.startswith("https://"):
            raise ConfigurationError("OIDC issuer must use https")

    def _validate_production(self) -> None:
        problems: list[str] = []
        if self.auth.mode != "oidc":
            problems.append("auth.mode must be oidc in production")
        if self.auth.dev_users:
            problems.append("auth.dev_users must be empty in production")
        if not self.security.session_cookie_secure:
            problems.append("security.session_cookie_secure must be true in production")
        if self.app.docs_enabled:
            problems.append("app.docs_enabled must be false in production")
        if any(origin.strip() == "*" for origin in self.server.cors_origins):
            problems.append("server.cors_origins must not contain '*' in production")
        if any(not origin.startswith("https://") for origin in self.server.cors_origins):
            problems.append("server.cors_origins must use https in production")
        if not self.app.frontend_base_url.startswith("https://"):
            problems.append("app.frontend_base_url must use https in production")
        if self.model.provider != "openai_compatible":
            problems.append("model.provider must be openai_compatible in production")
        if not self.model.api_key:
            problems.append("model.api_key is required in production")
        if not self.model.base_url:
            problems.append("model.base_url is required in production")
        if self.tracing.provider != "langfuse":
            problems.append("tracing.provider must be langfuse in production")
        elif not all(
            (
                self.tracing.langfuse.host,
                self.tracing.langfuse.public_key,
                self.tracing.langfuse.secret_key,
            )
        ):
            problems.append("Langfuse host/public_key/secret_key are required in production")
        if self.tools.fixture_tools_enabled:
            problems.append("tools.fixture_tools_enabled must be false in production")
        if not self.redis.enabled:
            problems.append("redis.enabled must be true in production")
        if self.notifications.feishu.enabled and not (
            self.notifications.feishu.webhook_url and self.notifications.feishu.secret
        ):
            problems.append("Feishu notifications require webhook_url and secret in production")
        if problems:
            raise ConfigurationError("Unsafe production configuration: " + "; ".join(problems))
        self._require_oidc()
        if not self.auth.oidc.redirect_uri.startswith("https://"):
            raise ConfigurationError("OIDC redirect_uri must use https in production")


def _load_dotenv_for_non_production(environment: str, dotenv_path: Path) -> None:
    if environment == "production" or not dotenv_path.exists():
        return
    for key, value in dotenv_values(dotenv_path).items():
        if value is not None and key not in os.environ:
            os.environ[key] = value


def load_settings(
    environment: str | None = None,
    config_dir: str | Path | None = None,
    *,
    dotenv_path: str | Path | None = None,
    environ: dict[str, str] | None = None,
) -> Settings:
    """Load layered YAML configuration.

    ``environ`` is intended for isolated unit tests; when supplied, ``.env`` is not read.
    """

    selected_env = environment or (environ or os.environ).get("APP_ENV", "development")
    if selected_env not in {"development", "test", "production"}:
        raise ConfigurationError(
            f"Unsupported APP_ENV {selected_env!r}; expected development, test or production"
        )
    resolved_config_dir = Path(
        config_dir or (environ or os.environ).get("APP_CONFIG_DIR") or (_CONFIG_ROOT / "config")
    ).resolve()
    project_root = resolved_config_dir.parent

    if environ is None:
        _load_dotenv_for_non_production(
            selected_env, Path(dotenv_path) if dotenv_path else project_root / ".env"
        )
        env_values = dict(os.environ)
    else:
        env_values = dict(environ)

    base = load_yaml_mapping(resolved_config_dir / "base.yaml")
    overlay = load_yaml_mapping(resolved_config_dir / "environments" / f"{selected_env}.yaml")
    merged = deep_merge(base, overlay)
    merged.setdefault("app", {})["environment"] = selected_env

    env_values.setdefault("APP_ENV", selected_env)
    env_values.setdefault("APP_CONFIG_DIR", str(resolved_config_dir))
    env_values.setdefault("PROJECT_ROOT", str(project_root))
    env_values.setdefault("PYTHON_EXECUTABLE", sys.executable)

    resolved = resolve_env_placeholders(merged, env_values)
    try:
        return Settings.model_validate(
            {**resolved, "config_dir": resolved_config_dir, "project_root": project_root}
        )
    except ConfigurationError:
        raise
    except Exception as exc:
        raise ConfigurationError(f"Invalid configuration: {exc}") from exc
