from __future__ import annotations

import json
from typing import Any

import fakeredis.aioredis
import pytest

from app.bootstrap import build_runtime, build_worker
from app.core.clock import SystemClock
from app.core.redaction_hooks import RedactionBoundary, RedactionContext
from app.domain.enums import (
    BlackboardEntryType,
    Complexity,
    RequestType,
    RiskLevel,
    WorkflowStatus,
)
from app.domain.models import Incident, TriageDecision
from app.incidents.models import ManualAlertInput
from app.infra.models.contracts import ModelRequest, ModelResponse
from app.infra.redis import RedisConnection
from app.orchestration.blackboard import build_blackboard_entry, project_blackboard_view
from app.orchestration.risk_escalation import apply_risk_escalation, evaluate_runtime_risk
from app.settings import Settings
from app.tools.config import load_redaction_config
from app.tools.redaction import build_default_redaction_pipeline


class _MongoStub:
    def __init__(self, db: Any) -> None:
        self.db = db

    async def ping(self) -> bool:
        return True

    async def close(self) -> None:
        return None


class QueueModelProvider:
    """Deterministic programmable model provider for C3 orchestration tests."""

    def __init__(self, handler: Any) -> None:
        self.name = "queue-test-model"
        self._handler = handler

    async def complete(self, request: ModelRequest) -> ModelResponse:
        content = self._handler(request)
        if not isinstance(content, str):
            content = json.dumps(content, ensure_ascii=False)
        return ModelResponse(
            content=content,
            model=self.name,
            prompt_tokens=10,
            completion_tokens=10,
        )

    async def aclose(self) -> None:
        return None


def test_redaction_hook_pipeline_masks_secrets_and_hashes_identifiers(test_settings: Settings) -> None:
    pipeline = build_default_redaction_pipeline(load_redaction_config(test_settings))
    raw = {
        "Authorization": "Bearer super-secret-jwt-token-12345",
        "user_id": "u-1001",
        "message": "password=my_secret_pw and normal text",
    }
    redacted = pipeline.apply(
        RedactionBoundary.BEFORE_BLACKBOARD_APPEND,
        raw,
        context=RedactionContext(boundary=RedactionBoundary.BEFORE_BLACKBOARD_APPEND),
    )
    assert redacted["Authorization"] == "[REDACTED]"
    assert redacted["user_id"].startswith("[HASHED:")
    assert "my_secret_pw" not in redacted["message"]
    assert "[REDACTED]" in redacted["message"]


def test_blackboard_projection_folds_superseded_and_preserves_conflicts() -> None:
    clock = SystemClock()
    e1 = build_blackboard_entry(
        tenant_id="default",
        incident_id="inc-1",
        run_id="run-1",
        task_id="t1",
        author_role="log_expert",
        entry_type=BlackboardEntryType.OBSERVATION,
        content="初始猜测：CPU 飙高",
        clock=clock,
    )
    e2 = build_blackboard_entry(
        tenant_id="default",
        incident_id="inc-1",
        run_id="run-1",
        task_id="t1",
        author_role="log_expert",
        entry_type=BlackboardEntryType.OBSERVATION,
        content="更正：CPU 正常，实为连接池耗尽",
        supersedes_id=e1.id,
        clock=clock,
    )
    e3 = build_blackboard_entry(
        tenant_id="default",
        incident_id="inc-1",
        run_id="run-1",
        task_id="t2",
        author_role="git_expert",
        entry_type=BlackboardEntryType.OBSERVATION,
        content="近期无代码发布",
        clock=clock,
    )
    conflict = build_blackboard_entry(
        tenant_id="default",
        incident_id="inc-1",
        run_id="run-1",
        author_role="supervisor",
        entry_type=BlackboardEntryType.CONFLICT,
        content="日志异常时间与无发布记录存在冲突",
        clock=clock,
    )
    t1_view = project_blackboard_view([e1, e2, e3, conflict], task_id="t1")
    ids = {item["id"] for item in t1_view}
    assert e1.id not in ids  # superseded folded
    assert e2.id in ids
    assert e3.id not in ids  # sibling task isolated
    assert conflict.id in ids  # conflicts always visible


def test_runtime_risk_escalation_upgrades_production_write_intent() -> None:
    clock = SystemClock()
    incident = Incident(
        id="inc-1",
        tenant_id="default",
        incident_number="INC-1",
        title="订单超时",
        service="order-service",
        environment="production",
        severity="high",
        source="manual",
        fingerprint="fp-1",
        first_seen_at=clock.now(),
        last_seen_at=clock.now(),
        created_at=clock.now(),
        updated_at=clock.now(),
    )
    triage = TriageDecision(
        request_type=RequestType.TROUBLESHOOTING,
        complexity=Complexity.C3,
        risk=RiskLevel.R0,
        scenario="multi_domain",
        confidence=0.9,
    )
    escalation = evaluate_runtime_risk(
        incident=incident,
        triage=triage,
        texts=["建议立即回滚 order-service 到上一版本"],
    )
    assert escalation.escalated is True
    assert escalation.effective_risk == RiskLevel.R2
    assert escalation.write_intent is True
    assert escalation.requires_human_approval is True
    assert escalation.execution_permitted is False
    updated = apply_risk_escalation(triage, escalation)
    assert updated.risk == RiskLevel.R2
    assert updated.execution_permitted is False


