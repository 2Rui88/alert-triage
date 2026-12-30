"""Phase-1 closed-loop tests with the deterministic model and fixture data source."""

from __future__ import annotations

import json
from typing import Any

import fakeredis.aioredis
import pytest

from app.bootstrap import build_runtime, build_worker
from app.core.errors import ModelUnavailableError
from app.domain.enums import IncidentStatus, ReportStatus, WorkflowStatus
from app.domain.tooling import ToolCallContext
from app.incidents.models import ManualAlertInput
from app.infra.models.contracts import ModelResponse
from app.infra.redis import RedisConnection
from app.settings import Settings


class _MongoStub:
    def __init__(self, db: Any) -> None:
        self.db = db

    async def ping(self) -> bool:
        return True

    async def close(self) -> None:
        return None


@pytest.fixture
async def runtime(test_settings: Settings, mongo_db: Any, clock: Any):
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    connection = RedisConnection(redis)
    runtime = await build_runtime(
        test_settings,
        mongo=_MongoStub(mongo_db),
        redis=connection,
        clock=clock,
        owns_resources=False,
    )
    yield runtime
    await connection.close()


async def _manual(runtime: Any, title: str) -> tuple[str, str]:
    issued = await runtime.auth.login_dev("dev-responder")
    actor = runtime.auth.principal_for_session(issued.session)
    result = await runtime.incidents.create_manual(
        actor,
        ManualAlertInput(
            title=title,
            service="payment-service",
            environment="development",
            severity="high",
            description="支付接口延迟升高，出现连接池等待。",
        ),
    )
    assert result.incident_id and result.run_id
    return result.incident_id, result.run_id


@pytest.mark.asyncio
async def test_manual_alert_to_report_evidence_notification_and_feedback(runtime: Any) -> None:
    incident_id, run_id = await _manual(runtime, "支付接口延迟升高（端到端）")
    worker = build_worker(runtime)
    assert await worker.poll_once() is True

    issued = await runtime.auth.login_dev("dev-responder")
    actor = runtime.auth.principal_for_session(issued.session)
    detail = await runtime.incidents.get_incident_detail(actor, incident_id)
    assert detail.incident.status == IncidentStatus.REPORT_READY
    assert detail.latest_run is not None
    assert detail.latest_run.id == run_id
    assert detail.latest_run.status == WorkflowStatus.COMPLETED
    assert detail.latest_run.handler == "c2"
    assert detail.latest_run.triage is not None
    assert detail.latest_run.triage.execution_permitted is False
    assert detail.report is not None
    assert detail.report.status == ReportStatus.HIGHLY_SUSPECTED
    assert detail.report.generated_by.model != ""

    evidence = await runtime.incidents.get_report_evidence(actor, incident_id, detail.report)
    assert len(evidence) >= 2, (detail.latest_run.usage, detail.report.evidence_ids)
    assert all(item.is_simulated for item in evidence)
    assert all(item.source_system == "fixture" for item in evidence)
    assert all(item.run_id == run_id for item in evidence)
    reopened = await runtime.incidents.get_evidence(actor, incident_id, evidence[0].id)
    assert reopened.content and reopened.content_hash

    notifications, unread = await runtime.notifications.list_notifications(actor, limit=20)
    assert unread == 1
    assert notifications[0].incident_id == incident_id
    assert notifications[0].summary
    await runtime.notifications.mark_read(actor, notifications[0].id)
    _, unread_after = await runtime.notifications.list_notifications(actor, limit=20)
    assert unread_after == 0

    feedback = await runtime.incidents.submit_feedback(
        actor,
        incident_id,
        report_id=detail.report.id,
        conclusion_correct="yes",  # type: ignore[arg-type]
        evidence_useful="yes",  # type: ignore[arg-type]
        comment="证据可点击，结论标注为高度怀疑。",
    )
    assert feedback.id.startswith("fb_")
    timeline = await runtime.incidents.get_timeline(actor, incident_id)
    assert any(item.action == "report.published" for item in timeline)
    assert any(item.action == "run.finished" for item in timeline)
    assert any(item.action == "feedback.submitted" for item in timeline)


@pytest.mark.asyncio
async def test_c2_budget_is_durable_and_cache_reuse_creates_new_run_evidence(runtime: Any) -> None:
    incident_id, run_id = await _manual(runtime, "支付连接池重复排查")
    worker = build_worker(runtime)
    assert await worker.poll_once() is True
    runs = await runtime.repositories.workflow_runs.list_by_incident("default", incident_id)
    run = next(item for item in runs if item.id == run_id)
    assert run.usage.tool_calls == 2
    assert run.usage.model_calls == 3
    assert run.report_id

    issued = await runtime.auth.login_dev("dev-responder")
    actor = runtime.auth.principal_for_session(issued.session)
    follow = await runtime.incidents.ask_question(actor, incident_id, "请调查这个服务的延迟原因")
    assert await worker.poll_once() is True
    follow_run = await runtime.repositories.workflow_runs.get_by_id("default", follow.run_id)
    assert follow_run is not None and follow_run.status == WorkflowStatus.COMPLETED
    evidence = await runtime.repositories.evidence.list_by_run("default", follow.run_id)
    assert len(evidence) == 2
    assert all(item.is_cached for item in evidence)
    assert all(item.id not in (run.report_id or "") for item in evidence)


