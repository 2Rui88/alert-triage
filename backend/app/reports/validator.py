"""Deterministic hard validation for phase-1 diagnosis reports.

The validator is deliberately independent of model providers and LangGraph. It checks
tenant/incident/run ownership, resource and observation-time consistency, evidence-backed
causal claims, output bounds and dangerous executable text. Simulated or stale evidence can
support a cautious hypothesis, but never a ``confirmed`` report.
"""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any

from app.core.clock import ensure_utc
from app.core.ids import new_id
from app.domain.enums import ReportStatus
from app.domain.models import (
    DiagnosisReport,
    DomainModel,
    Evidence,
    GeneratedBy,
    Incident,
    ReportDraft,
    ReportValidatorInfo,
    WorkflowRun,
)
from app.settings import Settings, load_policy_config


class ReportValidationResult(DomainModel):
    draft: ReportDraft
    errors: list[str] = []
    warnings: list[str] = []
    limitations: list[str] = []

    @property
    def valid(self) -> bool:
        return not self.errors


class ReportValidator:
    def __init__(self, policy: dict[str, Any], *, clock: Any) -> None:
        self.policy = policy
        self._clock = clock
        self.version = str(policy.get("version", "unknown"))
        self._rules = policy.get("evidence_rules", {})
        self._dangerous = [
            (str(item["id"]), re.compile(str(item["regex"]), re.IGNORECASE | re.MULTILINE))
            for item in policy.get("dangerous_text", {}).get("patterns", [])
        ]

    @classmethod
    def from_settings(cls, settings: Settings, *, clock: Any) -> ReportValidator:
        return cls(load_policy_config(settings, settings.orchestration.report_policy_path), clock=clock)

    def validate(
        self,
        draft: ReportDraft,
        *,
        incident: Incident,
        run: WorkflowRun,
        evidence: list[Evidence],
    ) -> ReportValidationResult:
        candidate = draft.model_copy(deep=True)
        errors: list[str] = []
        warnings: list[str] = []
        limitations = list(candidate.limitations)

        rules = self._rules
        self._check_size(candidate, rules, errors)
        referenced = self._referenced_ids(candidate)
        if len(referenced) > int(rules.get("max_evidence_refs", 40)):
            errors.append("报告引用的证据数量超过策略上限")
        by_id = {item.id: item for item in evidence}
        for evidence_id in referenced:
            item = by_id.get(evidence_id)
            if item is None:
                errors.append(f"引用的证据不存在：{evidence_id}")
                continue
            if (
                item.tenant_id != incident.tenant_id
                or item.incident_id != incident.id
                or item.run_id != run.id
            ):
                errors.append(f"证据不属于本租户、本事件、本轮调查：{evidence_id}")
                continue
            if item.service != incident.service or item.environment != incident.environment:
                errors.append(f"证据的服务或环境与事件不匹配：{evidence_id}")
            tolerance = int(rules.get("future_tolerance_seconds", 0))
            if ensure_utc(item.observed_at) > ensure_utc(self._clock.now()) + timedelta(seconds=tolerance):
                errors.append(f"证据观察时间位于未来：{evidence_id}")

        if candidate.status in {ReportStatus.CONFIRMED, ReportStatus.HIGHLY_SUSPECTED}:
            if not referenced:
                errors.append("确认或高度怀疑的结论必须至少引用一条证据")
            if not candidate.causal_chain:
                errors.append("确认或高度怀疑的结论必须包含因果断言")
        if rules.get("require_evidence_for_every_claim", True):
            for index, claim in enumerate(candidate.causal_chain):
                if not claim.evidence_ids:
                    errors.append(f"因果断言 {index + 1} 未引用证据")
        elif (
            not any(item.evidence_ids for item in candidate.causal_chain)
            and candidate.status != ReportStatus.INSUFFICIENT_EVIDENCE
        ):
            errors.append("至少一条因果断言必须引用证据")

        simulated_sources = set(rules.get("simulated_source_systems", ["fixture"]))
        uncertain = [
            item
            for item in by_id.values()
            if item.id in referenced
            and (
                item.source_system in simulated_sources or item.is_simulated or item.is_stale or item.degraded
            )
        ]
        if uncertain:
            warning = "引用了模拟、夹具、过期或降级证据，不能作为已确认的线上事实"
            limitation = str(self.policy.get("limitations", {}).get("simulated_or_stale", warning))
            if limitation not in limitations:
                limitations.append(limitation)
            if candidate.status == ReportStatus.CONFIRMED:
                target = str(rules.get("downgrade_status", "highly_suspected"))
                candidate.status = ReportStatus(target)
                warnings.append("引用了模拟、夹具、过期或降级证据，结论已从已确认降级")

        for text in self._texts(candidate):
            if len(text) > int(rules.get("max_text_chars", 4000)):
                errors.append("报告文本超过策略长度上限")
                break
        for rule_id, pattern in self._dangerous:
            if any(pattern.search(text) for text in self._texts(candidate)):
                feedback = self.policy.get("dangerous_text", {}).get(
                    "feedback", "报告包含禁止的可执行或写操作文本"
                )
                errors.append(f"{feedback}（规则：{rule_id}）")

        return ReportValidationResult(
            draft=candidate,
            errors=list(dict.fromkeys(errors)),
            warnings=list(dict.fromkeys(warnings)),
            limitations=limitations,
        )

    def repair_feedback(self, result: ReportValidationResult) -> str:
        feedback = self.policy.get("feedback", {})
        errors = result.errors[: int(feedback.get("max_repair_errors", 8))]
        text = "\n".join(f"- {error[: int(feedback.get('max_error_chars', 400))]}" for error in errors)
        return text[: int(feedback.get("max_repair_feedback_chars", 1800))]

    def fallback_draft(
        self,
        *,
        reason: str,
        evidence_ids: list[str],
        gaps: list[str] | None = None,
    ) -> tuple[ReportDraft, list[str]]:
        config = self.policy.get("fallback", {})
        labels = config.get("reason_labels", {})
        reason_label = labels.get(reason, labels.get("default", reason))
        summary = str(config.get("summary", "证据不足（{reason}）")).format(
            reason=reason_label, evidence_count=len(evidence_ids)
        )
        limitations = list(config.get("limitations", []))
        reason_limit = str(config.get("reason_limitation", "{reason}")).format(reason=reason_label)
        limitations.append(reason_limit)
        for gap in (gaps or [])[: int(config.get("max_gap_limitations", 5))]:
            limitations.append(str(gap)[:400])
        draft = ReportDraft(
            status=ReportStatus.INSUFFICIENT_EVIDENCE,
            summary=summary,
            conclusion=str(config.get("conclusion", "证据不足，不能确认根因。")),
            causal_chain=[],
            exclusions=[],
            unconfirmed=list(config.get("unconfirmed", [])),
            next_steps=list(config.get("next_steps", [])),
            evidence_ids=list(dict.fromkeys(evidence_ids)),
        )
        # Limitations belong to the persisted report rather than the model draft schema.
        return draft, limitations

    def build_report(
        self,
        result: ReportValidationResult,
        *,
        incident: Incident,
        run: WorkflowRun,
        generated_by: GeneratedBy,
        extra_limitations: list[str] | None = None,
    ) -> DiagnosisReport:
        if not result.valid:
            raise ValueError("Cannot build a report from an invalid draft")
        now = ensure_utc(self._clock.now())
        limitations = list(dict.fromkeys([*result.limitations, *(extra_limitations or [])]))
        draft_fields = result.draft.model_dump()
        draft_fields.pop("limitations", None)
        return DiagnosisReport(
            id=new_id("rpt"),
            tenant_id=incident.tenant_id,
            incident_id=incident.id,
            run_id=run.id,
            **draft_fields,
            limitations=limitations,
            validator=ReportValidatorInfo(version=self.version, warnings=result.warnings),
            generated_by=generated_by,
            created_at=now,
            updated_at=now,
        )

    @staticmethod
    def _referenced_ids(draft: ReportDraft) -> list[str]:
        values = list(draft.evidence_ids)
        for claim in draft.causal_chain:
            values.extend(claim.evidence_ids)
        for exclusion in draft.exclusions:
            values.extend(exclusion.evidence_ids)
        return list(dict.fromkeys(value for value in values if isinstance(value, str) and value))

    @staticmethod
    def _texts(draft: ReportDraft) -> list[str]:
        return [
            draft.summary,
            draft.conclusion,
            *(item.claim for item in draft.causal_chain),
            *(value for item in draft.exclusions for value in (item.candidate, item.reason)),
            *draft.unconfirmed,
            *draft.next_steps,
            *draft.limitations,
        ]

    @staticmethod
    def _check_size(draft: ReportDraft, rules: dict[str, Any], errors: list[str]) -> None:
        checks = (
            (len(draft.causal_chain), "max_causal_claims", "因果断言"),
            (len(draft.exclusions), "max_exclusions", "排除项"),
            (len(draft.unconfirmed), "max_unconfirmed", "未确认项"),
            (len(draft.next_steps), "max_next_steps", "下一步建议"),
            (len(draft.limitations), "max_limitations", "限制说明"),
        )
        for actual, key, label in checks:
            if actual > int(rules.get(key, 20)):
                errors.append(f"{label}数量超过策略上限")


__all__ = ["ReportValidationResult", "ReportValidator"]
