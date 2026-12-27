"""C1 deterministic handler: fixed status template or fixed read-only query steps."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from app.core.clock import ensure_utc
from app.domain.enums import WorkflowStatus
from app.domain.models import BudgetUsage, GeneratedBy, ReportDraft
from app.domain.tooling import ToolCallContext, ToolGatewayPort
from app.orchestration.contracts import HandlerContext, HandlerResult
from app.settings import load_policy_config

_PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_:]*)\}")


class C1Handler:
    def __init__(self, gateway: ToolGatewayPort, *, scenarios: dict[str, Any]) -> None:
        self._gateway = gateway
        self._config = scenarios
        self._scenarios = {str(item["id"]): item for item in scenarios.get("scenarios", []) if "id" in item}

    def supports_scenario(self, scenario_name: str) -> bool:
        scenario = self._scenarios.get(scenario_name)
        return scenario is not None and scenario.get("kind") in {
            "incident_status",
            "fixed_query",
        }

    @classmethod
    def from_context(cls, context: HandlerContext) -> C1Handler:
        config = load_policy_config(context.settings, context.settings.orchestration.c1_scenarios_path)
        return cls(context.gateway, scenarios=config)

    async def handle(self, context: HandlerContext) -> HandlerResult:
        scenario = self._scenarios.get(context.triage.scenario)
        if scenario is None:
            return HandlerResult(
                status=WorkflowStatus.FAILED,
                stop_reason="c1_scenario_not_configured",
                error_code="C1_SCENARIO_NOT_CONFIGURED",
            )
        kind = str(scenario.get("kind", ""))
        if kind not in {"incident_status", "fixed_query"}:
            return HandlerResult(
                status=WorkflowStatus.OUT_OF_SCOPE,
                stop_reason="unsupported_c1_kind",
            )
        now = ensure_utc(context.clock.now())
        values: dict[str, Any] = {
            "tenant_id": context.incident.tenant_id,
            "incident_id": context.incident.id,
            "incident_number": context.incident.incident_number,
            "title": context.incident.title,
            "alert_name": context.alert.alert_name if context.alert else "",
            "service": context.incident.service,
            "environment": context.incident.environment,
            "severity": context.incident.severity,
            "incident_status": context.incident.status.value,
            "alert_state": context.incident.alert_state.value,
            "alert_count": context.incident.alert_count,
            "is_manual": context.incident.is_manual,
            "is_simulated": context.incident.is_simulated,
            "first_seen_at": context.incident.first_seen_at.isoformat(),
            "last_seen_at": context.incident.last_seen_at.isoformat(),
            "run_id": context.run.id,
            "run_kind": context.run.kind.value,
            "run_status": context.run.status.value,
            "generated_at": now.isoformat(),
            "scenario_id": scenario["id"],
            "scenario_kind": kind,
            "latest_report_status": (context.latest_report.status.value if context.latest_report else "none"),
            "latest_report_id": context.latest_report.id if context.latest_report else "",
            "latest_report_conclusion": context.latest_report.conclusion if context.latest_report else "",
        }
        evidence_ids: list[str] = []
        step_ids: dict[str, list[str]] = {}
        step_summaries: list[str] = []
        gaps: list[str] = []
        tool_calls_executed = 0
        rendering = self._config.get("rendering", {})
        budget = context.settings.orchestration.budgets.c1_max_tool_calls

        for step in scenario.get("steps", [])[:budget]:
            step_id = str(step["id"])
            tool = str(step["tool"])
            resolved_arguments = self._resolve(step.get("arguments", {}), values)
            if tool not in context.run.allowed_tools:
                summary = self._render_template(
                    str(rendering.get("step_skipped", "{step_id}: skipped")),
                    {"step_id": step_id, "tool": tool},
                    values,
                )
                step_summaries.append(summary)
                step_ids[step_id] = []
                gaps.append(
                    str(
                        self._config.get("fallback", {}).get("gap_limitation", "{tool_name} unavailable")
                    ).format(tool_name=tool, error_code="tool_not_allowed")
                )
                continue
            tool_calls_executed += 1
            outcome = await self._gateway.execute(
                ToolCallContext(
                    tenant_id=context.incident.tenant_id,
                    incident_id=context.incident.id,
                    run_id=context.run.id,
                    incident_service=context.incident.service,
                    incident_environment=context.incident.environment,
                    actor=context.run.principal,
                    complexity=context.triage.complexity,
                    allowed_tools=context.run.allowed_tools,
                    tool_name=tool,
                    arguments=resolved_arguments,
                    trace_id=context.run.trace_id,
                )
            )
            step_ids[step_id] = list(outcome.evidence_ids)
            evidence_ids.extend(outcome.evidence_ids)
            if outcome.success and outcome.evidence_ids:
                summary = self._render_template(
                    str(rendering.get("step_ok", "{step_id}: {count}")),
                    {"step_id": step_id, "count": len(outcome.evidence_ids)},
                    values,
                )
            elif outcome.success:
                summary = self._render_template(
                    str(rendering.get("step_empty", "{step_id}: empty")),
                    {"step_id": step_id},
                    values,
                )
                gaps.append(f"{tool} 未返回可用证据（empty）")
            else:
                summary = self._render_template(
                    str(rendering.get("step_failed", "{step_id}: {error_code}")),
                    {"step_id": step_id, "error_code": outcome.error_code or "failed"},
                    values,
                )
                gaps.append(f"{tool} 未提供可用证据（{outcome.error_code or 'failed'}）")
            step_summaries.append(summary)

        evidence_ids = list(dict.fromkeys(evidence_ids))
        values["evidence_count"] = len(evidence_ids)
        values["steps_summary"] = str(rendering.get("steps_separator", "; ")).join(step_summaries)
        values["ids:all"] = evidence_ids
        for step_id, ids in step_ids.items():
            values[f"ids:{step_id}"] = ids

        report_template = scenario.get("report", {})
        rendered = self._resolve(report_template, values)
        try:
            draft = ReportDraft.model_validate(rendered)
        except Exception:
            draft = None
        stop_reason = "status_reported" if kind == "incident_status" else "report_submitted"
        generated_by = GeneratedBy(
            model=str(
                self._config.get("generated_by", {}).get("c1_template_model", "deterministic:c1-template")
            ),
            prompt_version=str(scenario.get("version", "phase1-v1")),
        )
        if draft is not None:
            evidence = await context.evidence.get_by_ids(
                context.incident.tenant_id, self._all_referenced(draft, evidence_ids)
            )
            validation = context.validator.validate(
                draft, incident=context.incident, run=context.run, evidence=evidence
            )
            if validation.valid or (
                validation.errors and kind == "incident_status" and not validation.draft.evidence_ids
            ):
                report = context.validator.build_report(
                    validation,
                    incident=context.incident,
                    run=context.run,
                    generated_by=generated_by,
                    extra_limitations=gaps,
                )
                return HandlerResult(
                    status=WorkflowStatus.COMPLETED,
                    report=report,
                    evidence_ids=evidence_ids,
                    stop_reason=stop_reason,
                    usage=BudgetUsage(tool_calls=tool_calls_executed),
                )
        fallback_reason = "tool_unavailable" if gaps or not evidence_ids else "validation_failed"
        fallback_draft, limitations = context.validator.fallback_draft(
            reason=fallback_reason, evidence_ids=evidence_ids, gaps=gaps
        )
        fallback_validation = context.validator.validate(
            fallback_draft,
            incident=context.incident,
            run=context.run,
            evidence=await context.evidence.get_by_ids(context.incident.tenant_id, evidence_ids),
        )
        if not fallback_validation.valid and fallback_validation.draft.evidence_ids:
            # The deterministic fallback must still be publishable if referenced data is bad.
            fallback_draft.evidence_ids = []
            fallback_validation = context.validator.validate(
                fallback_draft, incident=context.incident, run=context.run, evidence=[]
            )
        fallback_validation.limitations = list(
            dict.fromkeys([*fallback_validation.limitations, *limitations])
        )
        report = context.validator.build_report(
            fallback_validation,
            incident=context.incident,
            run=context.run,
            generated_by=GeneratedBy(
                model=str(
                    self._config.get("generated_by", {}).get(
                        "c2_fallback_model", "deterministic:fallback-report"
                    )
                ),
                prompt_version=str(scenario.get("version", "phase1-v1")),
            ),
        )
        return HandlerResult(
            status=WorkflowStatus.EVIDENCE_INSUFFICIENT,
            report=report,
            evidence_ids=evidence_ids,
            stop_reason="tool_unavailable" if gaps else "no_evidence",
            usage=BudgetUsage(tool_calls=tool_calls_executed),
        )

    @staticmethod
    def _all_referenced(draft: ReportDraft, known: list[str]) -> list[str]:
        ids = [*known, *draft.evidence_ids]
        for claim in draft.causal_chain:
            ids.extend(claim.evidence_ids)
        for exclusion in draft.exclusions:
            ids.extend(exclusion.evidence_ids)
        return list(dict.fromkeys(ids))

    @classmethod
    def _resolve(cls, value: Any, values: Mapping[str, Any]) -> Any:
        if isinstance(value, dict):
            return {key: cls._resolve(item, values) for key, item in value.items()}
        if isinstance(value, list):
            return [cls._resolve(item, values) for item in value]
        if isinstance(value, str):
            if value.startswith("{") and value.endswith("}") and value.count("{") == 1:
                key = value[1:-1]
                if key in values:
                    return values[key]
            return _PLACEHOLDER.sub(lambda match: str(values.get(match.group(1), match.group(0))), value)
        return value

    @staticmethod
    def _render_template(template: str, local: Mapping[str, Any], values: Mapping[str, Any]) -> str:
        merged = {**values, **local}
        return _PLACEHOLDER.sub(lambda match: str(merged.get(match.group(1), match.group(0))), template)


__all__ = ["C1Handler"]
