"""Enforced read-only tool invocation pipeline and evidence creation."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import UTC, datetime
from typing import Any

import jsonschema

from app.core.clock import Clock, SystemClock, ensure_utc
from app.core.hashing import sha256_json, sha256_text
from app.core.ids import new_id
from app.core.redaction_hooks import RedactionBoundary, RedactionContext, RedactionHookPipeline
from app.domain.access import service_in_scope
from app.domain.enums import ActorType, Complexity, ToolInvocationStatus
from app.domain.models import (
    AuditLog,
    Evidence,
    EvidenceReference,
    ToolInvocation,
)
from app.domain.ports import (
    AuditRepository,
    CachePort,
    EvidenceRepository,
    ToolInvocationRepository,
)
from app.domain.tooling import ToolCallContext, ToolCallOutcome
from app.settings import Settings
from app.tools.cache import CachedToolResult, InMemoryCache, ToolResultCache
from app.tools.circuit import ToolCircuitBreaker
from app.tools.mcp_client import McpClientManager
from app.tools.rate_limit import ToolRateLimiter
from app.tools.redaction import RuleEngineRedactionHook, build_default_redaction_pipeline
from app.tools.registry import ToolRegistry, ToolSpec


class FixtureEvidenceExecutor:
    """Frozen local snapshots for development/CI; never a production evidence source."""

    def __init__(self, settings: Settings, *, clock: Clock | None = None) -> None:
        from app.tools.config import load_source_configs

        source = load_source_configs(settings)["fixture"]
        self._directory = (settings.config_dir / source["directory"]).resolve()
        self._default_limit = int(source.get("limits", {}).get("default", 5))
        self._max_limit = int(source.get("limits", {}).get("maximum", 20))
        self._clock = clock or SystemClock()

    async def call(self, arguments: dict[str, Any]) -> dict[str, Any]:
        service = str(arguments["service"])
        query = str(arguments["query"])
        limit = min(int(arguments.get("limit", self._default_limit)), self._max_limit)
        path = (self._directory / f"{service}.json").resolve()
        if path.parent != self._directory or not path.is_file():
            return self._payload(service, query, [])
        documents = await asyncio.to_thread(path.read_text, "utf-8")
        entries = json.loads(documents)
        terms = [term.lower() for term in query.split() if term.strip()]
        scored: list[tuple[int, dict[str, Any]]] = []
        for entry in entries:
            haystack = " ".join(
                [str(entry.get("title", "")), str(entry.get("content", "")), *entry.get("tags", [])]
            ).lower()
            score = sum(1 for term in terms if term in haystack)
            if score:
                scored.append((score, entry))
        scored.sort(key=lambda item: (-item[0], str(item[1].get("resource", ""))))
        return self._payload(service, query, [entry for _score, entry in scored[:limit]])

    def _payload(self, service: str, query: str, entries: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "source_system": "fixture",
            "resource": f"fixture://{service}/evidence_search",
            "resource_version": "fixture-v1",
            "observed_at": self._clock.now().astimezone(UTC).isoformat(),
            "is_simulated": True,
            "service": service,
            "query": query,
            "matches": entries,
            "truncated": False,
        }


class ToolGateway:
    def __init__(
        self,
        settings: Settings,
        *,
        registry: ToolRegistry,
        evidence: EvidenceRepository,
        invocations: ToolInvocationRepository,
        audit: AuditRepository,
        mcp: McpClientManager,
        cache_store: CachePort | None = None,
        clock: Clock | None = None,
        fixture_executor: FixtureEvidenceExecutor | None = None,
        redaction_hooks: RedactionHookPipeline | None = None,
    ) -> None:
        self.settings = settings
        self.registry = registry
        self._evidence = evidence
        self._invocations = invocations
        self._audit = audit
        self._mcp = mcp
        self._clock = clock or SystemClock()
        store = cache_store or InMemoryCache()
        self._cache = ToolResultCache(
            store,
            prefix=settings.tools.cache.key_prefix,
            stale_grace_seconds=settings.tools.cache.stale_grace_seconds,
        )
        self._rate_limit = ToolRateLimiter(
            store, fail_open=settings.tools.rate_limit.fail_open_on_store_error
        )
        self._circuit = ToolCircuitBreaker(enabled=settings.tools.circuit_breaker.enabled)
        self._fixture = fixture_executor
        from app.tools.config import load_redaction_config

        self._redaction_config = load_redaction_config(settings)
        self._redaction_hooks = redaction_hooks or build_default_redaction_pipeline(self._redaction_config)
        self._rule_hook = RuleEngineRedactionHook(self._redaction_config)

    def allowed_tool_names(self, complexity: Complexity) -> list[str]:
        return self.registry.allowed_tool_names(complexity)

    def describe_tools(self, allowed_tools: list[str]) -> list[dict[str, Any]]:
        return self.registry.describe_tools(allowed_tools)

    async def execute(self, context: ToolCallContext) -> ToolCallOutcome:
        started = time.perf_counter()
        now = ensure_utc(self._clock.now())
        spec = self.registry.get(context.tool_name)
        if spec is None:
            return await self._failure(
                context,
                ToolInvocationStatus.DENIED,
                "TOOL_NOT_REGISTERED",
                "工具未登记或未启用",
                now,
                started,
            )
        if (
            context.tool_name not in context.allowed_tools
            or context.complexity not in spec.allowed_complexities
        ):
            return await self._failure(
                context,
                ToolInvocationStatus.DENIED,
                "TOOL_NOT_ALLOWED",
                "工具不在本轮允许范围",
                now,
                started,
                spec,
            )
        missing = [item for item in spec.required_permissions if item not in context.actor.permissions]
        if missing or not service_in_scope(context.actor.allowed_services, context.incident_service):
            return await self._failure(
                context,
                ToolInvocationStatus.DENIED,
                "TOOL_ACCESS_DENIED",
                "调用者没有该工具或资源范围权限",
                now,
                started,
                spec,
            )
        try:
            jsonschema.Draft202012Validator(spec.input_schema).validate(context.arguments)
            self._check_resource_binding(context, spec)
        except (jsonschema.ValidationError, ValueError) as exc:
            message = getattr(exc, "message", str(exc))
            return await self._failure(
                context,
                ToolInvocationStatus.INVALID_ARGUMENTS,
                "TOOL_ARGUMENTS_INVALID",
                str(message)[:400],
                now,
                started,
                spec,
            )

        rate = spec.rate_limit
        if not await self._rate_limit.allow(
            context,
            requests=int(rate.get("requests", 30)),
            window_seconds=int(rate.get("window_seconds", 60)),
        ):
            return await self._failure(
                context,
                ToolInvocationStatus.RATE_LIMITED,
                "TOOL_RATE_LIMITED",
                "工具调用超过限流额度",
                now,
                started,
                spec,
            )

        cache_enabled = bool(spec.cache.get("enabled", False))
        cache_key = self._cache.key(context, spec)
        cached = await self._cache.get(cache_key, now=now) if cache_enabled else None
        if cached is not None and ensure_utc(cached.fresh_until) > now:
            return await self._success(
                context,
                spec,
                cached.payload,
                now=now,
                started=started,
                cached=cached,
                is_cached=True,
                is_stale=False,
            )

        threshold = int(spec.circuit_breaker.get("failure_threshold", 3))
        reset = int(spec.circuit_breaker.get("reset_seconds", 30))
        if not self._circuit.allow(
            context.tool_name, now=now, failure_threshold=threshold, reset_seconds=reset
        ):
            if cached is not None:
                return await self._success(
                    context,
                    spec,
                    cached.payload,
                    now=now,
                    started=started,
                    cached=cached,
                    is_cached=True,
                    is_stale=True,
                    degraded=True,
                )
            return await self._failure(
                context,
                ToolInvocationStatus.CIRCUIT_OPEN,
                "TOOL_CIRCUIT_OPEN",
                "工具源暂时熔断，且没有可降级缓存",
                now,
                started,
                spec,
            )

        try:
            payload = await self._invoke(context, spec)
            redaction_ctx = RedactionContext(
                boundary=RedactionBoundary.AFTER_TOOL_CALL,
                policy_name=spec.redaction,
                tenant_id=context.tenant_id,
                source=spec.name,
            )
            payload = self._redaction_hooks.apply(
                RedactionBoundary.AFTER_TOOL_CALL, payload, context=redaction_ctx
            )
            jsonschema.Draft202012Validator(spec.output_schema).validate(payload)
            payload = self._fit_payload(payload, spec.max_output_bytes)
            jsonschema.Draft202012Validator(spec.output_schema).validate(payload)
        except Exception as exc:
            category = getattr(exc, "error_category", "failed")
            code = getattr(exc, "error_code", None) or (
                "TOOL_OUTPUT_INVALID"
                if isinstance(exc, jsonschema.ValidationError)
                else "TOOL_UPSTREAM_ERROR"
            )
            if category in {"timeout", "unavailable", "upstream_error", "failed", "output_invalid"}:
                self._circuit.failure(context.tool_name, now=now, failure_threshold=threshold)
            if cached is not None:
                return await self._success(
                    context,
                    spec,
                    cached.payload,
                    now=now,
                    started=started,
                    cached=cached,
                    is_cached=True,
                    is_stale=True,
                    degraded=True,
                )
            return await self._failure(
                context,
                ToolInvocationStatus.FAILED,
                code,
                str(getattr(exc, "error_message", None) or "工具调用失败"),
                now,
                started,
                spec,
            )

        self._circuit.success(context.tool_name)
        observed_at = self._observed_at(payload, now)
        if cache_enabled:
            await self._cache.set(
                cache_key,
                payload,
                observed_at=observed_at,
                now=now,
                ttl_seconds=int(spec.cache.get("ttl_seconds", 30)),
            )
        return await self._success(context, spec, payload, now=now, started=started, observed_at=observed_at)

    async def _invoke(self, context: ToolCallContext, spec: ToolSpec) -> dict[str, Any]:
        if spec.executor.type == "fixture":
            if not self.settings.tools.fixture_tools_enabled or self.settings.app.environment == "production":
                raise ToolExecutionError("FIXTURE_TOOLS_DISABLED", "夹具工具未启用", "not_configured")
            if self._fixture is None:
                self._fixture = FixtureEvidenceExecutor(self.settings, clock=self._clock)
            return await asyncio.wait_for(self._fixture.call(context.arguments), timeout=spec.timeout_seconds)
        result = await self._mcp.call(
            str(spec.executor.server),
            str(spec.executor.remote_tool),
            context.arguments,
            timeout_seconds=spec.timeout_seconds,
        )
        if not result.ok or result.payload is None:
            raise ToolExecutionError(
                result.error_code or "TOOL_UPSTREAM_ERROR",
                result.error_message or "MCP 工具调用失败",
                result.error_category or "upstream_error",
            )
        return result.payload

    @staticmethod
    def _check_resource_binding(context: ToolCallContext, spec: ToolSpec) -> None:
        service_key = spec.resource_binding.get("service_argument")
        if service_key and context.arguments.get(service_key) != context.incident_service:
            raise ValueError("service 参数与事件服务或调用者资源范围不一致")
        environment_key = spec.resource_binding.get("environment_argument")
        if environment_key and context.arguments.get(environment_key) != context.incident_environment:
            raise ValueError("environment 参数与事件环境不一致")

    async def _success(
        self,
        context: ToolCallContext,
        spec: ToolSpec,
        payload: dict[str, Any],
        *,
        now: datetime,
        started: float,
        cached: CachedToolResult | None = None,
        observed_at: datetime | None = None,
        is_cached: bool = False,
        is_stale: bool = False,
        degraded: bool = False,
    ) -> ToolCallOutcome:
        redaction_ctx = RedactionContext(
            boundary=RedactionBoundary.AFTER_TOOL_CALL,
            policy_name=spec.redaction,
            tenant_id=context.tenant_id,
            source=spec.name,
        )
        observed = observed_at or (cached.observed_at if cached else now)
        invocation_id = new_id("tinv")
        evidence_id = new_id("evd")
        content = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)
        source_system = str(payload.get("source_system") or spec.executor.server or spec.executor.type)
        simulated = spec.executor.type == "fixture" or bool(payload.get("is_simulated", False))
        evidence = Evidence(
            id=evidence_id,
            tenant_id=context.tenant_id,
            incident_id=context.incident_id,
            run_id=context.run_id,
            tool_invocation_id=invocation_id,
            source_system="fixture" if simulated else source_system,
            tool_name=spec.name,
            tool_version=spec.version,
            service=context.incident_service,
            environment=context.incident_environment,
            resource=str(payload.get("resource") or spec.name)[:500],
            resource_version=(
                str(payload["resource_version"]) if payload.get("resource_version") is not None else None
            ),
            query=self._redaction_hooks.apply(
                RedactionBoundary.AFTER_TOOL_CALL, context.arguments, context=redaction_ctx
            ),
            observed_at=ensure_utc(observed),
            excerpt=content[:800],
            content=content,
            content_hash=sha256_text(content),
            classification=self._rule_hook.classification_for(spec.redaction),
            is_cached=is_cached,
            is_stale=is_stale,
            is_simulated=simulated,
            degraded=degraded,
            metadata={"untrusted_content": True, "permission_scoped_cache": True},
            created_at=now,
            updated_at=now,
        )
        # If immutable evidence cannot be persisted, no model-visible success is returned.
        await self._evidence.append(evidence)
        status = (
            ToolInvocationStatus.STALE
            if is_stale
            else (ToolInvocationStatus.CACHED if is_cached else ToolInvocationStatus.OK)
        )
        duration = int((time.perf_counter() - started) * 1000)
        invocation = ToolInvocation(
            id=invocation_id,
            tenant_id=context.tenant_id,
            incident_id=context.incident_id,
            run_id=context.run_id,
            actor_type=context.actor.actor_type,
            actor_id=context.actor.actor_id,
            tool_name=spec.name,
            tool_version=spec.version,
            arguments_digest=sha256_json(
                self._redaction_hooks.apply(
                    RedactionBoundary.AFTER_TOOL_CALL, context.arguments, context=redaction_ctx
                )
            ),
            redacted_arguments=self._redaction_hooks.apply(
                RedactionBoundary.AFTER_TOOL_CALL, context.arguments, context=redaction_ctx
            ),
            status=status,
            cached=is_cached,
            degraded=degraded,
            duration_ms=duration,
            evidence_ids=[evidence_id],
            created_at=now,
        )
        await self._invocations.append(invocation)
        await self._write_audit(
            context,
            "tool.invoked",
            "完成只读工具调用并保存证据",
            now,
            spec,
            evidence_ids=[evidence_id],
            status=status.value,
        )
        reference = EvidenceReference(
            evidence_id=evidence_id,
            source_system=evidence.source_system,
            tool_name=evidence.tool_name,
            resource=evidence.resource,
            version=evidence.resource_version,
            observed_at=evidence.observed_at,
            is_cached=is_cached,
            is_stale=is_stale,
            is_simulated=simulated,
            degraded=degraded,
            excerpt=evidence.excerpt,
        )
        return ToolCallOutcome(
            success=True,
            status=status,
            tool_name=spec.name,
            tool_version=spec.version,
            invocation_id=invocation_id,
            evidence_ids=[evidence_id],
            evidence_refs=[reference],
            content=content,
            cached=is_cached,
            stale=is_stale,
            degraded=degraded,
            duration_ms=duration,
        )

    async def _failure(
        self,
        context: ToolCallContext,
        status: ToolInvocationStatus,
        code: str,
        message: str,
        now: datetime,
        started: float,
        spec: ToolSpec | None = None,
    ) -> ToolCallOutcome:
        duration = int((time.perf_counter() - started) * 1000)
        invocation = ToolInvocation(
            id=new_id("tinv"),
            tenant_id=context.tenant_id,
            incident_id=context.incident_id,
            run_id=context.run_id,
            actor_type=context.actor.actor_type,
            actor_id=context.actor.actor_id,
            tool_name=context.tool_name,
            tool_version=spec.version if spec else "",
            arguments_digest=sha256_json(context.arguments),
            redacted_arguments={},
            status=status,
            duration_ms=duration,
            error_code=code,
            error_message=message[:500],
            created_at=now,
        )
        try:
            await self._invocations.append(invocation)
            await self._write_audit(
                context,
                "tool.rejected" if status == ToolInvocationStatus.DENIED else "tool.failed",
                message,
                now,
                spec,
                status=status.value,
                error_code=code,
            )
        except Exception:
            # Return a safe failure even if telemetry storage is unavailable.
            pass
        return ToolCallOutcome(
            success=False,
            status=status,
            tool_name=context.tool_name,
            tool_version=spec.version if spec else "",
            invocation_id=invocation.id,
            error_code=code,
            error_message=message,
            duration_ms=duration,
        )

    async def _write_audit(
        self,
        context: ToolCallContext,
        action: str,
        summary: str,
        now: datetime,
        spec: ToolSpec | None,
        **metadata: Any,
    ) -> None:
        await self._audit.append(
            AuditLog(
                id=new_id("aud"),
                tenant_id=context.tenant_id,
                occurred_at=now,
                actor_type=ActorType.AGENT,
                actor_id=f"tool-gateway:{context.actor.actor_id}",
                action=action,
                object_type="tool_invocation",
                object_id=context.tool_name,
                incident_id=context.incident_id,
                run_id=context.run_id,
                trace_id=context.trace_id,
                request_id=context.request_id,
                summary=summary[:500],
                metadata={"tool_version": spec.version if spec else "", **metadata},
                created_at=now,
                updated_at=now,
            )
        )

    @staticmethod
    def _observed_at(payload: dict[str, Any], fallback: datetime) -> datetime:
        raw = payload.get("observed_at")
        if isinstance(raw, str):
            try:
                parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                return ensure_utc(parsed)
            except ValueError:
                pass
        return fallback

    @classmethod
    def _fit_payload(cls, payload: dict[str, Any], maximum: int) -> dict[str, Any]:
        candidate = json.loads(json.dumps(payload, ensure_ascii=False, default=str))
        while len(json.dumps(candidate, ensure_ascii=False, default=str).encode("utf-8")) > maximum:
            longest_list = cls._longest_list(candidate)
            if longest_list is not None and longest_list:
                longest_list.pop()
                candidate["truncated"] = True
                continue
            longest_string = cls._longest_string(candidate)
            if longest_string is None:
                raise ValueError("工具结果超过最大字节限制")
            parent, key = longest_string
            text = str(parent[key])
            parent[key] = text[: max(0, len(text) - max(100, len(text) // 4))] + "…[TRUNCATED]"
            candidate["truncated"] = True
        return candidate

    @classmethod
    def _longest_list(cls, value: Any) -> list[Any] | None:
        lists: list[list[Any]] = []

        def visit(item: Any) -> None:
            if isinstance(item, dict):
                for child in item.values():
                    visit(child)
            elif isinstance(item, list):
                lists.append(item)
                for child in item:
                    visit(child)

        visit(value)
        return max(lists, key=len, default=None)

    @classmethod
    def _longest_string(cls, value: Any) -> tuple[dict[str, Any], str] | None:
        found: list[tuple[dict[str, Any], str]] = []

        def visit(item: Any) -> None:
            if isinstance(item, dict):
                for key, child in item.items():
                    if isinstance(child, str):
                        found.append((item, key))
                    else:
                        visit(child)
            elif isinstance(item, list):
                for child in item:
                    visit(child)

        visit(value)
        return max(found, key=lambda pair: len(str(pair[0][pair[1]])), default=None)


class ToolExecutionError(Exception):
    def __init__(self, error_code: str, error_message: str, error_category: str) -> None:
        super().__init__(error_message)
        self.error_code = error_code
        self.error_message = error_message
        self.error_category = error_category


__all__ = ["FixtureEvidenceExecutor", "ToolExecutionError", "ToolGateway"]
