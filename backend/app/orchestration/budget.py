"""Deterministic budget checks; models never own or mutate budgets."""

from __future__ import annotations

import time
from typing import Any

from app.domain.models import BudgetUsage
from app.settings import BudgetsConfig


def c2_budget_exhausted(state: dict[str, Any], budgets: BudgetsConfig) -> str | None:
    if int(state.get("model_calls", 0)) >= budgets.c2_max_model_calls:
        return "budget_exhausted"
    if float(state.get("started_at", time.time())) + budgets.c2_max_wall_seconds <= time.time():
        return "wall_time_exhausted"
    return None


def c2_usage(state: dict[str, Any]) -> BudgetUsage:
    return BudgetUsage(
        tool_calls=int(state.get("tool_calls", 0)),
        model_calls=int(state.get("model_calls", 0)),
        prompt_tokens=int(state.get("prompt_tokens", 0)),
        completion_tokens=int(state.get("completion_tokens", 0)),
        wall_ms=max(0, int((time.time() - float(state.get("started_at", time.time()))) * 1000)),
    )


def c3_budget_exhausted(state: dict[str, Any], budgets: BudgetsConfig) -> str | None:
    if int(state.get("model_calls", 0)) >= budgets.c3_max_model_calls:
        return "budget_exhausted"
    if int(state.get("tool_calls", 0)) >= budgets.c3_max_tool_calls:
        return "budget_exhausted"
    if float(state.get("started_at", time.time())) + budgets.c3_max_wall_seconds <= time.time():
        return "wall_time_exhausted"
    return None


def c3_usage(state: dict[str, Any]) -> BudgetUsage:
    return c2_usage(state)


__all__ = ["c2_budget_exhausted", "c2_usage", "c3_budget_exhausted", "c3_usage"]
