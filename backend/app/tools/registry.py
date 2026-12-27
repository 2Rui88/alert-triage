"""Administrator-approved registry containing read-only tools only."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.domain.enums import Complexity
from app.settings import ConfigurationError, Settings
from app.tools.config import load_mcp_servers, load_tool_catalog


class ToolExecutor(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    type: Literal["mcp", "fixture"]
    server: str | None = None
    remote_tool: str | None = None


class ToolSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    name: str
    version: str
    description: str
    mode: Literal["read_only"]
    executor: ToolExecutor
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]
    required_permissions: list[str]
    timeout_seconds: float = Field(gt=0)
    rate_limit: dict[str, int]
    cache: dict[str, Any]
    circuit_breaker: dict[str, int]
    redaction: str = "default"
    resource_binding: dict[str, str] = Field(default_factory=dict)
    allowed_complexities: list[Complexity]
    max_output_bytes: int = Field(gt=0)
    enabled: bool = True


class ToolRegistry:
    def __init__(self, tools: Sequence[ToolSpec]) -> None:
        self._tools = {tool.name: tool for tool in tools if tool.enabled}
        if len(self._tools) != len([tool for tool in tools if tool.enabled]):
            raise ConfigurationError("Duplicate enabled tool names in catalog")

    @classmethod
    def from_settings(cls, settings: Settings) -> ToolRegistry:
        raw = load_tool_catalog(settings)
        servers = load_mcp_servers(settings)
        definitions = {"definitions": raw.get("definitions", {})}
        tools: list[ToolSpec] = []
        for entry in raw.get("tools", []):
            item = dict(entry)
            output_schema = item.get("output_schema", {})
            if isinstance(output_schema, dict) and "$ref" in output_schema:
                ref = output_schema["$ref"]
                if ref == "#/definitions/read_result":
                    item["output_schema"] = definitions["definitions"]["read_result"]
            try:
                spec = ToolSpec.model_validate(item)
            except Exception as exc:
                raise ConfigurationError(f"Invalid tool catalog entry {entry.get('name')!r}: {exc}") from exc
            if spec.executor.type == "fixture":
                if not settings.tools.fixture_tools_enabled or settings.app.environment == "production":
                    continue
            else:
                if not spec.executor.server or not spec.executor.remote_tool:
                    raise ConfigurationError(f"MCP tool {spec.name} lacks server/remote_tool")
                server = servers.get(spec.executor.server)
                if server is None or not server.enabled:
                    raise ConfigurationError(f"Tool {spec.name} references unavailable MCP server")
                if server.approved_tools.get(spec.executor.remote_tool) != spec.version:
                    raise ConfigurationError(f"Tool {spec.name} is not approved at this version")
            tools.append(spec)
        return cls(tools)

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def allowed_tool_names(self, complexity: Complexity) -> list[str]:
        return sorted(tool.name for tool in self._tools.values() if complexity in tool.allowed_complexities)

    def describe_tools(self, allowed_tools: Sequence[str]) -> list[dict[str, Any]]:
        return [
            {
                "name": spec.name,
                "version": spec.version,
                "description": spec.description,
                "input_schema": spec.input_schema,
            }
            for name in allowed_tools
            if (spec := self.get(name)) is not None
        ]

    def all(self) -> list[ToolSpec]:
        return list(self._tools.values())


__all__ = ["ToolExecutor", "ToolRegistry", "ToolSpec"]