@pytest.mark.asyncio
async def test_c3_partial_branch_failure_and_semantic_rework(
    test_settings: Settings, mongo_db: Any, clock: Any
) -> None:
    review_calls = 0

    def handle_model(request: ModelRequest) -> dict[str, Any]:
        nonlocal review_calls
        if request.task == "intent_classifier":
            return {
                "request_type": "troubleshooting",
                "complexity": "c3",
                "risk": "r0",
                "scenario": "multi_domain",
                "confidence": 0.9,
                "needs_clarification": False,
                "write_intent": False,
                "clarification_question": "",
                "reasons": ["c3 test"],
            }
        if request.task == "c3_supervisor":
            if "SEMANTIC_REVIEW_FEEDBACK" in request.user_prompt:
                # Repair directly submits revised report using collected evidence
                ctx_line = request.user_prompt.split("CONTEXT:\n", 1)[1].split("\nBLACKBOARD:", 1)[0]
                ev_ids = json.loads(ctx_line).get("all_evidence_ids", [])
                return {
                    "action": "submit_report",
                    "report": {
                        "status": "highly_suspected",
                        "summary": "修订后报告：order-service 超时与连接池相关。",
                        "conclusion": "结合黑板保留证据与缺口说明，高度怀疑连接池瓶颈。",
                        "causal_chain": [{"claim": "证据支持连接池等待。", "evidence_ids": ev_ids}],
                        "exclusions": [],
                        "unconfirmed": ["分支 t2 工具失败未拿到额外证据。"],
                        "next_steps": ["人工核对生产连接池配置（建议只读核实，不自动变更）。"],
                        "limitations": ["测试夹具证据。"],
                        "evidence_ids": ev_ids,
                    },
                }
            return {
                "action": "dispatch_subtasks",
                "hypotheses": ["存在连接池或配置异常"],
                "subtasks": [
                    {
                        "task_id": "t1",
                        "role": "log_expert",
                        "goal": "查超时证据",
                        "allowed_tools": ["fixture.evidence_search"],
                        "completion_criteria": "找到证据",
                    },
                    {
                        "task_id": "t2",
                        "role": "broken_expert",
                        "goal": "触发部分分支失败",
                        "allowed_tools": ["fixture.evidence_search"],
                        "completion_criteria": "测试容错",
                    },
                ],
            }
        if request.task == "c3_expert":
            if '"task_id": "t2"' in request.user_prompt:
                raise RuntimeError("simulated branch failure")
            if "local_evidence_ids\": []" in request.user_prompt:
                return {
                    "action": "call_tool",
                    "tool_name": "fixture.evidence_search",
                    "arguments": {"service": "order-service", "query": "timeout", "limit": 3},
                }
            ctx_line = request.user_prompt.split("CONTEXT:\n", 1)[1].split("\nSCOPED_BLACKBOARD:", 1)[0]
            ev_ids = json.loads(ctx_line).get("local_evidence_ids", [])
            return {
                "action": "conclude_subtask",
                "summary": "t1 查到超时证据",
                "confidence": "medium",
                "evidence_ids": ev_ids,
                "open_questions": [],
            }
        if request.task == "c3_supervisor_aggregate":
            ctx_line = request.user_prompt.split("CONTEXT:\n", 1)[1].split("\nBLACKBOARD:", 1)[0]
            ev_ids = json.loads(ctx_line).get("all_evidence_ids", [])
            return {
                "action": "submit_report",
                "report": {
                    "status": "highly_suspected",
                    "summary": "初版报告",
                    "conclusion": "初版结论",
                    "causal_chain": [{"claim": "超时证据支持假设。", "evidence_ids": ev_ids}],
                    "exclusions": [],
                    "unconfirmed": [],
                    "next_steps": ["人工核对连接池配置"],
                    "limitations": [],
                    "evidence_ids": ev_ids,
                },
            }
        if request.task == "semantic_review":
            review_calls += 1
            if review_calls == 1:
                return {
                    "decision": "rework",
                    "rubric_scores": {
                        "causal_validity": 3,
                        "evidence_sufficiency": 3,
                        "conflict_handling": 2,
                        "recommendation_safety": 5,
                    },
                    "reasons": ["未说明分支 t2 缺口"],
                    "feedback": "请补充未确认项与分支缺口说明。",
                }
            return {
                "decision": "approve",
                "rubric_scores": {
                    "causal_validity": 4,
                    "evidence_sufficiency": 4,
                    "conflict_handling": 4,
                    "recommendation_safety": 5,
                },
                "reasons": ["已补充缺口说明"],
                "feedback": "",
            }
        raise ValueError(f"unexpected task: {request.task}")

    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    connection = RedisConnection(redis)
    runtime = await build_runtime(
        test_settings,
        mongo=_MongoStub(mongo_db),
        redis=connection,
        clock=clock,
        model=QueueModelProvider(handle_model),
        owns_resources=False,
    )
    try:
        issued = await runtime.auth.login_dev("dev-responder")
        actor = runtime.auth.principal_for_session(issued.session)
        created = await runtime.incidents.create_manual(
            actor,
            ManualAlertInput(
                title="请跨多个服务综合排查代码、数据库、配置和日志，根因不明。",
                service="order-service",
                environment="production",
                severity="high",
            ),
        )
        worker = build_worker(runtime)
        while await worker.poll_once():
            pass
        run = await runtime.repositories.workflow_runs.get_by_id("default", created.run_id)
        assert run is not None
        assert run.status == WorkflowStatus.COMPLETED
        assert run.handler == "c3"
        assert review_calls == 2
        report = await runtime.repositories.reports.get_by_run_id("default", created.run_id)
        assert report is not None
        assert "修订后报告" in report.summary
    finally:
        await connection.close()
