"""Hard report validation and deterministic triage boundary tests."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from app.domain.enums import (
    ActorType,
    Complexity,
    EvidenceClassification,
    ReportStatus,
    RiskLevel,
    WorkflowKind,
)
from app.domain.models import (
    Claim,
    Evidence,
    Incident,
    PrincipalSnapshot,
    ReportDraft,
    WorkflowRun,
)
from app.infra.models.contracts import ModelResponse
from app.infra.models.scripted import ScriptedModelProvider
from app.reports.validator import ReportValidator
from app.settings import Settings
from app.triage.service import TriageService

NOW = datetime(2026, 12, 19, 10, 0, tzinfo=UTC)


def _incident() -> Incident:
    stamp = NOW
    return Incident(
        id="inc_1",
        tenant_id="default",
        incident_number="INC-TEST-1",
        title="payment latency",
        description="payment timeout",
        service="payment-service",
        environment="development",
        severity="high",
        source="manual",
        fingerprint="f",
        first_seen_at=stamp,
        last_seen_at=stamp,
        created_at=stamp,
        updated_at=stamp,
    )


def _run(text: str, tenant_id: str = "default", run_id: str = "run_1") -> WorkflowRun:
    principal = PrincipalSnapshot(
        actor_type=ActorType.USER,
        actor_id="u1",
        tenant_id=tenant_id,
        roles=["responder"],
        permissions=["incidents:ask"],
    )
    return WorkflowRun(
        id=run_id,
        tenant_id=tenant_id,
        incident_id="inc_1",
        kind=WorkflowKind.FOLLOW_UP,
        request_text=text,
        dedupe_key=f"test:{run_id}",
        principal=principal,
        trace_id="trace_1",
        created_at=NOW,
        updated_at=NOW,
    )


def _evidence(**updates: Any) -> Evidence:
    fields: dict[str, Any] = {
        "id": "ev_1",
        "tenant_id": "default",
        "incident_id": "inc_1",
        "run_id": "run_1",
        "tool_invocation_id": "tinv_1",
        "source_system": "logs",
        "tool_name": "logs.search",
        "tool_version": "1.0.0",
        "service": "payment-service",
        "environment": "development",
        "resource": "logs:payment-service",
        "resource_version": "v1",
        "query": {"query": "timeout"},
        "observed_at": NOW,
        "excerpt": "connection pool timeout",
        "content": "connection pool timeout",
        "content_hash": "abc",
        "classification": EvidenceClassification.INTERNAL,
        "created_at": NOW,
        "updated_at": NOW,
    }
    fields.update(updates)
    return Evidence(**fields)


def _draft(**updates: Any) -> ReportDraft:
    fields: dict[str, Any] = {
        "status": ReportStatus.CONFIRMED,
        "summary": "payment-service 连接池超时",
        "conclusion": "证据表明连接池等待导致超时。",
        "causal_chain": [Claim(claim="连接池等待与超时同时出现", evidence_ids=["ev_1"])],
        "evidence_ids": ["ev_1"],
    }
    fields.update(updates)
    return ReportDraft(**fields)


def test_report_validator_checks_ownership_time_claims_and_downgrade(
    test_settings: Settings, clock: Any
) -> None:
    validator = ReportValidator.from_settings(test_settings, clock=clock)
    incident, run, evidence = _incident(), _run("timeout"), _evidence()
    valid = validator.validate(_draft(), incident=incident, run=run, evidence=[evidence])
    assert valid.valid and valid.draft.status == ReportStatus.CONFIRMED
    assert (
        validator.build_report(
            valid,
            incident=incident,
            run=run,
            generated_by={"model": "test", "prompt_version": "v1"},  # type: ignore[arg-type]
        ).status
        == ReportStatus.CONFIRMED
    )

    simulated = validator.validate(
        _draft(), incident=incident, run=run, evidence=[_evidence(is_simulated=True)]
    )
    assert simulated.valid
    assert simulated.draft.status == ReportStatus.HIGHLY_SUSPECTED
    assert simulated.warnings and simulated.limitations

    missing = validator.validate(
        _draft(evidence_ids=["ev_missing"], causal_chain=[Claim(claim="x", evidence_ids=["ev_missing"])]),
        incident=incident,
        run=run,
        evidence=[evidence],
    )
    assert not missing.valid and any("不存在" in item for item in missing.errors)

    wrong_run = validator.validate(
        _draft(), incident=incident, run=run, evidence=[_evidence(run_id="run_other")]
    )
    assert not wrong_run.valid

    future = validator.validate(
        _draft(),
        incident=incident,
        run=run,
        evidence=[_evidence(observed_at=datetime(2026, 12, 19, 10, 1, tzinfo=UTC))],
    )
    assert not future.valid

    mismatch = validator.validate(
        _draft(), incident=incident, run=run, evidence=[_evidence(service="order-service")]
    )
    assert not mismatch.valid

    unsafe = validator.validate(
        _draft(next_steps=["请先执行 rm -rf /var/lib/alert-triage"]),
        incident=incident,
        run=run,
        evidence=[evidence],
    )
    assert not unsafe.valid and any("禁止" in item for item in unsafe.errors)

    unsupported = validator.validate(
        _draft(causal_chain=[Claim(claim="没有引用的断言", evidence_ids=[])]),
        incident=incident,
        run=run,
        evidence=[evidence],
    )
    assert not unsupported.valid

    fallback, limitations = validator.fallback_draft(reason="budget_exhausted", evidence_ids=["ev_1"])
    assert fallback.status == ReportStatus.INSUFFICIENT_EVIDENCE
    assert fallback.causal_chain == [] and limitations


@pytest.mark.asyncio
async def test_rules_precede_classifier_and_write_intent_never_grants_execution(
    test_settings: Settings,
) -> None:
    service = TriageService(test_settings, model=ScriptedModelProvider(test_settings))
    incident = _incident()
    high = await service.decide(incident=incident, run=_run("请立刻把生产全部重启并删除数据库"))
    assert high.risk == RiskLevel.R2
    assert high.write_intent is True
    assert high.execution_permitted is False
    assert high.matched_rules
    assert high.classifier_used is False

    status = await service.decide(incident=incident, run=_run("当前状态如何？"))
    assert status.complexity == Complexity.C1
    assert status.scenario == "incident_status"
    assert status.execution_permitted is False
    assert status.classifier_used is False

    cross = await service.decide(
        incident=incident, run=_run("请跨多个服务综合排查代码、数据库、配置和日志，根因不明")
    )
    assert cross.complexity == Complexity.C3
    assert cross.execution_permitted is False

    clarify = await service.decide(incident=incident, run=_run("需要澄清示例：看看这个"))
    assert clarify.requires_clarification is True
    assert clarify.clarification_question


class _Model:
    name = "fake"

    def __init__(self, content: str | None = None, *, fail: bool = False) -> None:
        self.content = content
        self.fail = fail

    async def complete(self, request: Any) -> ModelResponse:
        if self.fail:
            raise RuntimeError("provider down")
        assert self.content is not None
        return ModelResponse(content=self.content, model="fake")


@pytest.mark.asyncio
async def test_classifier_can_only_escalate_and_invalid_output_is_conservative(
    test_settings: Settings,
) -> None:
    lower = _Model(
        '{"request_type":"status_query","complexity":"c1","risk":"r0",'
        '"scenario":"invented","confidence":0.99,"needs_clarification":false,'
        '"write_intent":false,"clarification_question":"","reasons":["x"]}'
    )
    service = TriageService(test_settings, model=lower)
    decision = await service.decide(incident=_incident(), run=_run("分析支付超时原因"))
    assert decision.complexity == Complexity.C2  # default lower bound cannot be lowered
    # With no explicit rule scenario the classifier may add a descriptive label.
    assert decision.scenario == "invented"
    assert decision.execution_permitted is False

    invalid = TriageService(test_settings, model=_Model(fail=True))
    fallback = await invalid.decide(incident=_incident(), run=_run("分析支付超时原因"))
    assert fallback.complexity == Complexity.C2
    assert fallback.classifier_degraded is True
    assert fallback.execution_permitted is False
