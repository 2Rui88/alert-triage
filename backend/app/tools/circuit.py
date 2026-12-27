"""Small per-tool circuit breaker with closed/open/half-open states."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta


@dataclass
class _CircuitState:
    failures: int = 0
    opened_at: datetime | None = None
    half_open_in_flight: bool = False


class ToolCircuitBreaker:
    def __init__(self, *, enabled: bool = True) -> None:
        self._enabled = enabled
        self._states: dict[str, _CircuitState] = {}

    def allow(self, tool: str, *, now: datetime, failure_threshold: int, reset_seconds: int) -> bool:
        if not self._enabled:
            return True
        state = self._states.setdefault(tool, _CircuitState())
        if state.opened_at is None:
            return True
        if now.astimezone(UTC) >= state.opened_at.astimezone(UTC) + timedelta(seconds=reset_seconds):
            if state.half_open_in_flight:
                return False
            state.half_open_in_flight = True
            return True
        return False

    def success(self, tool: str) -> None:
        self._states[tool] = _CircuitState()

    def failure(self, tool: str, *, now: datetime, failure_threshold: int) -> None:
        if not self._enabled:
            return
        state = self._states.setdefault(tool, _CircuitState())
        state.failures += 1
        state.half_open_in_flight = False
        if state.failures >= failure_threshold or state.opened_at is not None:
            state.opened_at = now.astimezone(UTC)

    def state(self, tool: str, *, now: datetime) -> str:
        current = self._states.get(tool)
        if current is None or current.opened_at is None:
            return "closed"
        return "open"


__all__ = ["ToolCircuitBreaker"]
