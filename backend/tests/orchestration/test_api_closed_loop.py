"""HTTP contract and authorisation checks over the real FastAPI composition."""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import UTC, datetime
from typing import Any

import fakeredis.aioredis
import httpx
import pytest

from app.bootstrap import build_runtime, build_worker
from app.incidents.alert_sources import AlertSourceRegistry
from app.infra.redis import RedisConnection
from app.main import create_app
from app.settings import Settings


class _MongoStub:
    def __init__(self, db: Any) -> None:
        self.db = db

    async def ping(self) -> bool:
        return True

    async def close(self) -> None:
        return None


@pytest.fixture
async def api_runtime(test_settings: Settings, mongo_db: Any, clock: Any):
    # mongomock enforces MongoDB's TTL index on sessions.expires_at against wall-clock
    # datetime.utcnow(); align the injected test clock with current UTC so newly issued
    # sessions are not immediately reaped by mongomock.
    clock.set(datetime.now(UTC).replace(microsecond=0))
    redis = RedisConnection(fakeredis.aioredis.FakeRedis(decode_responses=True))
    runtime = await build_runtime(
        test_settings,
        mongo=_MongoStub(mongo_db),
        redis=redis,
        clock=clock,
        owns_resources=False,
    )
    yield runtime
    await redis.close()


@pytest.mark.asyncio
async def test_auth_csrf_dto_worker_and_evidence_detail(api_runtime: Any) -> None:
    app = create_app(api_runtime.settings, runtime=api_runtime)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        config = await client.get("/api/v1/auth/config")
        assert config.status_code == 200
        assert config.json()["mode"] == "dev"
        login = await client.post("/api/v1/auth/dev/login", json={"user_id": "dev-responder"})
        assert login.status_code == 200, login.text
        csrf = login.json()["csrf_token"]
        session = await client.get("/api/v1/auth/session")
        assert session.status_code == 200
        assert session.json()["user"]["id"] == "dev-responder"
        manual_body = {
            "title": "支付连接池 HTTP 端到端",
            "service": "payment-service",
            "environment": "development",
            "severity": "high",
            "description": "HTTP 路由与 Worker 全链路验证",
        }
        no_csrf = await client.post("/api/v1/incidents/manual", json=manual_body)
        assert no_csrf.status_code == 403
        assert no_csrf.json()["error"]["code"] == "CSRF_VALIDATION_FAILED"
        created = await client.post(
            "/api/v1/incidents/manual",
            json=manual_body,
            headers={"X-CSRF-Token": csrf},
        )
        assert created.status_code == 201, created.text
        incident_id = created.json()["incident"]["id"]
        run_id = created.json()["run_id"]
        worker = build_worker(api_runtime)
        assert await worker.poll_once() is True

        detail_response = await client.get(f"/api/v1/incidents/{incident_id}")
        assert detail_response.status_code == 200, detail_response.text
        detail = detail_response.json()
        assert detail["incident"]["status"] == "report_ready"
        assert detail["latest_run"]["id"] == run_id
        assert detail["latest_run"]["triage"]["complexity"] == "c2"
        assert detail["report"]["status"] == "highly_suspected"
        refs = detail["report"]["evidence_refs"]
        assert refs and refs[0]["is_simulated"] is True
        evidence_response = await client.get(
            f"/api/v1/incidents/{incident_id}/evidence/{refs[0]['evidence_id']}"
        )
        assert evidence_response.status_code == 200, evidence_response.text
        assert evidence_response.json()["content"]
        timeline = await client.get(f"/api/v1/incidents/{incident_id}/timeline")
        assert timeline.status_code == 200
        assert any(item["action"] == "report.published" for item in timeline.json()["items"])
        notifications = await client.get("/api/v1/notifications")
        assert notifications.status_code == 200
        assert notifications.json()["unread_count"] == 1
        ntf_id = notifications.json()["items"][0]["id"]
        marked = await client.post(f"/api/v1/notifications/{ntf_id}/read", headers={"X-CSRF-Token": csrf})
        assert marked.status_code == 204
        question = await client.post(
            f"/api/v1/incidents/{incident_id}/questions",
            json={"question": "当前状态如何？"},
            headers={"X-CSRF-Token": csrf, "Idempotency-Key": "http-status-once"},
        )
        assert question.status_code == 202, question.text
        duplicate = await client.post(
            f"/api/v1/incidents/{incident_id}/questions",
            json={"question": "当前状态如何？"},
            headers={"X-CSRF-Token": csrf, "Idempotency-Key": "http-status-once"},
        )
        assert duplicate.status_code == 202
        assert duplicate.json()["run_id"] == question.json()["run_id"]
        assert duplicate.json()["duplicate"] is True
        cross_site = await client.get("/api/v1/auth/oidc/login?next=https://evil.example/steal")
        # Dev mode disables OIDC login and the invalid next path never appears in a redirect.
        assert cross_site.status_code == 503
        await client.post("/api/v1/auth/logout", headers={"X-CSRF-Token": csrf})
        assert (await client.get("/api/v1/auth/session")).status_code == 401


