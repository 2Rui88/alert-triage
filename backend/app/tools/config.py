"""Configuration loaders owned by the read-only tool layer.

All paths, thresholds, whitelists and policy switches live in YAML; this module is the
only place where the tool layer expands ``${ENV}`` placeholders. Secrets are referenced by
name only and never logged.
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.settings import (
    ConfigurationError,
    Settings,
    load_yaml_mapping,
    resolve_env_placeholders,
)

SEMVER_PATTERN = re.compile(r"^\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.-]+)?$")
REMOTE_TOOL_PATTERN = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
ENV_NAME_PATTERN = re.compile(r"^[A-Z_][A-Z0-9_]*$")
SOURCE_NAMES = ("git", "logs", "mongo", "feishu", "fixture")


class McpServerConfig(BaseModel):
    """One approved stdio MCP server from ``config/mcp_servers.yaml``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    version: str
    description: str = ""
    transport: Literal["stdio"] = "stdio"
    command: str
    args: list[str] = Field(default_factory=list)
    cwd: str | None = None
    env: dict[str, str] = Field(default_factory=dict)
    session_mode: Literal["per_call", "persistent"] = "per_call"
    startup_timeout_seconds: float = Field(gt=0, le=120)
    call_timeout_seconds: float = Field(gt=0, le=300)
    approved_tools: dict[str, str]
    enabled: bool = True

    @field_validator("version")
    @classmethod
    def _validate_version(cls, value: str) -> str:
        if not SEMVER_PATTERN.match(value):
            raise ValueError("MCP server version must be a semantic version")
        return value

    @field_validator("command")
    @classmethod
    def _validate_command(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("MCP server command must not be empty")
        if any(char in value for char in ("\x00", "\n", "\r")):
            raise ValueError("MCP server command contains control characters")
        return value

    @field_validator("approved_tools")
    @classmethod
    def _validate_approved_tools(cls, value: dict[str, str]) -> dict[str, str]:
        if not value:
            raise ValueError("approved_tools must not be empty")
        for remote_tool, tool_version in value.items():
            if not REMOTE_TOOL_PATTERN.match(remote_tool):
                raise ValueError(f"invalid approved remote tool name: {remote_tool!r}")
            if not isinstance(tool_version, str) or not SEMVER_PATTERN.match(tool_version):
                raise ValueError(f"approved tool {remote_tool!r} needs a semantic version")
        return value

    @field_validator("env")
    @classmethod
    def _validate_env(cls, value: dict[str, str]) -> dict[str, str]:
        for key in value:
            if not ENV_NAME_PATTERN.match(key):
                raise ValueError(f"invalid environment variable name: {key!r}")
        return value


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise ConfigurationError(f"Tool configuration file does not exist: {path}")
    return load_yaml_mapping(path)


def load_tool_catalog(settings: Settings) -> dict[str, Any]:
    path = (settings.config_dir / settings.tools.catalog_path).resolve()
    return resolve_env_placeholders(_read_yaml(path), dict(os.environ))


def load_redaction_config(settings: Settings) -> dict[str, Any]:
    path = (settings.config_dir / settings.tools.redaction_path).resolve()
    return resolve_env_placeholders(_read_yaml(path), dict(os.environ))


def load_source_configs(
    settings: Settings, environ: Mapping[str, str] | None = None
) -> dict[str, dict[str, Any]]:
    """Load ``config/sources/*.yaml`` keyed by file stem (git, logs, mongo, feishu, fixture)."""

    sources_dir = (settings.config_dir / "sources").resolve()
    if not sources_dir.is_dir():
        raise ConfigurationError(f"Source configuration directory does not exist: {sources_dir}")
    env_values = dict(os.environ if environ is None else environ)
    loaded: dict[str, dict[str, Any]] = {}
    for path in sorted(sources_dir.glob("*.yaml")):
        raw = resolve_env_placeholders(_read_yaml(path), env_values)
        loaded[path.stem] = raw
    missing = [name for name in ("git", "logs", "mongo", "feishu", "fixture") if name not in loaded]
    if missing:
        raise ConfigurationError(f"Missing source configuration file(s): {', '.join(missing)}")
    return loaded


def load_mcp_servers(
    settings: Settings, environ: Mapping[str, str] | None = None
) -> dict[str, McpServerConfig]:
    """Load and validate ``config/mcp_servers.yaml``.

    Placeholders are expanded against the process environment plus the settings-derived
    ``APP_CONFIG_DIR`` / ``PROJECT_ROOT`` / ``PYTHON_EXECUTABLE`` values. Empty environment
    values are dropped from child environments so the server-side YAML fallbacks apply.
    """

    path = (settings.config_dir / settings.tools.mcp_servers_path).resolve()
    env_values = dict(os.environ if environ is None else environ)
    env_values.setdefault("APP_CONFIG_DIR", str(settings.config_dir))
    env_values.setdefault("PROJECT_ROOT", str(settings.project_root))
    env_values.setdefault("PYTHON_EXECUTABLE", sys.executable)
    raw = resolve_env_placeholders(_read_yaml(path), env_values)
    if not isinstance(raw, dict):
        raise ConfigurationError("mcp_servers.yaml must be a mapping")
    version = raw.get("version")
    if not isinstance(version, str) or not SEMVER_PATTERN.match(version):
        raise ConfigurationError("mcp_servers.yaml: version must be a semantic version")
    raw_servers = raw.get("servers")
    if not isinstance(raw_servers, dict) or not raw_servers:
        raise ConfigurationError("mcp_servers.yaml: servers must be a non-empty mapping")
    servers: dict[str, McpServerConfig] = {}
    for raw_name, entry in raw_servers.items():
        if not isinstance(raw_name, str) or not re.match(r"^[a-z][a-z0-9_]{1,31}$", raw_name):
            raise ConfigurationError(f"mcp_servers.yaml: invalid server name {raw_name!r}")
        if not isinstance(entry, dict):
            raise ConfigurationError(f"mcp_servers.yaml: server {raw_name!r} must be a mapping")
        payload = dict(entry)
        payload["name"] = raw_name
        env = payload.get("env")
        if env is not None:
            if not isinstance(env, dict):
                raise ConfigurationError(f"mcp_servers.yaml: server {raw_name!r} env must be a mapping")
            cleaned_env: dict[str, str] = {}
            for key, value in env.items():
                if value is None:
                    continue
                text = str(value)
                if text == "":
                    # Treat empty placeholders as "unset" so source YAML fallbacks apply.
                    continue
                cleaned_env[str(key)] = text
            payload["env"] = cleaned_env
        try:
            servers[raw_name] = McpServerConfig.model_validate(payload)
        except Exception as exc:
            raise ConfigurationError(f"mcp_servers.yaml: invalid server {raw_name!r}: {exc}") from exc
    return servers


__all__ = [
    "McpServerConfig",
    "SEMVER_PATTERN",
    "SOURCE_NAMES",
    "load_mcp_servers",
    "load_redaction_config",
    "load_source_configs",
    "load_tool_catalog",
]