@pytest.mark.asyncio
async def test_status_query_is_c1_without_model_or_tools(runtime: Any) -> None:
    incident_id, _run_id = await _manual(runtime, "支付连接池状态查询")
    issued = await runtime.auth.login_dev("dev-responder")
    actor = runtime.auth.principal_for_session(issued.session)
    question = await runtime.incidents.ask_question(actor, incident_id, "当前状态如何？")
    worker = build_worker(runtime)
    # The older initial run finishes first and must not overwrite the newer queued follow-up.
    assert await worker.poll_once() is True
    while_queued = await runtime.incidents.get_incident_detail(actor, incident_id)
    assert while_queued.incident.latest_run_id == question.run_id
    assert while_queued.incident.status == IncidentStatus.INVESTIGATING
    while await worker.poll_once():
        pass
    run = await runtime.repositories.workflow_runs.get_by_id("default", question.run_id)
    assert run is not None
    assert run.status == WorkflowStatus.COMPLETED
    assert run.handler == "c1"
    assert run.complexity is not None and run.complexity.value == "c1"
    assert run.usage.model_calls == 0 and run.usage.tool_calls == 0
    report = await runtime.repositories.reports.get_by_run_id("default", question.run_id)
    assert report is not None
    assert report.status == ReportStatus.INSUFFICIENT_EVIDENCE
    assert report.evidence_ids == []
    assert report.generated_by.model == "deterministic:c1-template"


@pytest.mark.asyncio
async def test_c3_collaborative_investigation_completes_with_blackboard_and_report(runtime: Any) -> None:
    incident_id, _ = await _manual(runtime, "跨域问题")
    issued = await runtime.auth.login_dev("dev-responder")
    actor = runtime.auth.principal_for_session(issued.session)
    question = await runtime.incidents.ask_question(
        actor, incident_id, "请跨多个服务综合排查代码、数据库、配置和日志，根因不明。"
    )
    worker = build_worker(runtime)
    while await worker.poll_once():
        pass
    run = await runtime.repositories.workflow_runs.get_by_id("default", question.run_id)
    assert run is not None and run.status == WorkflowStatus.COMPLETED
    assert run.handler == "c3"
    assert run.stop_reason == "report_submitted"
    assert run.usage.tool_calls >= 2
    assert run.usage.model_calls >= 4
    blackboard = await runtime.repositories.blackboard.list_by_run("default", question.run_id)
    assert len(blackboard) >= 3
    report = await runtime.repositories.reports.get_by_run_id("default", question.run_id)
    assert report is not None
    assert report.status == ReportStatus.HIGHLY_SUSPECTED


@pytest.mark.asyncio
async def test_tool_gateway_denies_resource_mismatch_and_reuses_scoped_cache(runtime: Any) -> None:
    incident_id, run_id = await _manual(runtime, "工具网关检查")
    issued = await runtime.auth.login_dev("dev-responder")
    actor = runtime.auth.principal_for_session(issued.session)
    run = await runtime.repositories.workflow_runs.get_by_id("default", run_id)
    assert run is not None
    allowed = runtime.gateway.allowed_tool_names(run.complexity or "c2")  # type: ignore[arg-type]
    context = ToolCallContext(
        tenant_id="default",
        incident_id=incident_id,
        run_id=run_id,
        incident_service="payment-service",
        incident_environment="development",
        actor=actor,
        complexity="c2",  # type: ignore[arg-type]
        allowed_tools=allowed,
        tool_name="fixture.evidence_search",
        arguments={"service": "order-service", "query": "timeout"},
    )
    denied = await runtime.gateway.execute(context)
    assert not denied.success
    assert denied.status.value == "invalid_arguments"
    assert denied.evidence_ids == []

    valid = context.model_copy(update={"arguments": {"service": "payment-service", "query": "timeout error"}})
    first = await runtime.gateway.execute(valid)
    second = await runtime.gateway.execute(valid)
    assert first.success and second.success
    assert first.evidence_ids != second.evidence_ids
    assert first.cached is False and second.cached is True
    invocations = await runtime.repositories.tool_invocations.list_by_run("default", run_id)
    assert any(item.status.value == "invalid_arguments" for item in invocations)
    assert any(item.status.value == "cached" for item in invocations)


