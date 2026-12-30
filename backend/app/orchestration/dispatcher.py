"""Complexity dispatcher. It imports independent handlers but never couples them."""

from __future__ import annotations

from dataclasses import dataclass

from app.domain.enums import Complexity
from app.domain.tooling import ToolGatewayPort
from app.orchestration.contracts import HandlerContext, HandlerResult
from app.orchestration.handlers.c1 import C1Handler
from app.orchestration.handlers.c2 import C2Handler
from app.orchestration.handlers.c3 import C3Handler


@dataclass(frozen=True, slots=True)
class DispatchPlan:
    handler: str
    complexity: Complexity
    allowed_tools: list[str]


class Dispatcher:
    def __init__(self, gateway: ToolGatewayPort, *, c1_scenarios: dict) -> None:
        self._gateway = gateway
        self._c1 = C1Handler(gateway, scenarios=c1_scenarios)

    def plan(self, complexity: Complexity, scenario: str) -> DispatchPlan:
        if complexity == Complexity.C3:
            return DispatchPlan(
                handler="c3",
                complexity=complexity,
                allowed_tools=self._gateway.allowed_tool_names(Complexity.C3),
            )
        if complexity == Complexity.C1 and self._c1.supports_scenario(scenario):
            return DispatchPlan(
                handler="c1",
                complexity=complexity,
                allowed_tools=self._gateway.allowed_tool_names(complexity),
            )
        return DispatchPlan(
            handler="c2",
            complexity=Complexity.C2,
            allowed_tools=self._gateway.allowed_tool_names(Complexity.C2),
        )

    async def handle(self, context: HandlerContext, plan: DispatchPlan | None = None) -> HandlerResult:
        selected = plan or self.plan(context.triage.complexity, context.triage.scenario)
        if selected.handler == "c1":
            return await self._c1.handle(context)
        if selected.handler == "c2":
            return await C2Handler.from_context(context).handle(context)
        return await C3Handler.from_context(context).handle(context)


__all__ = ["DispatchPlan", "Dispatcher"]
