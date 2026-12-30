"""Tracing boundary. Langfuse ingestion failures are isolated from business outcomes."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx
import structlog

from app.core.redaction_hooks import RedactionBoundary, RedactionContext, RedactionHookPipeline
from app.settings import Settings

logger = structlog.get_logger(__name__)


class NoopTracer:
    enabled = False

    async def trace_model_call(
        self, *, run_id: str, name: str, model: str, metadata: dict[str, Any], ok: bool = True
    ) -> None:
        return None

    async def aclose(self) -> None:
        return None


class LangfuseTracer:
    """Minimal ingestion-only Langfuse client. No prompt or completion bodies are sent."""

    enabled = True

    def __init__(
        self,
        settings: Settings,
        *,
        client: httpx.AsyncClient | None = None,
        redaction_hooks: RedactionHookPipeline | None = None,
    ) -> None:
        self._config = settings.tracing.langfuse
        self._client = client
        self._owns = client is None
        self._events: list[dict[str, Any]] = []
        self._redaction_hooks = redaction_hooks

    async def trace_model_call(
        self, *, run_id: str, name: str, model: str, metadata: dict[str, Any], ok: bool = True
    ) -> None:
        try:
            now = datetime.now(UTC).isoformat()
            safe_metadata = {
                key: value for key, value in metadata.items() if key in {"task", "run_id"}
            }
            if self._redaction_hooks is not None:
                safe_metadata = self._redaction_hooks.apply(
                    RedactionBoundary.BEFORE_TRACE_EXPORT,
                    safe_metadata,
                    context=RedactionContext(boundary=RedactionBoundary.BEFORE_TRACE_EXPORT),
                )
            self._events.append(
                {
                    "id": f"{run_id}-{name}-{len(self._events)}",
                    "type": "generation-create",
                    "timestamp": now,
                    "body": {
                        "traceId": run_id,
                        "name": name,
                        "model": model,
                        "startTime": now,
                        "endTime": now,
                        "level": "DEFAULT" if ok else "ERROR",
                        # Deliberately exclude prompts, tool content, evidence and outputs.
                        "metadata": safe_metadata,
                    },
                }
            )
            if len(self._events) >= 20:
                await self.flush()
        except Exception as exc:  # noqa: BLE001 - tracing never affects diagnosis/approval
            await logger.awarning("tracing.record_failed", error_type=type(exc).__name__)

    async def flush(self) -> None:
        if not self._events:
            return
        events = self._events
        self._events = []
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self._config.timeout_seconds)
        try:
            response = await self._client.post(
                self._config.host.rstrip("/") + "/api/public/ingestion",
                auth=(self._config.public_key, self._config.secret_key),
                json={"batch": events},
            )
            if response.status_code >= 400:
                await logger.awarning("tracing.flush_failed", status_code=response.status_code)
        except Exception as exc:  # noqa: BLE001
            await logger.awarning("tracing.flush_failed", error_type=type(exc).__name__)

    async def aclose(self) -> None:
        try:
            await self.flush()
        finally:
            if self._owns and self._client is not None:
                await self._client.aclose()
                self._client = None


class TracedModelProvider:
    def __init__(self, inner: Any, tracer: Any) -> None:
        self._inner = inner
        self._tracer = tracer
        self.name = inner.name

    async def complete(self, request: Any) -> Any:
        ok = False
        try:
            response = await self._inner.complete(request)
            ok = True
            return response
        finally:
            await self._tracer.trace_model_call(
                run_id=str(request.metadata.get("run_id", "unknown")),
                name=request.task,
                model=self.name,
                metadata={"task": request.task, "run_id": request.metadata.get("run_id")},
                ok=ok,
            )

    async def aclose(self) -> None:
        close = getattr(self._inner, "aclose", None)
        if close is not None:
            await close()
        await self._tracer.aclose()


def build_tracer(settings: Settings) -> Any:
    if settings.tracing.provider == "noop":
        return NoopTracer()
    return LangfuseTracer(settings)


__all__ = ["LangfuseTracer", "NoopTracer", "TracedModelProvider", "build_tracer"]
