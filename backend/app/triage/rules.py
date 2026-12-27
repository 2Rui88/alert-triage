"""Generic YAML rule DSL evaluated before the model classifier."""

from __future__ import annotations

import re
from typing import Any

from app.domain.enums import Complexity, RequestType, RiskLevel
from app.domain.models import TriageDecision

_COMPLEXITY = {Complexity.C1: 1, Complexity.C2: 2, Complexity.C3: 3}
_RISK = {RiskLevel.R0: 0, RiskLevel.R1: 1, RiskLevel.R2: 2}


class TriageRuleEngine:
    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config
        self.defaults = config.get("defaults", {})
        self.guards = config.get("guards", {})
        self.rules = config.get("rules", [])

    def evaluate(self, context: dict[str, Any]) -> tuple[TriageDecision, bool, set[str]]:
        matched = [rule for rule in self.rules if self._when(rule.get("when"), context)]
        if not matched:
            decision = TriageDecision(
                request_type=RequestType(self.defaults.get("request_type", "other")),
                complexity=Complexity(self.defaults.get("complexity", "c2")),
                risk=RiskLevel(self.defaults.get("risk", "r0")),
                scenario=str(self.defaults.get("scenario", "default_troubleshooting")),
                confidence=float(self.defaults.get("confidence", 0.35)),
                reasons=[str(self.defaults.get("reason", "未命中显式规则"))],
                matched_rules=[],
            )
            return decision, False, set()

        first = matched[0].get("set", {})
        explicit = {key for rule in matched for key in rule.get("set", {})}
        complexities = [
            Complexity(rule["set"]["complexity"]) for rule in matched if "complexity" in rule.get("set", {})
        ]
        risks = [RiskLevel(rule["set"]["risk"]) for rule in matched if "risk" in rule.get("set", {})]
        complexity = (
            max(complexities, key=_COMPLEXITY.__getitem__)
            if complexities
            else Complexity(self.defaults.get("complexity", "c2"))
        )
        risk = max(risks, key=_RISK.__getitem__) if risks else RiskLevel(self.defaults.get("risk", "r0"))
        write_intent = any(rule.get("set", {}).get("write_intent", False) for rule in matched)
        if write_intent:
            risk = max(
                risk, RiskLevel(str(self.guards.get("write_intent_min_risk", "r1"))), key=_RISK.__getitem__
            )
            minimum_complexity = Complexity(str(self.guards.get("write_intent_min_complexity", "c2")))
            complexity = max(complexity, minimum_complexity, key=_COMPLEXITY.__getitem__)
        decision = TriageDecision(
            request_type=RequestType(first.get("request_type", self.defaults.get("request_type", "other"))),
            complexity=complexity,
            risk=risk,
            scenario=str(first.get("scenario", self.defaults.get("scenario", "default_troubleshooting"))),
            confidence=max(float(rule.get("set", {}).get("confidence", 0)) for rule in matched),
            reasons=[str(rule.get("description", rule.get("id"))) for rule in matched],
            matched_rules=[str(rule.get("id")) for rule in matched],
            requires_clarification=any(
                rule.get("set", {}).get("requires_clarification", False) for rule in matched
            ),
            requires_human_approval=write_intent
            or any(rule.get("set", {}).get("requires_human_approval", False) for rule in matched),
            write_intent=write_intent,
            execution_permitted=False,
        )
        skip = any(rule.get("set", {}).get("skip_classifier", False) for rule in matched)
        return decision, skip, explicit

    def _when(self, expression: Any, context: dict[str, Any]) -> bool:
        if not isinstance(expression, dict):
            return False
        if "all" in expression:
            return all(self._when(item, context) for item in expression["all"])
        if "any" in expression:
            return any(self._when(item, context) for item in expression["any"])
        if "not" in expression:
            return not self._when(expression["not"], context)
        field = str(expression.get("field", ""))
        value = self._field(field, context)
        op = str(expression.get("op", "equals"))
        expected = expression.get("value")
        values = expression.get("values", [expected] if expected is not None else [])
        if op == "exists":
            return bool(value is not None and value != "") is bool(expected if expected is not None else True)
        if op == "is_empty":
            return not value
        if op == "equals":
            return str(value).lower() == str(expected).lower()
        if op == "in":
            return str(value).lower() in {str(item).lower() for item in values}
        text = "" if value is None else str(value)
        lowered = text.lower()
        if op == "contains_any":
            return any(str(item).lower() in lowered for item in values)
        if op == "contains_all":
            return all(str(item).lower() in lowered for item in values)
        if op in {"regex_any", "regex_all", "matches_at_least"}:
            flags = re.IGNORECASE | re.MULTILINE
            matches = [bool(re.search(str(pattern), text, flags)) for pattern in values]
            if op == "regex_any":
                return any(matches)
            if op == "regex_all":
                return all(matches)
            return sum(matches) >= int(expression.get("min_matches", 1))
        return False

    @staticmethod
    def _field(field: str, context: dict[str, Any]) -> Any:
        if field.startswith("labels."):
            return context.get("labels", {}).get(field.split(".", 1)[1])
        return context.get(field)


__all__ = ["TriageRuleEngine"]
