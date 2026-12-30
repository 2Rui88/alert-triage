"""C3 multi-agent collaborative investigation implemented as a resumable LangGraph graph.

Architecture:
- Supervisor plans/decomposes independent read-only subtasks or synthesizes the final report.
- Parallel read-only expert workers execute bounded tool loops via ``Send`` fan-out.
- Findings, hypotheses, conflicts, and validation decisions are recorded on an append-only
  shared blackboard (persisted to BlackboardRepository and projected per role/task).
- Two-layer validation combines deterministic ``ReportValidator`` hard checks with an
  independent rubric-based ``ReportSemanticReviewer``.
- Runtime risk escalation re-evaluates discovered production/write signals and enforces
  read-only bounds.
"""

from __future__ import annotations

import json
import operator
import time
from typing import Annotated, Any, Literal, TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Send
from pydantic import BaseModel, ConfigDict, Field

from app.core.errors import ModelUnavailableError
from app.domain.enums import BlackboardEntryType, RiskLevel, WorkflowStatus
from app.domain.models import DiagnosisReport, GeneratedBy, ReportDraft, ReportStatus
from app.domain.tooling import ToolCallContext
from app.infra.models.contracts import ModelRequest
from app.orchestration.blackboard import (
    build_blackboard_entry,
    format_blackboard_markdown,
    persist_blackboard_entries,
)
from app.orchestration.budget import c3_budget_exhausted, c3_usage
from app.orchestration.contracts import HandlerContext, HandlerResult
from app.orchestration.risk_escalation import evaluate_runtime_risk
from app.reports.semantic_reviewer import ReportSemanticReviewer
from app.reports.validator import ReportValidationResult
from app.settings import resolve_config_path


def _merge_unique_strs(existing: list[str] | None, updates: list[str] | None) -> list[str]:
    merged: list[str] = list(existing or [])
    seen = set(merged)
    for item in updates or []:
        if item not in seen:
            seen.add(item)
            merged.append(item)
    return merged


class C3State(TypedDict, total=False):
    # Parallel-safe append-only / delta reducers:
    blackboard: Annotated[list[dict[str, Any]], operator.add]
    evidence_ids: Annotated[list[str], _merge_unique_strs]
    gaps: Annotated[list[str], operator.add]
    tool_calls: Annotated[int, operator.add]
    model_calls: Annotated[int, operator.add]
    prompt_tokens: Annotated[int, operator.add]
    completion_tokens: Annotated[int, operator.add]
    # Control-flow & latest snapshot fields:
    subtasks: list[dict[str, Any]]
    follow_up_rounds: int
    repair_attempts: int
    format_retries: int
    started_at: float
    feedback: str
    route: str
    pending_report: dict[str, Any]
    final_report: dict[str, Any]
    stop_reason: str
    actual_model: str
    risk_escalated: bool
    escalation_reasons: list[str]
    effective_risk: str
    write_intent_detected: bool


class SubtaskSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(min_length=1, max_length=64)
    role: str = Field(min_length=1, max_length=64)
    goal: str = Field(min_length=1, max_length=600)
    allowed_tools: list[str] = Field(default_factory=list)
    completion_criteria: str = Field(default="", max_length=400)


class ConflictNote(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: str = Field(min_length=1, max_length=600)
    evidence_ids: list[str] = Field(default_factory=list)


class DispatchSubtasksDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["dispatch_subtasks"]
    hypotheses: list[str] = Field(default_factory=list)
    subtasks: list[SubtaskSpec] = Field(min_length=1, max_length=8)


class FollowUpDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["follow_up"]
    conflicts: list[ConflictNote] = Field(default_factory=list)
    subtasks: list[SubtaskSpec] = Field(min_length=1, max_length=8)


class SubmitReportDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["submit_report"]
    report: ReportDraft


class ExpertCallToolDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["call_tool"]
    tool_name: str = Field(min_length=1, max_length=100)
    arguments: dict[str, Any] = Field(default_factory=dict)
    thought: str | None = Field(default=None, max_length=400)


class ExpertConcludeDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["conclude_subtask"]
    summary: str = Field(min_length=1, max_length=1000)
    confidence: Literal["high", "medium", "low"] = "medium"
    evidence_ids: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)


