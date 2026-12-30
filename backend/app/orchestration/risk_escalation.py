"""Runtime risk escalation and policy re-evaluation during investigation.

Even when initial triage classifies a run as R0/read-only, runtime findings (e.g.
discovered production blast radius, destructive/write recommendations, or explicit
change intent) must escalate the effective risk level and enforce read-only bounds.
Old low-risk assumptions may never override a newly discovered higher risk.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.domain.enums import RiskLevel
from app.domain.models import Incident, TriageDecision

_RISK_ORDER: dict[RiskLevel, int] = {
    RiskLevel.R0: 0,
    RiskLevel.R1: 1,
    RiskLevel.R2: 2,
}

_HIGH_RISK_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "r2_broad_or_destructive",
        re.compile(
            r"(全量|所有节点|全部实例|删库|清库|drop\s+table|truncate|rm\s+-rf|强制切换主库|生产大范围)",
            re.IGNORECASE,
        ),
    ),
    (
        "r1_write_or_restart",
        re.compile(
            r"(回滚|重启|restart|rollback|扩容|缩容|修改配置|下线|摘流|切流|执行变更)",
            re.IGNORECASE,
        ),
    ),
)


@dataclass(frozen=True, slots=True)
class RiskEscalationResult:
    escalated: bool
    effective_risk: RiskLevel
    write_intent: bool
    requires_human_approval: bool
    execution_permitted: bool
    reasons: list[str] = field(default_factory=list)


def evaluate_runtime_risk(
    *,
    incident: Incident,
    triage: TriageDecision,
    texts: list[str],
    extra_signals: dict[str, Any] | None = None,
) -> RiskEscalationResult:
    """Re-evaluate risk using current triage, incident environment, and runtime findings."""
    effective_risk = triage.risk
    write_intent = triage.write_intent
    reasons: list[str] = []

    combined = "\n".join(item for item in texts if item)
    for rule_id, pattern in _HIGH_RISK_PATTERNS:
        if pattern.search(combined):
            if rule_id == "r2_broad_or_destructive":
                candidate = RiskLevel.R2
                reasons.append("运行中发现高影响/破坏性变更信号，风险升级为 R2")
            else:
                candidate = RiskLevel.R2 if incident.environment == "production" else RiskLevel.R1
                reasons.append(
                    f"运行中发现写操作/变更需求（环境：{incident.environment}），"
                    f"风险升级为 {candidate.value.upper()}"
                )
            if _RISK_ORDER[candidate] > _RISK_ORDER[effective_risk]:
                effective_risk = candidate
            write_intent = True

    if extra_signals:
        if extra_signals.get("broad_impact") and _RISK_ORDER[RiskLevel.R2] > _RISK_ORDER[effective_risk]:
            effective_risk = RiskLevel.R2
            reasons.append("运行中发现影响面扩大，风险升级为 R2")
        if extra_signals.get("write_intent") and not write_intent:
            write_intent = True
            candidate = RiskLevel.R2 if incident.environment == "production" else RiskLevel.R1
            if _RISK_ORDER[candidate] > _RISK_ORDER[effective_risk]:
                effective_risk = candidate
            reasons.append("运行中识别到写操作意图，禁止自动执行")

    escalated = (
        _RISK_ORDER[effective_risk] > _RISK_ORDER[triage.risk]
        or (write_intent and not triage.write_intent)
    )
    requires_human_approval = triage.requires_human_approval or write_intent or effective_risk != RiskLevel.R0
    return RiskEscalationResult(
        escalated=escalated,
        effective_risk=effective_risk,
        write_intent=write_intent,
        requires_human_approval=requires_human_approval,
        execution_permitted=False,
        reasons=list(dict.fromkeys(reasons)),
    )


def apply_risk_escalation(triage: TriageDecision, escalation: RiskEscalationResult) -> TriageDecision:
    if not escalation.escalated:
        return triage
    return triage.model_copy(
        update={
            "risk": escalation.effective_risk,
            "write_intent": escalation.write_intent,
            "requires_human_approval": escalation.requires_human_approval,
            "execution_permitted": False,
            "reasons": list(dict.fromkeys([*triage.reasons, *escalation.reasons])),
        }
    )


__all__ = [
    "RiskEscalationResult",
    "apply_risk_escalation",
    "evaluate_runtime_risk",
]