class _FailOnceModel:
    name = "flaky-persistent-test-model"

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.c2_calls = 0
        self.failed = False

    async def complete(self, request: Any) -> Any:
        if request.task == "c2_investigation":
            self.c2_calls += 1
            if self.c2_calls == 2 and not self.failed:
                self.failed = True
                raise ModelUnavailableError("deliberate transient model outage")
        return await self.inner.complete(request)

    async def aclose(self) -> None:
        close = getattr(self.inner, "aclose", None)
        if close is not None:
            await close()


@pytest.mark.asyncio
async def test_worker_retry_resumes_checkpoint_without_repeating_first_tool(runtime: Any, clock: Any) -> None:
    incident_id, run_id = await _manual(runtime, "模型短暂不可用的恢复测试")
    flaky = _FailOnceModel(runtime.model)
    runtime.model = flaky
    worker = build_worker(runtime)
    assert await worker.poll_once() is True

    first = await runtime.repositories.workflow_runs.get_by_id("default", run_id)
    assert first is not None
    assert first.status == WorkflowStatus.QUEUED
    assert first.attempt == 1
    assert first.error_code == "WORKFLOW_TRANSIENT_ERROR"
    assert len(await runtime.repositories.evidence.list_by_run("default", run_id)) == 1
    assert await runtime.repositories.reports.get_by_run_id("default", run_id) is None

    clock.advance(6)
    retry_worker = build_worker(runtime)
    assert await retry_worker.poll_once() is True
    final = await runtime.repositories.workflow_runs.get_by_id("default", run_id)
    assert final is not None
    assert final.status == WorkflowStatus.COMPLETED
    assert final.attempt == 2
    assert final.error_code is None
    assert final.report_id
    # One failed provider call plus three successful calls; the first tool was not repeated.
    assert flaky.c2_calls == 4
    assert final.usage.model_calls == 3
    evidence = await runtime.repositories.evidence.list_by_run("default", run_id)
    assert len(evidence) == 2
    detail = await runtime.incidents.get_incident_detail(
        runtime.auth.principal_for_session((await runtime.auth.login_dev("dev-responder")).session),
        incident_id,
    )
    assert detail.report is not None
    assert detail.report.run_id == run_id


@pytest.mark.asyncio
async def test_c1_fixed_query_uses_deterministic_steps_and_degrades_fixture_claim(
    runtime: Any,
) -> None:
    issued = await runtime.auth.login_dev("dev-responder")
    actor = runtime.auth.principal_for_session(issued.session)
    created = await runtime.incidents.create_manual(
        actor,
        ManualAlertInput(
            title="支付服务数据库连接池耗尽",
            alert_name="payment-service-db-pool-exhausted",
            service="payment-service",
            environment="development",
            severity="critical",
        ),
    )
    assert created.run_id and created.incident_id
    worker = build_worker(runtime)
    assert await worker.poll_once() is True
    run = await runtime.repositories.workflow_runs.get_by_id("default", created.run_id)
    assert run is not None
    assert run.handler == "c1"
    assert run.complexity is not None and run.complexity.value == "c1"
    assert run.triage is not None and run.triage.scenario == "payment_db_pool_fixed"
    assert run.triage.execution_permitted is False
    assert run.usage.model_calls == 0
    assert run.usage.tool_calls == 2
    assert run.evidence_ids
    report = await runtime.repositories.reports.get_by_run_id("default", created.run_id)
    assert report is not None
    assert report.generated_by.model == "deterministic:c1-template"
    assert report.status == ReportStatus.HIGHLY_SUSPECTED
    assert any("夹具" in item or "simulated" in item for item in report.limitations), report.limitations


class _DecisionModel:
    name = "decision-sequence-test-model"

    def __init__(self, decisions: list[Any]) -> None:
        self.decisions = decisions
        self.c2_call = 0

    async def complete(self, request: Any) -> ModelResponse:
        if request.task == "intent_classifier":
            return ModelResponse(
                content=json.dumps(
                    {
                        "request_type": "troubleshooting",
                        "complexity": "c2",
                        "risk": "r0",
                        "scenario": "",
                        "confidence": 0.9,
                        "needs_clarification": False,
                        "write_intent": False,
                        "clarification_question": "",
                        "reasons": ["test"],
                    }
                ),
                model=self.name,
            )
        value = self.decisions[min(self.c2_call, len(self.decisions) - 1)]
        self.c2_call += 1
        if isinstance(value, str):
            content = value
        elif callable(value):
            content = json.dumps(value(dict(request.metadata)), ensure_ascii=False)
        else:
            content = json.dumps(value, ensure_ascii=False)
        return ModelResponse(content=content, model=self.name)


