"""Read-only MCP stdio client built on the official ``mcp`` Python SDK.

Design choices:
- each tool invocation starts a fresh short-lived stdio server process and reliably closes
  it (stdin EOF, then SDK process-tree termination); no long-lived sessions are reused,
  which keeps timeouts and process cleanup deterministic;
- an invocation is bounded by ``timeout_seconds``: the call runs in its own task, is
  awaited with a deadline, then cancelled and drained so a hung server cannot block the
  request or leak a child process;
- tool results must be a single JSON object (text JSON or structured content); anything
  else is treated as invalid output, never as an empty success;
- only tools approved in ``mcp_servers.yaml`` can be invoked; MCP ``list_tools`` output is
  never used to register tools.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.shared.exceptions import McpError
from mcp.types import CallToolResult

from app.tools.config import McpServerConfig

logger = logging.getLogger(__name__)

_UPSTREAM_MESSAGE_LIMIT = 500


@dataclass(frozen=True)
class McpCallResult:
    """Structured result of one MCP tool invocation; ordinary failures never raise."""

    ok: bool
    payload: dict[str, Any] | None = None
    error_code: str | None = None
    error_message: str | None = None
    error_category: str | None = None
    duration_ms: int = 0


def _error(
    code: str,
    message: str,
    category: str,
    *,
    started: float | None = None,
) -> McpCallResult:
    duration = int((time.perf_counter() - started) * 1000) if started is not None else 0
    return McpCallResult(
        ok=False,
        error_code=code,
        error_message=message[:_UPSTREAM_MESSAGE_LIMIT],
        error_category=category,
        duration_ms=duration,
    )


def _flatten_exception(exc: BaseException) -> list[BaseException]:
    """Flatten exception groups / causes / contexts into a flat list (cycle safe)."""

    seen: set[int] = set()
    flat: list[BaseException] = []
    stack: list[BaseException] = [exc]
    while stack:
        current = stack.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        flat.append(current)
        if isinstance(current, BaseExceptionGroup):
            stack.extend(reversed(current.exceptions))
        if current.__cause__ is not None:
            stack.append(current.__cause__)
        if current.__context__ is not None:
            stack.append(current.__context__)
    return flat


def _classify_exception(exc: BaseException, *, elapsed: float, timeout: float) -> McpCallResult:
    flat = _flatten_exception(exc)
    for item in flat:
        if isinstance(item, McpError):
            error = item.error
            message = str(getattr(error, "message", "") or "MCP protocol error")
            if getattr(error, "code", None) == 408 or "timed out" in message.lower():
                return _error("TOOL_TIMEOUT", "MCP server timed out", "timeout")
            return _error("TOOL_UPSTREAM_ERROR", message, "upstream_error")
    if any(isinstance(item, TimeoutError) for item in flat):
        return _error("TOOL_TIMEOUT", "MCP server timed out", "timeout")
    if elapsed >= timeout * 0.9:
        # The SDK may mask its own read timeout with a transport teardown error; when the
        # failure arrives at the deadline we conservatively report a timeout.
        return _error("TOOL_TIMEOUT", "MCP server timed out", "timeout")
    names = ", ".join(sorted({type(item).__name__ for item in flat}))[:200]
    return _error(
        "TOOL_MCP_UNAVAILABLE",
        f"MCP server unavailable or protocol failure ({names})",
        "unavailable",
    )


def _parse_structured_text(text: str) -> tuple[dict[str, Any] | None, str | None]:
    try:
        parsed = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return None, "tool output is not valid JSON"
    if not isinstance(parsed, dict):
        return None, "tool output must be a JSON object"
    return parsed, None


def parse_call_tool_result(result: CallToolResult) -> McpCallResult:
    """Convert an MCP ``CallToolResult`` into a structured success or a typed failure."""

    content = list(result.content or [])
    text_blocks = [block for block in content if getattr(block, "type", None) == "text"]
    if result.isError:
        text = "\n".join(str(getattr(block, "text", "")) for block in text_blocks).strip()
        if text:
            parsed, _error_msg = _parse_structured_text(text)
            if parsed is not None and isinstance(parsed.get("error"), dict):
                envelope = parsed["error"]
                code = envelope.get("code")
                message = envelope.get("message")
                category = envelope.get("category")
                if isinstance(code, str) and code and isinstance(message, str) and isinstance(category, str):
                    return McpCallResult(
                        ok=False,
                        error_code=code[:80],
                        error_message=message[:_UPSTREAM_MESSAGE_LIMIT],
                        error_category=category[:40],
                    )
            return McpCallResult(
                ok=False,
                error_code="TOOL_UPSTREAM_ERROR",
                error_message=text[:_UPSTREAM_MESSAGE_LIMIT],
                error_category="upstream_error",
            )
        return McpCallResult(
            ok=False,
            error_code="TOOL_UPSTREAM_ERROR",
            error_message="MCP tool reported an error without details",
            error_category="upstream_error",
        )

    structured = result.structuredContent if isinstance(result.structuredContent, dict) else None
    if not content:
        if structured is not None:
            return McpCallResult(ok=True, payload=structured)
        return McpCallResult(
            ok=False,
            error_code="TOOL_OUTPUT_INVALID",
            error_message="MCP tool returned no structured content",
            error_category="output_invalid",
        )
    if len(content) != 1 or len(text_blocks) != 1:
        # Reject mixed or multi-block content: the gateway requires one structured JSON object.
        return McpCallResult(
            ok=False,
            error_code="TOOL_OUTPUT_INVALID",
            error_message="MCP tool output must be a single JSON text block",
            error_category="output_invalid",
        )
    text = str(text_blocks[0].text)
    parsed, failure = _parse_structured_text(text)
    if parsed is not None:
        return McpCallResult(ok=True, payload=parsed)
    if structured is not None:
        return McpCallResult(ok=True, payload=structured)
    return McpCallResult(
        ok=False,
        error_code="TOOL_OUTPUT_INVALID",
        error_message=failure or "tool output is not valid JSON",
        error_category="output_invalid",
    )


class McpClientManager:
    """Spawns approved stdio MCP servers per call and reliably tears them down."""

    def __init__(
        self,
        servers: Mapping[str, McpServerConfig],
        *,
        pythonpath: str | None = None,
        cleanup_timeout_seconds: float = 5.0,
    ) -> None:
        self._servers: dict[str, McpServerConfig] = dict(servers)
        self._pythonpath = pythonpath
        self._cleanup_timeout = cleanup_timeout_seconds
        self._closed = False
        self._active_calls = 0

    @property
    def servers(self) -> Mapping[str, McpServerConfig]:
        return self._servers

    def _child_env(self, config: McpServerConfig) -> dict[str, str]:
        env = dict(config.env)
        if self._pythonpath:
            existing = [part for part in env.get("PYTHONPATH", "").split(os.pathsep) if part]
            if self._pythonpath not in existing:
                existing.insert(0, self._pythonpath)
            env["PYTHONPATH"] = os.pathsep.join(existing)
        env.setdefault("PYTHONUTF8", "1")
        env.setdefault("PYTHONIOENCODING", "utf-8")
        env.setdefault("PYTHONUNBUFFERED", "1")
        return env

    def _params(self, config: McpServerConfig) -> StdioServerParameters:
        return StdioServerParameters(
            command=config.command,
            args=list(config.args),
            env=self._child_env(config),
            cwd=config.cwd,
            encoding="utf-8",
            encoding_error_handler="replace",
        )

    async def call(
        self,
        server: str,
        remote_tool: str,
        arguments: dict[str, Any],
        timeout_seconds: float | None = None,
    ) -> McpCallResult:
        started = time.perf_counter()
        config = self._servers.get(server)
        if config is None:
            return _error(
                "TOOL_MCP_SERVER_UNKNOWN",
                "MCP server is not configured",
                "not_configured",
                started=started,
            )
        if not config.enabled:
            return _error(
                "TOOL_MCP_SERVER_DISABLED",
                "MCP server is disabled by configuration",
                "not_configured",
                started=started,
            )
        if remote_tool not in config.approved_tools:
            return _error(
                "TOOL_MCP_TOOL_NOT_APPROVED",
                "MCP tool is not approved in the server catalog",
                "failed",
                started=started,
            )
        if self._closed:
            return _error(
                "TOOL_MCP_CLIENT_CLOSED", "MCP client manager is closed", "unavailable", started=started
            )
        if timeout_seconds is None or timeout_seconds <= 0:
            timeout_seconds = config.call_timeout_seconds
        timeout = min(float(timeout_seconds), config.call_timeout_seconds)
        if timeout <= 0:
            return _error("TOOL_TIMEOUT", "invalid MCP timeout", "timeout", started=started)

        params = self._params(config)
        try:
            outcome = await self._run_bounded(params, remote_tool, arguments, deadline_seconds=timeout)
        except Exception as exc:  # pragma: no cover - defensive guard
            logger.warning(
                "mcp call unexpected failure server=%s tool=%s err=%s",
                server,
                remote_tool,
                type(exc).__name__,
            )
            return _error(
                "TOOL_MCP_UNAVAILABLE",
                "MCP server unavailable",
                "unavailable",
                started=started,
            )
        elapsed = time.perf_counter() - started
        if outcome.timed_out:
            logger.warning("mcp call timed out server=%s tool=%s timeout=%.2fs", server, remote_tool, timeout)
            return _error("TOOL_TIMEOUT", "MCP tool call timed out", "timeout", started=started)
        if outcome.cancelled:
            return _error("TOOL_MCP_CANCELLED", "MCP tool call was cancelled", "unavailable", started=started)
        if outcome.error is not None:
            result = _classify_exception(outcome.error, elapsed=elapsed, timeout=timeout)
            logger.warning(
                "mcp call failed server=%s tool=%s code=%s err=%s",
                server,
                remote_tool,
                result.error_code,
                ", ".join(sorted({type(item).__name__ for item in _flatten_exception(outcome.error)}))[:200],
            )
            return result
        if outcome.result is None:  # pragma: no cover - defensive guard
            return _error(
                "TOOL_OUTPUT_INVALID", "MCP tool returned no result", "output_invalid", started=started
            )
        parsed = parse_call_tool_result(outcome.result)
        if parsed.ok:
            return McpCallResult(
                ok=True,
                payload=parsed.payload,
                duration_ms=int((time.perf_counter() - started) * 1000),
            )
        return McpCallResult(
            ok=False,
            error_code=parsed.error_code,
            error_message=parsed.error_message,
            error_category=parsed.error_category,
            duration_ms=int((time.perf_counter() - started) * 1000),
        )

    async def _run_bounded(
        self,
        params: StdioServerParameters,
        remote_tool: str,
        arguments: dict[str, Any],
        *,
        deadline_seconds: float,
    ) -> _BoundedOutcome:
        """Run one stdio session in a child task, bounded by an explicit deadline."""

        async def operation() -> CallToolResult:
            async with (
                stdio_client(params) as (read_stream, write_stream),
                ClientSession(
                    read_stream,
                    write_stream,
                    read_timeout_seconds=timedelta(seconds=deadline_seconds),
                ) as session,
            ):
                await session.initialize()
                return await session.call_tool(remote_tool, arguments)

        self._active_calls += 1
        task = asyncio.create_task(operation(), name=f"mcp:{remote_tool}")
        try:
            done, _pending = await asyncio.wait({task}, timeout=deadline_seconds)
            if task in done:
                if task.cancelled():
                    return _BoundedOutcome(cancelled=True)
                error = task.exception()
                if error is not None:
                    return _BoundedOutcome(error=error)
                return _BoundedOutcome(result=task.result())
            task.cancel()
            done_after, pending_after = await asyncio.wait({task}, timeout=self._cleanup_timeout)
            if pending_after:
                logger.warning("mcp call cleanup did not finish in time for tool=%s", remote_tool)

                def _consume(finished: asyncio.Task[CallToolResult]) -> None:
                    if not finished.cancelled():
                        finished.exception()

                task.add_done_callback(_consume)
            elif not task.cancelled():
                task.exception()
            return _BoundedOutcome(timed_out=True)
        finally:
            self._active_calls -= 1

    async def aclose(self) -> None:
        """Mark the manager closed; per-call sessions are already drained before return."""

        self._closed = True


@dataclass
class _BoundedOutcome:
    result: CallToolResult | None = None
    error: BaseException | None = None
    timed_out: bool = False
    cancelled: bool = False


__all__ = ["McpCallResult", "McpClientManager", "parse_call_tool_result"]
