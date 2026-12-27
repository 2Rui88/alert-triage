"""Stable tool-gateway contract shared by orchestration and tool infrastructure."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Protocol

from pydantic import Field

from app.domain.enums import Complexity, ToolInvocationStatus
from app.domain.models import DomainModel, EvidenceReference, PrincipalSnapshot


class ToolCallContext(DomainModel):
    """Trusted, server-constructed context for one tool invocation.

    Handlers and the gateway build this from persisted run/incident state. Values such as
    principal identity, allowed tools and incident service must never be accepted from model
    output or other untrusted request fields.
    """

    tenant_id: str
    incident_id: str
    run_id: str
    incident_service: str
    incident_environment: str
    actor: PrincipalSnapshot
    complexity: Complexity
    allowed_tools: list[str]
    tool_name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    trace_id: str | None = None
    request_id: str | None = None


class ToolCallOutcome(DomainModel):
    """Result returned to the orchestrator; never raises for ordinary tool failures."""

    success: bool
    status: ToolInvocationStatus
    tool_name: str
    tool_version: str = ""
    invocation_id: str | None = None
    evidence_ids: list[str] = Field(default_factory=list)
    evidence_refs: list[EvidenceReference] = Field(default_factory=list)
    content: str = ""
    error_code: str | None = None
    error_message: str | None = None
    cached: bool = False
    stale: bool = False
    degraded: bool = False
    duration_ms: int = 0


class ToolGatewayPort(Protocol):
    async def execute(self, context: ToolCallContext) -> ToolCallOutcome:
        """Authorize, validate, execute and evidence one read-only tool call."""

    def allowed_tool_names(self, complexity: Complexity) -> list[str]:
        """Names enabled for a complexity level, derived from server policy."""

    def describe_tools(self, allowed_tools: Sequence[str]) -> list[dict[str, Any]]:
        """Return prompt-safe tool descriptions (name, version, description, input_schema)."""


__all__ = ["ToolCallContext", "ToolCallOutcome", "ToolGatewayPort"]