@pytest.mark.asyncio
async def test_c2_fabricated_citation_gets_bounded_repair_and_then_downgrades(
    runtime: Any,
) -> None:
    def callback(meta: dict[str, Any]) -> dict[str, Any]:
        return {
            "action": "submit_report",
            "report": {
                "status": "confirmed",
                "summary": "支付超时",
                "conclusion": "真实证据支持高度怀疑，而非确认。",
                "causal_chain": [
                    {"claim": "超时与连接池有关", "evidence_ids": list(meta["all_evidence_ids"])}
                ],
                "exclusions": [],
                "unconfirmed": [],
                "next_steps": ["请人工复核真实线上日志。"],
                "limitations": [],
                "evidence_ids": list(meta["all_evidence_ids"]),
            },
        }

    model = _DecisionModel(
        [
            {
                "action": "call_tool",
                "tool_name": "fixture.evidence_search",
                "arguments": {"service": "payment-service", "query": "timeout"},
            },
            {
                "action": "submit_report",
                "report": {
                    "status": "confirmed",
                    "summary": "伪造引用",
                    "conclusion": "引用了不存在的证据。",
                    "causal_chain": [{"claim": "无依据断言", "evidence_ids": ["ev_fabricated"]}],
                    "exclusions": [],
                    "unconfirmed": [],
                    "next_steps": [],
                    "limitations": [],
                    "evidence_ids": ["ev_fabricated"],
                },
            },
            callback,
        ]
    )
    runtime.model = model
    incident_id, run_id = await _manual(runtime, "验证伪造引用修复与模拟证据降级")
    worker = build_worker(runtime)
    assert await worker.poll_once() is True
    run = await runtime.repositories.workflow_runs.get_by_id("default", run_id)
    assert run is not None and run.status == WorkflowStatus.COMPLETED
    assert run.stop_reason == "report_submitted"
    assert run.usage.model_calls == 3
    assert run.usage.tool_calls == 1
    report = await runtime.repositories.reports.get_by_run_id("default", run_id)
    assert report is not None
    assert report.status == ReportStatus.HIGHLY_SUSPECTED
    assert report.validator.warnings
    assert report.generated_by.model == model.name
    assert "ev_fabricated" not in report.evidence_ids
    assert report.evidence_ids == run.evidence_ids
    assert any("simulated" in item or "夹具" in item for item in report.limitations)


@pytest.mark.asyncio
async def test_c2_repeated_invalid_model_output_stops_in_deterministic_fallback(
    runtime: Any,
) -> None:
    model = _DecisionModel(["not-json", "still not json", '{"action":"unknown"}', "unused"])
    runtime.model = model
    incident_id, run_id = await _manual(runtime, "验证非法模型输出有限重试兜底")
    worker = build_worker(runtime)
    assert await worker.poll_once() is True
    run = await runtime.repositories.workflow_runs.get_by_id("default", run_id)
    assert run is not None
    assert run.status == WorkflowStatus.EVIDENCE_INSUFFICIENT
    assert run.stop_reason == "model_output_invalid"
    assert run.usage.model_calls == 3
    report = await runtime.repositories.reports.get_by_run_id("default", run_id)
    assert report is not None
    assert report.status == ReportStatus.INSUFFICIENT_EVIDENCE
    assert report.generated_by.model == "deterministic:fallback-report"
    assert report.conclusion.startswith("证据不足")
    detail = await runtime.incidents.get_incident_detail(
        runtime.auth.principal_for_session((await runtime.auth.login_dev("dev-responder")).session),
        incident_id,
    )
    assert detail.incident.status == IncidentStatus.EVIDENCE_INSUFFICIENT


@pytest.mark.asyncio
async def test_c2_tool_budget_stops_with_honest_report(runtime: Any) -> None:
    model = _DecisionModel(
        [
            {
                "action": "call_tool",
                "tool_name": "fixture.evidence_search",
                "arguments": {"service": "payment-service", "query": "timeout"},
            }
        ]
    )
    runtime.model = model
    incident_id, run_id = await _manual(runtime, "验证工具调用预算到顶")
    worker = build_worker(runtime)
    assert await worker.poll_once() is True
    run = await runtime.repositories.workflow_runs.get_by_id("default", run_id)
    assert run is not None
    assert run.status == WorkflowStatus.EVIDENCE_INSUFFICIENT
    assert run.stop_reason == "budget_exhausted"
    assert run.usage.tool_calls == 6
    assert run.usage.model_calls == 7
    report = await runtime.repositories.reports.get_by_run_id("default", run_id)
    assert report is not None and report.status == ReportStatus.INSUFFICIENT_EVIDENCE
    assert any("budget_exhausted" in item or "预算" in item for item in report.limitations)
