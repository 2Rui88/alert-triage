from __future__ import annotations

from typing import Any

from app.domain.enums import Complexity, RiskLevel
from app.domain.models import Alert, Incident, TriageDecision, WorkflowRun
from app.infra.models.contracts import ModelPort
from app.settings import Settings, load_policy_config, resolve_config_path
from app.triage.classifier import IntentClassifier
from app.triage.rules import _COMPLEXITY, _RISK, TriageRuleEngine


class TriageService:
    def __init__(self, settings: Settings, *, model: ModelPort) -> None:
        self.settings = settings
        self._rules = TriageRuleEngine(load_policy_config(settings, settings.triage.rules_path))
        prompt_path = resolve_config_path(
            settings, f"{settings.triage.prompts_dir}/{settings.triage.classifier.prompt_file}"
        )
        self._classifier = IntentClassifier(
            model,
            system_prompt=prompt_path.read_text(encoding="utf-8"),
            max_parse_retries=settings.triage.classifier.max_parse_retries,
        )

    async def decide(
        self, *, incident: Incident, run: WorkflowRun, alert: Alert | None = None
    ) -> TriageDecision:
        context = self._context(incident, run, alert)
        base, skip, explicit = self._rules.evaluate(context)
        if skip or not self.settings.triage.classifier.enabled:
            return self._guards(base)
        try:
            output = await self._classifier.classify(context, run_id=run.id)
        except Exception:
            fallback = Complexity(self.settings.triage.classifier.invalid_output_complexity)
            base.complexity = max(base.complexity, fallback, key=_COMPLEXITY.__getitem__)
            base.classifier_degraded = True
            base.reasons.append("分类器不可用或输出非法，已按保守策略处理")
            return self._guards(base)

        base.classifier_used = True
        base.complexity = max(base.complexity, output.complexity, key=_COMPLEXITY.__getitem__)
        base.risk = max(base.risk, output.risk, key=_RISK.__getitem__)
        base.write_intent = base.write_intent or output.write_intent
        if "scenario" not in explicit and output.scenario:
            base.scenario = output.scenario
        if "request_type" not in explicit:
            base.request_type = output.request_type
        base.confidence = min(base.confidence, output.confidence) if base.matched_rules else output.confidence
        base.reasons.extend(output.reasons)
        if output.needs_clarification and base.complexity != Complexity.C1:
            threshold = self.settings.triage.classifier.clarify_below_confidence
            if output.confidence < threshold:
                base.requires_clarification = True
                base.clarification_question = (
                    output.clarification_question or self.settings.orchestration.messages.clarification
                )
        return self._guards(base)

    def _guards(self, decision: TriageDecision) -> TriageDecision:
        if decision.write_intent:
            decision.risk = max(
                decision.risk,
                RiskLevel(str(self._rules.guards.get("write_intent_min_risk", "r1"))),
                key=_RISK.__getitem__,
            )
            decision.requires_human_approval = True
        decision.execution_permitted = False
        return decision

    @staticmethod
    def _context(incident: Incident, run: WorkflowRun, alert: Alert | None) -> dict[str, Any]:
        values = {
            "request_text": run.request_text,
            "alert_name": alert.alert_name if alert else "",
            "title": incident.title,
            "description": incident.description or "",
            "service": incident.service,
            "environment": incident.environment,
            "severity": incident.severity,
            "kind": run.kind.value,
            "labels": alert.labels if alert else {},
        }
        values["all_text"] = "\n".join(
            str(values[key]) for key in ("alert_name", "title", "description", "request_text")
        )
        return values


__all__ = ["TriageService"]
