"""Decoupled redaction hook pipeline applied at system boundaries.

Business modules (orchestration, gateway, tracing, blackboard) invoke boundary hooks
without embedding redaction rules or instantiating rule engines directly.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol


class RedactionBoundary(StrEnum):
    AFTER_TOOL_CALL = "after_tool_call"
    BEFORE_MODEL_REQUEST = "before_model_request"
    BEFORE_BLACKBOARD_APPEND = "before_blackboard_append"
    BEFORE_TRACE_EXPORT = "before_trace_export"
    BEFORE_API_RESPONSE = "before_api_response"


@dataclass(frozen=True, slots=True)
class RedactionContext:
    boundary: RedactionBoundary
    policy_name: str = "default"
    tenant_id: str | None = None
    role: str | None = None
    source: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


class RedactionHook(Protocol):
    def apply(self, value: Any, *, context: RedactionContext, key: str = "") -> Any: ...


class RedactionHookPipeline:
    """Ordered hook registry that executes deterministic boundary redaction."""

    def __init__(self) -> None:
        self._global_hooks: list[RedactionHook] = []
        self._boundary_hooks: dict[RedactionBoundary, list[RedactionHook]] = defaultdict(list)

    def register(self, hook: RedactionHook, *, boundary: RedactionBoundary | None = None) -> None:
        if boundary is None:
            self._global_hooks.append(hook)
        else:
            self._boundary_hooks[boundary].append(hook)

    def apply(
        self,
        boundary: RedactionBoundary,
        value: Any,
        *,
        context: RedactionContext | None = None,
        key: str = "",
    ) -> Any:
        effective = context or RedactionContext(boundary=boundary)
        result = value
        for hook in (*self._global_hooks, *self._boundary_hooks.get(boundary, ())):
            result = hook.apply(result, context=effective, key=key)
        return result


__all__ = [
    "RedactionBoundary",
    "RedactionContext",
    "RedactionHook",
    "RedactionHookPipeline",
]
