"""C2 single-domain bounded investigation implemented as a resumable LangGraph graph."""

from __future__ import annotations

import json
import time
from typing import Any, Literal, TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, ConfigDict, Field

from app.core.errors import ModelUnavailableError
from app.domain.enums import WorkflowStatus
from app.domain.models import GeneratedBy, ReportDraft, ReportStatus
from app.domain.tooling import ToolCallContext
from app.infra.models.contracts import ModelRequest
from app.orchestration.budget import c2_budget_exhausted, c2_usage
from app.orchestration.contracts import HandlerContext, HandlerResult
from app.orchestration.risk_escalation import evaluate_runtime_risk
from app.settings import resolve_config_path


class C2State(TypedDict, total=False):
    observations: list[dict[str, Any]]
    evidence_ids: list[str]
    gaps: list[str]
    tool_calls: int
    model_calls: int
    format_retries: int
    repair_attempts: int
    prompt_tokens: int
    completion_tokens: int
    started_at: float
    feedback: str
    route: str
    pending_report: dict[str, Any]
    pending_action: dict[str, Any]
    final_report: dict[str, Any]
    stop_reason: str
    actual_model: str


class CallToolDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["call_tool"]
    tool_name: str = Field(min_length=1, max_length=100)
    arguments: dict[str, Any] = Field(default_factory=dict)
    thought: str | None = Field(default=None, max_length=400)


class SubmitReportDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["submit_report"]
    report: ReportDraft


