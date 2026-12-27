"""Per-tool/tenant/permission-scope fixed-window rate limiting."""

from __future__ import annotations

from app.core.hashing import sha256_text
from app.domain.ports import CachePort
from app.domain.tooling import ToolCallContext


class ToolRateLimiter:
    def __init__(self, store: CachePort, *, fail_open: bool) -> None:
        self._store = store
        self._fail_open = fail_open

    async def allow(self, context: ToolCallContext, *, requests: int, window_seconds: int) -> bool:
        scope = "|".join(
            (
                context.tenant_id,
                context.tool_name,
                context.actor.actor_id,
                ",".join(sorted(context.actor.allowed_services or ["*"])),
            )
        )
        key = f"rate:{sha256_text(scope)}"
        try:
            value = await self._store.increment_window(key, window_seconds=window_seconds)
        except Exception:
            return self._fail_open
        if value is None:
            return self._fail_open
        return value <= requests


__all__ = ["ToolRateLimiter"]