class C3Handler:
    def __init__(self, context: HandlerContext) -> None:
        self.context = context
        self._settings = context.settings
        self._budgets = context.settings.orchestration.budgets
        prompts_dir = context.settings.orchestration.prompts_dir
        self._supervisor_system = resolve_config_path(
            context.settings,
            f"{prompts_dir}/{context.settings.orchestration.c3_supervisor_system_prompt}",
        ).read_text(encoding="utf-8")
        self._expert_system = resolve_config_path(
            context.settings,
            f"{prompts_dir}/{context.settings.orchestration.c3_expert_system_prompt}",
        ).read_text(encoding="utf-8")
        reviewer_prompt = resolve_config_path(
            context.settings,
            f"{prompts_dir}/{context.settings.orchestration.c3_semantic_review_prompt}",
        ).read_text(encoding="utf-8")
        self._reviewer = ReportSemanticReviewer(
            context.model,
            system_prompt=reviewer_prompt,
            redaction_hooks=context.redaction_hooks,
        )

    @classmethod
    def from_context(cls, context: HandlerContext) -> C3Handler:
        return cls(context)

    async def handle(self, context: HandlerContext) -> HandlerResult:
        checkpointer = context.checkpointer
        if checkpointer is None:
            if context.settings.app.environment == "production":
                raise RuntimeError("C3 production checkpoint saver must use MongoDB")
            checkpointer = InMemorySaver()
        graph = self._build_graph(checkpointer)
        config = {
            "configurable": {"thread_id": context.run.id},
            "recursion_limit": 80,
        }
        snapshot = await graph.aget_state(config)
        if snapshot.values and snapshot.values.get("final_report"):
            state = dict(snapshot.values)
        elif snapshot.values:
            state = dict(await graph.ainvoke(None, config))
        else:
            initial: C3State = {
                "blackboard": [],
                "evidence_ids": [],
                "gaps": [],
                "tool_calls": 0,
                "model_calls": 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "subtasks": [],
                "follow_up_rounds": 0,
                "repair_attempts": 0,
                "format_retries": 0,
                "started_at": time.time(),
                "feedback": "",
                "route": "",
                "stop_reason": "",
                "risk_escalated": False,
                "escalation_reasons": [],
                "effective_risk": context.triage.risk.value,
                "write_intent_detected": context.triage.write_intent,
            }
            state = dict(await graph.ainvoke(initial, config))

        report_payload = state.get("final_report")
        if not report_payload:
            raise RuntimeError("C3 graph finished without a report")
        report = DiagnosisReport.model_validate(report_payload)
        escalated_risk = (
            RiskLevel(str(state["effective_risk"]))
            if state.get("risk_escalated") and state.get("effective_risk")
            else None
        )
        return HandlerResult(
            status=(
                WorkflowStatus.COMPLETED
                if report.status != ReportStatus.INSUFFICIENT_EVIDENCE
                else WorkflowStatus.EVIDENCE_INSUFFICIENT
            ),
            report=report,
            evidence_ids=list(state.get("evidence_ids", [])),
            stop_reason=str(state.get("stop_reason") or "report_submitted"),
            usage=c3_usage(dict(state)),
            escalated_risk=escalated_risk,
            escalation_reasons=list(state.get("escalation_reasons", [])),
            write_intent_detected=bool(state.get("write_intent_detected", False)),
        )

    def _build_graph(self, checkpointer: Any) -> Any:
        builder = StateGraph(C3State)
        builder.add_node("supervisor_plan", self._supervisor_plan)
        builder.add_node("expert_worker", self._expert_worker)
        builder.add_node("supervisor_aggregate", self._supervisor_aggregate)
        builder.add_node("validate", self._validate)
        builder.add_node("fallback", self._fallback)

        builder.add_edge(START, "supervisor_plan")
        builder.add_conditional_edges(
            "supervisor_plan",
            self._route_after_plan,
            {
                "expert_worker": "expert_worker",
                "supervisor_plan": "supervisor_plan",
                "validate": "validate",
                "fallback": "fallback",
            },
        )
        builder.add_edge("expert_worker", "supervisor_aggregate")
        builder.add_conditional_edges(
            "supervisor_aggregate",
            self._route_after_aggregate,
            {
                "expert_worker": "expert_worker",
                "supervisor_plan": "supervisor_plan",
                "validate": "validate",
                "fallback": "fallback",
            },
        )
        builder.add_conditional_edges(
            "validate",
            lambda state: state.get("route", "fallback"),
            {
                "supervisor_plan": "supervisor_plan",
                "fallback": "fallback",
                "finish": END,
            },
        )
        builder.add_edge("fallback", END)
        return builder.compile(checkpointer=checkpointer)

    def _route_after_plan(self, state: C3State) -> str | list[Send]:
        route = state.get("route", "fallback")
        if route == "dispatch_workers":
            return self._build_worker_sends(state)
        return route

    def _route_after_aggregate(self, state: C3State) -> str | list[Send]:
        route = state.get("route", "fallback")
        if route == "dispatch_workers":
            return self._build_worker_sends(state)
        return route

    def _build_worker_sends(self, state: C3State) -> list[Send]:
        subtasks = list(state.get("subtasks", []))[: self._budgets.c3_max_parallel_branches]
        if not subtasks:
            return [
                Send(
                    "expert_worker",
                    {
                        "subtask": {
                            "task_id": "t_default",
                            "role": "general_expert",
                            "goal": self.context.run.request_text,
                            "allowed_tools": list(self.context.run.allowed_tools),
                            "completion_criteria": "收集相关只读证据",
                        },
                        "blackboard": list(state.get("blackboard", [])),
                        "remaining_tool_budget": self._budgets.c3_expert_max_tool_calls,
                    },
                )
            ]
        remaining_total = max(
            1, self._budgets.c3_max_tool_calls - int(state.get("tool_calls", 0))
        )
        per_worker_budget = max(
            1, min(self._budgets.c3_expert_max_tool_calls, remaining_total)
        )
        blackboard = list(state.get("blackboard", []))
        return [
            Send(
                "expert_worker",
                {
                    "subtask": subtask,
                    "blackboard": blackboard,
                    "remaining_tool_budget": per_worker_budget,
                },
            )
            for subtask in subtasks
        ]

    async def _supervisor_plan(self, state: C3State) -> dict[str, Any]:
        exhausted = c3_budget_exhausted(dict(state), self._budgets)
        if exhausted:
            return {"stop_reason": exhausted, "route": "fallback"}

        blackboard_md = format_blackboard_markdown(state.get("blackboard", []))
        prompt_payload = {
            "incident": {
                "id": self.context.incident.id,
                "title": self.context.incident.title,
                "service": self.context.incident.service,
                "environment": self.context.incident.environment,
                "severity": self.context.incident.severity,
            },
            "request_text": self.context.run.request_text,
            "allowed_tools": self.context.gateway.describe_tools(self.context.run.allowed_tools),
            "max_parallel_branches": self._budgets.c3_max_parallel_branches,
            "follow_up_rounds": int(state.get("follow_up_rounds", 0)),
            "max_follow_up_rounds": self._budgets.c3_max_follow_up_rounds,
            "feedback": state.get("feedback", ""),
            "all_evidence_ids": list(state.get("evidence_ids", [])),
            "gaps": list(state.get("gaps", [])),
        }
        user_prompt = (
            "TASK: c3_supervisor\n"
            f"CONTEXT:\n{json.dumps(prompt_payload, ensure_ascii=False)}\n"
            f"BLACKBOARD:\n{blackboard_md}"
        )
        return await self._call_supervisor(state, user_prompt=user_prompt, task_name="c3_supervisor")

    async def _supervisor_aggregate(self, state: C3State) -> dict[str, Any]:
        exhausted = c3_budget_exhausted(dict(state), self._budgets)
        if exhausted:
            return {"stop_reason": exhausted, "route": "fallback"}

        blackboard_entries = list(state.get("blackboard", []))
        escalation = evaluate_runtime_risk(
            incident=self.context.incident,
            triage=self.context.triage,
            texts=[str(item.get("content", "")) for item in blackboard_entries],
        )
        risk_updates: dict[str, Any] = {}
        if escalation.escalated:
            risk_updates = {
                "risk_escalated": True,
                "effective_risk": escalation.effective_risk.value,
                "escalation_reasons": list(
                    dict.fromkeys([*state.get("escalation_reasons", []), *escalation.reasons])
                ),
                "write_intent_detected": escalation.write_intent,
            }

        blackboard_md = format_blackboard_markdown(blackboard_entries)
        prompt_payload = {
            "incident": {
                "id": self.context.incident.id,
                "title": self.context.incident.title,
                "service": self.context.incident.service,
                "environment": self.context.incident.environment,
                "severity": self.context.incident.severity,
            },
            "follow_up_rounds": int(state.get("follow_up_rounds", 0)),
            "max_follow_up_rounds": self._budgets.c3_max_follow_up_rounds,
            "all_evidence_ids": list(state.get("evidence_ids", [])),
            "gaps": list(state.get("gaps", [])),
            "risk_escalated": bool(risk_updates.get("risk_escalated") or state.get("risk_escalated")),
        }
        user_prompt = (
            "TASK: c3_supervisor_aggregate\n"
            f"CONTEXT:\n{json.dumps(prompt_payload, ensure_ascii=False)}\n"
            f"BLACKBOARD:\n{blackboard_md}"
        )
        result = await self._call_supervisor(
            state, user_prompt=user_prompt, task_name="c3_supervisor_aggregate"
        )
        return {**risk_updates, **result}

    async def _call_supervisor(
        self, state: C3State, *, user_prompt: str, task_name: str
    ) -> dict[str, Any]:
        try:
            response = await self.context.model.complete(
                ModelRequest(
                    task=task_name,
                    system_prompt=self._supervisor_system,
                    user_prompt=user_prompt,
                    metadata={
                        "run_id": self.context.run.id,
                        "task": task_name,
                        "service": self.context.incident.service,
                        "environment": self.context.incident.environment,
                        "all_evidence_ids": list(state.get("evidence_ids", [])),
                    },
                )
            )
        except ModelUnavailableError:
            raise
        except Exception as exc:
            raise ModelUnavailableError("C3 supervisor model failed") from exc

        usage_delta: dict[str, Any] = {
            "model_calls": 1,
            "prompt_tokens": response.prompt_tokens,
            "completion_tokens": response.completion_tokens,
            "actual_model": response.model,
        }
        try:
            parsed = json.loads(response.content)
            if not isinstance(parsed, dict):
                raise ValueError("supervisor output must be a JSON object")
            action = parsed.get("action")
            if action in {"dispatch_subtasks", "follow_up"}:
                if action == "follow_up" and (
                    int(state.get("follow_up_rounds", 0)) >= self._budgets.c3_max_follow_up_rounds
                ):
                    return {
                        **usage_delta,
                        "feedback": (
                            "已达到最大补查轮次上限，请直接基于黑板已有证据提交报告（submit_report）。"
                        ),
                        "route": "supervisor_plan",
                    }
                if action == "dispatch_subtasks":
                    decision: DispatchSubtasksDecision | FollowUpDecision = (
                        DispatchSubtasksDecision.model_validate(parsed)
                    )
                    new_entries = [
                        build_blackboard_entry(
                            tenant_id=self.context.incident.tenant_id,
                            incident_id=self.context.incident.id,
                            run_id=self.context.run.id,
                            author_role="supervisor",
                            entry_type=BlackboardEntryType.HYPOTHESIS,
                            content=hyp,
                            clock=self.context.clock,
                            redaction_hooks=self.context.redaction_hooks,
                        )
                        for hyp in decision.hypotheses
                    ]
                    follow_up_round = int(state.get("follow_up_rounds", 0))
                else:
                    decision = FollowUpDecision.model_validate(parsed)
                    new_entries = [
                        build_blackboard_entry(
                            tenant_id=self.context.incident.tenant_id,
                            incident_id=self.context.incident.id,
                            run_id=self.context.run.id,
                            author_role="supervisor",
                            entry_type=BlackboardEntryType.CONFLICT,
                            content=conflict.description,
                            evidence_ids=conflict.evidence_ids,
                            clock=self.context.clock,
                            redaction_hooks=self.context.redaction_hooks,
                        )
                        for conflict in decision.conflicts
                    ]
                    follow_up_round = int(state.get("follow_up_rounds", 0)) + 1

                await persist_blackboard_entries(self.context.blackboard, new_entries)
                subtasks = [
                    self._sanitize_subtask(sub)
                    for sub in decision.subtasks[: self._budgets.c3_max_parallel_branches]
                ]
                return {
                    **usage_delta,
                    "blackboard": [entry.model_dump(mode="json") for entry in new_entries],
                    "subtasks": subtasks,
                    "follow_up_rounds": follow_up_round,
                    "feedback": "",
                    "route": "dispatch_workers",
                }
            if action == "submit_report":
                report_decision = SubmitReportDecision.model_validate(parsed)
                return {
                    **usage_delta,
                    "pending_report": report_decision.report.model_dump(mode="json"),
                    "feedback": "",
                    "route": "validate",
                }
            raise ValueError("unknown supervisor action")
        except (json.JSONDecodeError, ValueError) as exc:
            retries = int(state.get("format_retries", 0)) + 1
            if retries > self._budgets.c2_max_format_retries:
                return {
                    **usage_delta,
                    "format_retries": retries,
                    "stop_reason": "model_output_invalid",
                    "route": "fallback",
                }
            return {
                **usage_delta,
                "format_retries": retries,
                "feedback": f"MODEL_OUTPUT_INVALID: 仅允许输出严格 JSON。错误：{str(exc)[:300]}",
                "route": "supervisor_plan",
            }

    def _sanitize_subtask(self, subtask: SubtaskSpec) -> dict[str, Any]:
        run_allowed = set(self.context.run.allowed_tools)
        requested = [tool for tool in subtask.allowed_tools if tool in run_allowed]
        effective_tools = requested if requested else list(self.context.run.allowed_tools)
        return {
            "task_id": subtask.task_id,
            "role": subtask.role,
            "goal": subtask.goal,
            "allowed_tools": effective_tools,
            "completion_criteria": subtask.completion_criteria,
        }

    async def _expert_worker(self, worker_state: dict[str, Any]) -> dict[str, Any]:
        subtask = dict(worker_state.get("subtask", {}))
        task_id = str(subtask.get("task_id", "t1"))
        role = str(subtask.get("role", "expert"))
        allowed_tools = [
            tool
            for tool in subtask.get("allowed_tools", [])
            if tool in self.context.run.allowed_tools
        ] or list(self.context.run.allowed_tools)
        max_tools = int(worker_state.get("remaining_tool_budget", self._budgets.c3_expert_max_tool_calls))

        blackboard_md = format_blackboard_markdown(
            worker_state.get("blackboard", []), task_id=task_id
        )
        local_observations: list[dict[str, Any]] = []
        new_entries = []
        new_evidence_ids: list[str] = []
        new_gaps: list[str] = []
        local_tool_calls = 0
        local_model_calls = 0
        local_prompt_tokens = 0
        local_completion_tokens = 0
        concluded = False

        max_steps = max_tools + 2
        for _step in range(max_steps):
            prompt_payload = {
                "subtask": subtask,
                "incident": {
                    "service": self.context.incident.service,
                    "environment": self.context.incident.environment,
                    "title": self.context.incident.title,
                },
                "allowed_tools": self.context.gateway.describe_tools(allowed_tools),
                "remaining_tool_budget": max(0, max_tools - local_tool_calls),
                "local_observations": local_observations,
                "local_evidence_ids": new_evidence_ids,
            }
            user_prompt = (
                "TASK: c3_expert\n"
                f"CONTEXT:\n{json.dumps(prompt_payload, ensure_ascii=False)}\n"
                f"SCOPED_BLACKBOARD:\n{blackboard_md}"
            )
            try:
                response = await self.context.model.complete(
                    ModelRequest(
                        task="c3_expert",
                        system_prompt=self._expert_system,
                        user_prompt=user_prompt,
                        metadata={
                            "run_id": self.context.run.id,
                            "task": "c3_expert",
                            "task_id": task_id,
                            "service": self.context.incident.service,
                            "environment": self.context.incident.environment,
                            "all_evidence_ids": list(new_evidence_ids),
                        },
                    )
                )
            except Exception as exc:
                new_gaps.append(f"分支 {task_id}({role}) 模型调用失败：{type(exc).__name__}")
                break

            local_model_calls += 1
            local_prompt_tokens += response.prompt_tokens
            local_completion_tokens += response.completion_tokens

            try:
                parsed = json.loads(response.content)
                if not isinstance(parsed, dict):
                    raise ValueError("expert output must be a JSON object")
                action = parsed.get("action")
                if action == "call_tool":
                    if local_tool_calls >= max_tools:
                        new_gaps.append(f"分支 {task_id}({role}) 达到工具调用预算上限")
                        break
                    call_decision = ExpertCallToolDecision.model_validate(parsed)
                    local_tool_calls += 1
                    outcome = await self.context.gateway.execute(
                        ToolCallContext(
                            tenant_id=self.context.incident.tenant_id,
                            incident_id=self.context.incident.id,
                            run_id=self.context.run.id,
                            incident_service=self.context.incident.service,
                            incident_environment=self.context.incident.environment,
                            actor=self.context.run.principal,
                            complexity=self.context.triage.complexity,
                            allowed_tools=allowed_tools,
                            tool_name=call_decision.tool_name,
                            arguments=call_decision.arguments,
                            trace_id=self.context.run.trace_id,
                        )
                    )
                    if outcome.success and outcome.evidence_ids:
                        for ev_id, ref in zip(outcome.evidence_ids, outcome.evidence_refs, strict=False):
                            new_evidence_ids.append(ev_id)
                            excerpt = outcome.content[:600]
                            local_observations.append(
                                {
                                    "evidence_id": ev_id,
                                    "source_system": ref.source_system,
                                    "tool_name": ref.tool_name,
                                    "observed_at": ref.observed_at.isoformat(),
                                    "version": ref.version,
                                    "excerpt": excerpt,
                                }
                            )
                            new_entries.append(
                                build_blackboard_entry(
                                    tenant_id=self.context.incident.tenant_id,
                                    incident_id=self.context.incident.id,
                                    run_id=self.context.run.id,
                                    task_id=task_id,
                                    author_role=role,
                                    entry_type=BlackboardEntryType.OBSERVATION,
                                    content=f"[{ref.tool_name}] {excerpt[:300]}",
                                    structured_data={
                                        "source_system": ref.source_system,
                                        "tool_name": ref.tool_name,
                                        "resource": ref.resource,
                                        "version": ref.version,
                                        "observed_at": ref.observed_at.isoformat(),
                                        "is_simulated": ref.is_simulated,
                                        "is_stale": ref.is_stale,
                                    },
                                    evidence_ids=[ev_id],
                                    clock=self.context.clock,
                                    redaction_hooks=self.context.redaction_hooks,
                                )
                            )
                    else:
                        gap_msg = (
                            f"分支 {task_id}({role}) 工具 {outcome.tool_name} 未取得证据："
                            f"{outcome.error_code or 'empty'}"
                        )
                        new_gaps.append(gap_msg)
                        new_entries.append(
                            build_blackboard_entry(
                                tenant_id=self.context.incident.tenant_id,
                                incident_id=self.context.incident.id,
                                run_id=self.context.run.id,
                                task_id=task_id,
                                author_role=role,
                                entry_type=BlackboardEntryType.OPEN_QUESTION,
                                content=gap_msg,
                                clock=self.context.clock,
                                redaction_hooks=self.context.redaction_hooks,
                            )
                        )
                elif action == "conclude_subtask":
                    conclusion = ExpertConcludeDecision.model_validate(parsed)
                    valid_refs = [eid for eid in conclusion.evidence_ids if eid in set(new_evidence_ids)]
                    new_entries.append(
                        build_blackboard_entry(
                            tenant_id=self.context.incident.tenant_id,
                            incident_id=self.context.incident.id,
                            run_id=self.context.run.id,
                            task_id=task_id,
                            author_role=role,
                            entry_type=BlackboardEntryType.SUBTASK_CONCLUSION,
                            content=conclusion.summary,
                            structured_data={
                                "confidence": conclusion.confidence,
                                "open_questions": conclusion.open_questions,
                            },
                            evidence_ids=valid_refs,
                            clock=self.context.clock,
                            redaction_hooks=self.context.redaction_hooks,
                        )
                    )
                    concluded = True
                    break
                else:
                    raise ValueError("unknown expert action")
            except (json.JSONDecodeError, ValueError) as exc:
                new_gaps.append(f"分支 {task_id}({role}) 输出解析失败：{str(exc)[:120]}")
                break

        if not concluded and new_evidence_ids:
            new_entries.append(
                build_blackboard_entry(
                    tenant_id=self.context.incident.tenant_id,
                    incident_id=self.context.incident.id,
                    run_id=self.context.run.id,
                    task_id=task_id,
                    author_role=role,
                    entry_type=BlackboardEntryType.SUBTASK_CONCLUSION,
                    content=f"分支 {task_id} 已收集 {len(new_evidence_ids)} 条证据后受限结束。",
                    evidence_ids=new_evidence_ids,
                    clock=self.context.clock,
                    redaction_hooks=self.context.redaction_hooks,
                )
            )

        await persist_blackboard_entries(self.context.blackboard, new_entries)
        return {
            "blackboard": [entry.model_dump(mode="json") for entry in new_entries],
            "evidence_ids": new_evidence_ids,
            "gaps": new_gaps,
            "tool_calls": local_tool_calls,
            "model_calls": local_model_calls,
            "prompt_tokens": local_prompt_tokens,
            "completion_tokens": local_completion_tokens,
        }

    async def _validate(self, state: C3State) -> dict[str, Any]:
        raw_draft = state.get("pending_report")
        if not isinstance(raw_draft, dict):
            return {"stop_reason": "validation_failed", "route": "fallback"}
        draft = ReportDraft.model_validate(raw_draft)
        evidence_list = await self.context.evidence.list_by_run(
            self.context.incident.tenant_id, self.context.run.id
        )

        # Layer 1: Deterministic hard validation
        result = self.context.validator.validate(
            draft,
            incident=self.context.incident,
            run=self.context.run,
            evidence=evidence_list,
        )
        repairs = int(state.get("repair_attempts", 0))
        if not result.valid:
            feedback = self.context.validator.repair_feedback(result)
            decision_entry = build_blackboard_entry(
                tenant_id=self.context.incident.tenant_id,
                incident_id=self.context.incident.id,
                run_id=self.context.run.id,
                author_role="validator",
                entry_type=BlackboardEntryType.VALIDATION_DECISION,
                content=f"硬校验未通过：{feedback[:300]}",
                clock=self.context.clock,
                redaction_hooks=self.context.redaction_hooks,
            )
            await persist_blackboard_entries(self.context.blackboard, [decision_entry])
            if repairs < self._budgets.c3_max_repair_attempts:
                return {
                    "blackboard": [decision_entry.model_dump(mode="json")],
                    "repair_attempts": repairs + 1,
                    "feedback": f"VALIDATION_ERRORS:\n{feedback}",
                    "route": "supervisor_plan",
                }
            return {
                "blackboard": [decision_entry.model_dump(mode="json")],
                "stop_reason": "validation_failed",
                "route": "fallback",
            }

        validated_draft = result.draft
        limitations = list(result.limitations)
        extra_usage: dict[str, Any] = {}

        # Layer 2: Independent rubric-based semantic review
        if self._settings.orchestration.c3_semantic_review_enabled:
            blackboard_md = format_blackboard_markdown(state.get("blackboard", []))
            try:
                semantic_decision, pt, ct = await self._reviewer.review(
                    run_id=self.context.run.id,
                    incident=self.context.incident,
                    draft=validated_draft,
                    blackboard_markdown=blackboard_md,
                    evidence=evidence_list,
                )
                extra_usage = {
                    "model_calls": 1,
                    "prompt_tokens": pt,
                    "completion_tokens": ct,
                }
                sem_entry = build_blackboard_entry(
                    tenant_id=self.context.incident.tenant_id,
                    incident_id=self.context.incident.id,
                    run_id=self.context.run.id,
                    author_role="semantic_reviewer",
                    entry_type=BlackboardEntryType.VALIDATION_DECISION,
                    content=f"语义评审决定：{semantic_decision.decision}；{'；'.join(semantic_decision.reasons[:3])}",
                    structured_data=semantic_decision.rubric_scores.model_dump(mode="json"),
                    clock=self.context.clock,
                    redaction_hooks=self.context.redaction_hooks,
                )
                await persist_blackboard_entries(self.context.blackboard, [sem_entry])
                extra_usage["blackboard"] = [sem_entry.model_dump(mode="json")]

                if semantic_decision.decision == "rework":
                    if repairs < self._budgets.c3_max_repair_attempts:
                        return {
                            **extra_usage,
                            "repair_attempts": repairs + 1,
                            "feedback": (
                                "SEMANTIC_REVIEW_FEEDBACK: "
                                f"{semantic_decision.feedback or '请根据黑板证据与冲突修订报告'}"
                            ),
                            "route": "supervisor_plan",
                        }
                    if validated_draft.status == ReportStatus.CONFIRMED:
                        validated_draft.status = ReportStatus.HIGHLY_SUSPECTED
                    limitations.append("语义评审建议修订且已达修订上限，已按策略降级。")
                elif semantic_decision.decision == "insufficient_evidence":
                    validated_draft.status = ReportStatus.INSUFFICIENT_EVIDENCE
                    limitations.append("语义评审判定证据不足以支撑确认结论。")
            except (json.JSONDecodeError, ValueError, ModelUnavailableError) as exc:
                limitations.append(f"语义评审跳过或降级（{type(exc).__name__}），已保留硬校验结果。")

        # Runtime risk escalation check across draft + blackboard
        blackboard_texts = [str(item.get("content", "")) for item in state.get("blackboard", [])]
        draft_texts = [validated_draft.summary, validated_draft.conclusion, *validated_draft.next_steps]
        escalation = evaluate_runtime_risk(
            incident=self.context.incident,
            triage=self.context.triage,
            texts=[*blackboard_texts, *draft_texts],
        )
        risk_updates: dict[str, Any] = {}
        if escalation.escalated or state.get("risk_escalated"):
            limitations.append(
                "运行中触发风险升级：涉及生产或写操作建议，本阶段仅提供只读报告，禁止自动执行。"
            )
            risk_updates = {
                "risk_escalated": True,
                "effective_risk": escalation.effective_risk.value
                if escalation.escalated
                else state.get("effective_risk", self.context.triage.risk.value),
                "escalation_reasons": list(
                    dict.fromkeys([*state.get("escalation_reasons", []), *escalation.reasons])
                ),
                "write_intent_detected": escalation.write_intent or bool(state.get("write_intent_detected")),
            }
        elif self.context.triage.write_intent:
            write_note = str(self.context.validator.policy.get("limitations", {}).get("write_intent", ""))
            if write_note and write_note not in limitations:
                limitations.append(write_note)

        final_result = ReportValidationResult(
            draft=validated_draft,
            limitations=list(dict.fromkeys(limitations)),
        )
        report = self.context.validator.build_report(
            final_result,
            incident=self.context.incident,
            run=self.context.run,
            generated_by=GeneratedBy(
                model=str(state.get("actual_model") or self._settings.model.model_name),
                prompt_version=self._settings.model.prompt_version,
            ),
        )
        return {
            **extra_usage,
            **risk_updates,
            "final_report": report.model_dump(mode="json"),
            "stop_reason": "report_submitted",
            "route": "finish",
        }

    async def _fallback(self, state: C3State) -> dict[str, Any]:
        reason = str(state.get("stop_reason") or "budget_exhausted")
        evidence_ids = list(state.get("evidence_ids", []))
        gaps = list(state.get("gaps", []))
        draft, limitations = self.context.validator.fallback_draft(
            reason=reason,
            evidence_ids=evidence_ids,
            gaps=gaps,
        )
        evidence_list = await self.context.evidence.get_by_ids(
            self.context.incident.tenant_id, evidence_ids
        )
        result = self.context.validator.validate(
            draft, incident=self.context.incident, run=self.context.run, evidence=evidence_list
        )
        if not result.valid and result.draft.evidence_ids:
            draft.evidence_ids = []
            result = self.context.validator.validate(
                draft, incident=self.context.incident, run=self.context.run, evidence=[]
            )
        result.limitations = list(dict.fromkeys([*result.limitations, *limitations]))
        report = self.context.validator.build_report(
            result,
            incident=self.context.incident,
            run=self.context.run,
            generated_by=GeneratedBy(
                model=str(
                    self.context.validator.policy.get("generated_by", {}).get(
                        "c2_fallback_model", "deterministic:fallback-report"
                    )
                ),
                prompt_version=self._settings.model.prompt_version,
            ),
        )
        return {
            "final_report": report.model_dump(mode="json"),
            "stop_reason": reason,
            "route": "finish",
        }


__all__ = ["C3Handler", "C3State"]
