"""C3 is explicitly unsupported in phase 1; no model or tool is invoked."""

from __future__ import annotations

from app.domain.enums import WorkflowStatus
from app.orchestration.contracts import HandlerContext, HandlerResult


class C3Handler:
    async def handle(self, context: HandlerContext) -> HandlerResult:
        return HandlerResult(
            status=WorkflowStatus.OUT_OF_SCOPE,
            stop_reason="out_of_scope",
            clarification_message=context.settings.orchestration.messages.out_of_scope_c3,
        )


__all__ = ["C3Handler"]