@pytest.mark.asyncio
async def test_signed_webhook_deduplicates_and_viewer_is_read_only(api_runtime: Any) -> None:
    app = create_app(api_runtime.settings, runtime=api_runtime)
    payload = {
        "id": "http-demo-1",
        "fingerprint": "http-demo-fingerprint",
        "status": "firing",
        "alert_name": "OrderServiceHighLatency",
        "title": "订单接口延迟",
        "description": "延迟超过阈值",
        "service": "order-service",
        "environment": "development",
        "severity": "high",
        "starts_at": "2026-12-19T10:00:00Z",
        "labels": {"team": "orders"},
    }
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    timestamp = str(int(api_runtime.clock.now().timestamp()))
    source = AlertSourceRegistry.from_settings(api_runtime.settings).get("order-monitor")
    assert source is not None
    secret = source.signature.secret
    signature = (
        "sha256=" + hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    )
    headers = {
        "Content-Type": "application/json",
        "X-Alert-Timestamp": timestamp,
        "X-Alert-Signature": signature,
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        bad = await client.post(
            "/api/v1/webhooks/alerts/order-monitor",
            content=body,
            headers={**headers, "X-Alert-Signature": "sha256=" + "0" * 64},
        )
        assert bad.status_code == 401
        first = await client.post("/api/v1/webhooks/alerts/order-monitor", content=body, headers=headers)
        second = await client.post("/api/v1/webhooks/alerts/order-monitor", content=body, headers=headers)
        assert first.status_code == 202, first.text
        assert second.status_code == 200, second.text
        first_json, second_json = first.json(), second.json()
        assert first_json["duplicate"] is False and second_json["duplicate"] is True
        assert first_json["incident_id"] == second_json["incident_id"]
        assert first_json["run_id"] == second_json["run_id"]
        incident_id = first_json["incident_id"]

        viewer_login = await client.post("/api/v1/auth/dev/login", json={"user_id": "dev-viewer"})
        viewer_csrf = viewer_login.json()["csrf_token"]
        listing = await client.get("/api/v1/incidents")
        assert listing.status_code == 200
        assert any(item["id"] == incident_id for item in listing.json()["items"])
        forbidden = await client.post(
            f"/api/v1/incidents/{incident_id}/questions",
            json={"question": "状态如何"},
            headers={"X-CSRF-Token": viewer_csrf},
        )
        assert forbidden.status_code == 403
        forbidden_manual = await client.post(
            "/api/v1/incidents/manual",
            json={
                "title": "viewer forbidden",
                "service": "order-service",
                "environment": "development",
                "severity": "high",
            },
            headers={"X-CSRF-Token": viewer_csrf},
        )
        assert forbidden_manual.status_code == 403
        missing_report = await client.get(f"/api/v1/incidents/{incident_id}/report")
        assert missing_report.status_code == 404
        assert missing_report.json()["error"]["code"] == "REPORT_NOT_AVAILABLE"