class C2Handler:
    def __init__(self, context: HandlerContext) -> None:
        self.context = context
        self._settings = context.settings
        self._budgets = context.settings.orchestration.budgets
        prompts = context.settings.orchestration.prompts_dir
        self._system = resolve_config_path(
            context.settings,
            f"{prompts}/{context.settings.orchestration.c2_system_prompt}",
        ).read_text(encoding="utf-8")
        self._user_template = resolve_config_path(context.settings, f"{prompts}/c2_user.md").read_text(
            encoding="utf-8"
        )

    @classmethod
    def from_context(cls, context: HandlerContext) -> C2Handler:
        return cls(context)

    async def handle(self, context: HandlerContext) -> HandlerResult:
        checkpointer = context.checkpointer
        if checkpointer is None:
            if context.settings.app.environment == "production":
                raise RuntimeError("C2 production checkpoint saver must use MongoDB")
            checkpointer = InMemorySaver()
        graph = self._build_graph(checkpointer)
        config = {
            "configurable": {"thread_id": context.run.id},
            "recursion_limit": 80,
        }
        snapshot = await graph.aget_state(config)
        if snapshot.values:
            if snapshot.values.get("final_report"):
                state = dict(snapshot.values)
            else:
                state = dict(await graph.ainvoke(None, config))
        else:
            initial: C2State = {
                "observations": [],
                "evidence_ids": [],
                "gaps": [],
                "tool_calls": 0,
                "model_calls": 0,
                "format_retries": 0,
                "repair_attempts": 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "started_at": time.time(),
                "feedback": "",
                "route": "",
                "stop_reason": "",
            }
            state = dict(await graph.ainvoke(initial, config))
        report_payload = state.get("final_report")
        if not report_payload:
            raise RuntimeError("C2 graph finished without a report")
        from app.domain.models import DiagnosisReport

        report = DiagnosisReport.model_validate(report_payload)
        escalation = evaluate_runtime_risk(
            incident=context.incident,
            triage=context.triage,
            texts=[report.summary, report.conclusion, *report.next_steps],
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
            usage=c2_usage(dict(state)),
            escalated_risk=escalation.effective_risk if escalation.escalated else None,
            escalation_reasons=escalation.reasons,
            write_intent_detected=escalation.write_intent,
        )

    def _build_graph(self, checkpointer: Any) -> Any:
        builder = StateGraph(C2State)
        builder.add_node("reason", self._reason)
        builder.add_node("act", self._act)
        builder.add_node("validate", self._validate)
        builder.add_node("fallback", self._fallback)
        builder.add_edge(START, "reason")
        routes = {
            "act": "act",
            "validate": "validate",
            "reason": "reason",
            "fallback": "fallback",
            "finish": END,
        }
        builder.add_conditional_edges("reason", lambda state: state.get("route", "fallback"), routes)
        builder.add_edge("act", "reason")
        builder.add_conditional_edges("validate", lambda state: state.get("route", "fallback"), routes)
        builder.add_edge("fallback", END)
        return builder.compile(checkpointer=checkpointer)

    async def _reason(self, state: C2State) -> dict[str, Any]:
        exhausted = c2_budget_exhausted(dict(state), self._budgets)
        if exhausted:
            return {"stop_reason": exhausted, "route": "fallback"}
        try:
            evidence = await self.context.evidence.get_by_ids(
                self.context.incident.tenant_id, list(state.get("evidence_ids", []))
            )
            metadata = [
                {
                    "evidence_id": item.id,
                    "source_system": item.source_system,
                    "tool": item.tool_name,
                    "resource": item.resource,
                    "version": item.resource_version,
                    "observed_at": item.observed_at.isoformat(),
                    "is_simulated": item.is_simulated,
                    "is_stale": item.is_stale,
                    "excerpt": item.excerpt[:500],
                }
                for item in evidence
            ]
            user_prompt = self._prompt(state, metadata)
            response = await self.context.model.complete(
                ModelRequest(
                    task="c2_investigation",
                    system_prompt=self._system,
                    user_prompt=user_prompt,
                    metadata={
                        "run_id": self.context.run.id,
                        "service": self.context.incident.service,
                        "environment": self.context.incident.environment,
                        "last_evidence_id": (
                            list(state.get("evidence_ids", []))[-1] if state.get("evidence_ids") else ""
                        ),
                        "all_evidence_ids": list(state.get("evidence_ids", [])),
                    },
                )
            )
        except ModelUnavailableError:
            raise
        except Exception as exc:
            # Unexpected provider failures retain the run for a bounded worker retry.
            raise ModelUnavailableError("C2 model reasoning failed") from exc
        model_calls = int(state.get("model_calls", 0)) + 1
        usage = {
            "model_calls": model_calls,
            "prompt_tokens": int(state.get("prompt_tokens", 0)) + response.prompt_tokens,
            "completion_tokens": int(state.get("completion_tokens", 0)) + response.completion_tokens,
            "actual_model": response.model,
        }
        try:
            parsed = json.loads(response.content)
            if not isinstance(parsed, dict):
                raise ValueError("model output must be a JSON object")
            action = parsed.get("action")
            if action == "call_tool":
                decision: CallToolDecision | SubmitReportDecision = CallToolDecision.model_validate(parsed)
                if int(state.get("tool_calls", 0)) >= self._budgets.c2_max_tool_calls:
                    return {**usage, "stop_reason": "budget_exhausted", "route": "fallback"}
                return {
                    **usage,
                    "pending_action": {
                        "tool_name": decision.tool_name,
                        "arguments": decision.arguments,
                    },
                    "route": "act",
                }
            if action == "submit_report":
                decision = SubmitReportDecision.model_validate(parsed)
                return {
                    **usage,
                    "pending_report": decision.report.model_dump(mode="json"),
                    "route": "validate",
                }
            raise ValueError("unknown model action")
        except (json.JSONDecodeError, ValueError) as exc:
            retries = int(state.get("format_retries", 0)) + 1
            if retries > self._budgets.c2_max_format_retries:
                return {
                    **usage,
                    "format_retries": retries,
                    "stop_reason": "model_output_invalid",
                    "route": "fallback",
                }
            return {
                **usage,
                "format_retries": retries,
                "feedback": (
                    "MODEL_OUTPUT_INVALID: 只输出一个严格 JSON 对象（call_tool 或 submit_report），"
                    f"不得包含额外文字或未知字段。错误：{str(exc)[:300]}"
                ),
                "route": "reason",
            }

    async def _act(self, state: C2State) -> dict[str, Any]:
        tool_calls = int(state.get("tool_calls", 0)) + 1
        action = state.get("pending_action")
        if not isinstance(action, dict):
            return {
                "tool_calls": tool_calls,
                "gaps": [*state.get("gaps", []), "模型工具动作在恢复后缺少参数，已记为缺口"],
                "route": "reason",
                "feedback": "上一次工具动作无法恢复，请重新选择只读工具或提交当前证据。",
            }
        outcome = await self.context.gateway.execute(
            ToolCallContext(
                tenant_id=self.context.incident.tenant_id,
                incident_id=self.context.incident.id,
                run_id=self.context.run.id,
                incident_service=self.context.incident.service,
                incident_environment=self.context.incident.environment,
                actor=self.context.run.principal,
                complexity=self.context.triage.complexity,
                allowed_tools=self.context.run.allowed_tools,
                tool_name=str(action.get("tool_name", "")),
                arguments=dict(action.get("arguments", {})),
                trace_id=self.context.run.trace_id,
            )
        )
        observations = list(state.get("observations", []))
        gaps = list(state.get("gaps", []))
        evidence_ids = list(state.get("evidence_ids", []))
        if outcome.success and outcome.evidence_ids:
            for evidence_id, reference in zip(outcome.evidence_ids, outcome.evidence_refs, strict=False):
                observations.append(
                    {
                        "evidence_id": evidence_id,
                        "source_system": reference.source_system,
                        "tool_name": reference.tool_name,
                        "resource": reference.resource,
                        "version": reference.version,
                        "observed_at": reference.observed_at.isoformat(),
                        "is_simulated": reference.is_simulated,
                        "is_stale": reference.is_stale,
                        "content": outcome.content[: self._budgets.max_tool_result_chars_in_context],
                    }
                )
            evidence_ids.extend(outcome.evidence_ids)
        else:
            gap = (
                f"工具 {outcome.tool_name} 未取得证据："
                f"{outcome.error_code or 'empty'}；这是观察缺口，不是否定证据。"
            )
            gaps.append(gap)
            observations.append({"tool_name": outcome.tool_name, "failure": gap})
        observations = observations[-self._budgets.max_observations_in_context :]
        feedback = (
            "TOOL_OBSERVATION: 上一只读工具已返回，请仅依据已收集证据继续判断，"
            "或调用 submit_report 提交报告。"
        )
        return {
            "tool_calls": tool_calls,
            "observations": observations,
            "evidence_ids": list(dict.fromkeys(evidence_ids)),
            "gaps": gaps,
            "feedback": feedback,
            "route": "reason",
        }

    async def _validate(self, state: C2State) -> dict[str, Any]:
        try:
            draft = ReportDraft.model_validate(state.get("pending_report", {}))
        except Exception as exc:
            return await self._invalid_validation(state, [f"报告结构非法：{str(exc)[:300]}"])
        evidence = await self.context.evidence.get_by_ids(
            self.context.incident.tenant_id, list(state.get("evidence_ids", []))
        )
        result = self.context.validator.validate(
            draft, incident=self.context.incident, run=self.context.run, evidence=evidence
        )
        if result.valid:
            report = self.context.validator.build_report(
                result,
                incident=self.context.incident,
                run=self.context.run,
                generated_by=GeneratedBy(
                    model=str(state.get("actual_model") or self._settings.model.model_name),
                    prompt_version=self._settings.model.prompt_version,
                ),
            )
            return {
                "final_report": report.model_dump(mode="json"),
                "stop_reason": "report_submitted",
                "route": "finish",
            }
        return await self._invalid_validation(state, result.errors)

    async def _invalid_validation(self, state: C2State, errors: list[str]) -> dict[str, Any]:
        repairs = int(state.get("repair_attempts", 0))
        if repairs >= self._budgets.c2_max_repair_attempts:
            return {
                "feedback": "VALIDATION_ERRORS:\n" + "\n".join(f"- {item}" for item in errors[:8]),
                "stop_reason": "validation_failed",
                "route": "fallback",
            }
        feedback = "VALIDATION_ERRORS:\n" + "\n".join(f"- {item}" for item in errors[:8])
        return {
            "repair_attempts": repairs + 1,
            "feedback": feedback,
            "route": "reason",
        }

    async def _fallback(self, state: C2State) -> dict[str, Any]:
        reason = str(state.get("stop_reason") or "validation_failed")
        evidence_ids = list(state.get("evidence_ids", []))
        draft, limitations = self.context.validator.fallback_draft(
            reason=reason, evidence_ids=evidence_ids, gaps=list(state.get("gaps", []))
        )
        evidence = await self.context.evidence.get_by_ids(self.context.incident.tenant_id, evidence_ids)
        result = self.context.validator.validate(
            draft, incident=self.context.incident, run=self.context.run, evidence=evidence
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
                model="deterministic:fallback-report",
                prompt_version=self._settings.model.prompt_version,
            ),
        )
        return {
            "final_report": report.model_dump(mode="json"),
            "stop_reason": reason,
            "route": "finish",
        }

    def _prompt(self, state: C2State, evidence_metadata: list[dict[str, Any]]) -> str:
        incident_json = {
            "incident_id": self.context.incident.id,
            "incident_number": self.context.incident.incident_number,
            "title": self.context.incident.title,
            "service": self.context.incident.service,
            "environment": self.context.incident.environment,
            "severity": self.context.incident.severity,
            "description": self.context.incident.description,
            "alert_name": self.context.alert.alert_name if self.context.alert else None,
            "labels": self.context.alert.labels if self.context.alert else {},
        }
        replacements = {
            "$incident_json": json.dumps(incident_json, ensure_ascii=False, default=str),
            "$request_text": self.context.run.request_text,
            "$triage_json": self.context.triage.model_dump_json(),
            "$tools_json": json.dumps(
                self.context.gateway.describe_tools(self.context.run.allowed_tools),
                ensure_ascii=False,
            ),
            "$observations_json": json.dumps(state.get("observations", []), ensure_ascii=False, default=str),
            "$evidence_json": json.dumps(evidence_metadata, ensure_ascii=False, default=str),
            "$budget_json": json.dumps(
                {
                    "usage": state.get("tool_calls", 0),
                    "max_tool_calls": self._budgets.c2_max_tool_calls,
                    "model_calls": state.get("model_calls", 0),
                    "max_model_calls": self._budgets.c2_max_model_calls,
                    "repair_attempts": state.get("repair_attempts", 0),
                    "max_repair_attempts": self._budgets.c2_max_repair_attempts,
                    "wall_seconds": round(time.time() - float(state.get("started_at", time.time())), 2),
                    "max_wall_seconds": self._budgets.c2_max_wall_seconds,
                },
                ensure_ascii=False,
            ),
            "$feedback_block": state.get("feedback", ""),
        }
        prompt = self._user_template
        for marker, value in replacements.items():
            prompt = prompt.replace(marker, value)
        return prompt


__all__ = ["C2Handler", "C2State"]
