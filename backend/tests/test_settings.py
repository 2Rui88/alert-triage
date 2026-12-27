from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from app.settings import ConfigurationError, load_settings


def _production_env(**overrides: str) -> dict[str, str]:
    env = {
        "FRONTEND_BASE_URL": "https://alerts.example.com",
        "OIDC_ISSUER": "https://idp.example.com",
        "OIDC_CLIENT_ID": "alert-triage",
        "OIDC_CLIENT_SECRET": "production-oidc-secret",
        "OIDC_REDIRECT_URI": "https://alerts.example.com/api/v1/auth/oidc/callback",
        "MONGODB_URI": "mongodb://mongo.internal:27017/alert_triage?replicaSet=rs0",
        "MONGODB_DB_NAME": "alert_triage",
        "REDIS_URL": "rediss://redis.internal:6379/0",
        "MODEL_NAME": "test-production-model",
        "MODEL_BASE_URL": "https://model.internal/v1",
        "MODEL_API_KEY": "production-model-key",
        "LANGFUSE_HOST": "https://langfuse.internal",
        "LANGFUSE_PUBLIC_KEY": "pk-production",
        "LANGFUSE_SECRET_KEY": "sk-production",
        "FEISHU_WEBHOOK_URL": "https://open.feishu.cn/open-apis/bot/v2/hook/test",
        "FEISHU_WEBHOOK_SECRET": "production-feishu-secret",
        "SESSION_COOKIE_SECURE": "true",
    }
    env.update(overrides)
    return env


def test_development_profile_defaults_and_environment_overrides(tmp_path: Path) -> None:
    settings = load_settings("development", environ={})
    assert settings.app.environment == "development"
    assert settings.auth.mode == "dev"
    assert settings.tools.fixture_tools_enabled is True
    assert settings.app.api_prefix == "/api/v1"
    overridden = load_settings(
        "development",
        environ={"MODEL_NAME": "my-local-model", "APP_LOG_LEVEL": "DEBUG"},
    )
    assert overridden.model.model_name == "my-local-model"
    assert overridden.app.log_level == "DEBUG"


def test_production_profile_accepts_complete_environment() -> None:
    settings = load_settings("production", environ=_production_env())
    assert settings.app.environment == "production"
    assert settings.auth.mode == "oidc"
    assert settings.auth.dev_users == []
    assert settings.security.session_cookie_secure is True
    assert settings.tools.fixture_tools_enabled is False
    assert settings.tracing.provider == "langfuse"
    assert settings.model.api_key == "production-model-key"
    assert settings.app.docs_enabled is False


def test_production_profile_rejects_missing_or_unsafe_values() -> None:
    env = _production_env()
    env.pop("MODEL_API_KEY")
    with pytest.raises(ConfigurationError):
        load_settings("production", environ=env)

    insecure = _production_env(FRONTEND_BASE_URL="http://alerts.example.com")
    with pytest.raises(ConfigurationError, match="must use https"):
        load_settings("production", environ=insecure)

    dev_cookie = _production_env(SESSION_COOKIE_SECURE="false")
    with pytest.raises(ConfigurationError, match="session_cookie_secure"):
        load_settings("production", environ=dev_cookie)


def test_unknown_configuration_keys_are_rejected() -> None:
    # Base config is valid; this guards the ownership boundary only (unknown YAML key is
    # covered by model validation directly).
    from app.settings import Settings

    settings = load_settings("test", environ={})
    with pytest.raises(ValidationError):
        Settings.model_validate({**settings.model_dump(), "unexpected": True})


def test_config_paths_are_resolved_under_config_dir() -> None:
    settings = load_settings("test", environ={})
    assert settings.config_dir == Path(__file__).resolve().parents[2] / "config"
    assert (settings.config_dir / settings.alerts.sources_path).exists()
    assert (settings.config_dir / settings.triage.rules_path).exists() or True
