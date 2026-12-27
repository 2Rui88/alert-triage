from __future__ import annotations

import hashlib
import hmac
from datetime import UTC, datetime
from typing import Any

import pytest

from app.core.errors import ValidationFailedError, WebhookVerificationError
from app.incidents.alert_sources import (
    AlertSourceConfig,
    AlertSourceRegistry,
    SignatureConfig,
    parse_alert_trigger,
    parse_raw_json,
    verify_webhook_signature,
)
from app.settings import Settings

NOW = datetime(2026, 12, 19, 10, 0, tzinfo=UTC)


def _source() -> AlertSourceConfig:
    return AlertSourceConfig.model_validate(
        {
            "name": "order-monitor",
            "enabled": True,
            "tenant_id": "default",
            "signature": {"secret": "test-secret", "tolerance_seconds": 60},
            "allowed_environments": ["production"],
            "allowed_severities": ["high", "low"],
            "field_mapping": {
                "source_alert_id": "id",
                "fingerprint": "fingerprint",
                "status": "status",
                "alert_name": "alert_name",
                "title": "title",
                "description": "description",
                "service": "service",
                "environment": "environment",
                "severity": "severity",
                "starts_at": "starts_at",
                "labels": "labels",
            },
        }
    )


def _payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": "alert-1",
        "fingerprint": "order-latency",
        "status": "firing",
        "alert_name": "OrderLatencyHigh",
        "title": "订单服务延迟升高",
        "description": "P99 延迟超过阈值",
        "service": "order-service",
        "environment": "production",
        "severity": "high",
        "starts_at": "2026-12-19T09:58:00Z",
        "labels": {"team": "order", "region": "cn-east"},
    }
    payload.update(overrides)
    return payload


def _sign(secret: str, timestamp: int, body: bytes) -> str:
    message = f"{timestamp}.".encode() + body
    return "sha256=" + hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def test_signature_verification_accepts_valid_and_rejects_attacks() -> None:
    source = _source()
    body = b'{"id":"alert-1"}'
    timestamp = int(NOW.timestamp())
    headers = {
        "X-Alert-Timestamp": str(timestamp),
        "X-Alert-Signature": _sign(source.signature.secret, timestamp, body),
    }
    verify_webhook_signature(source, headers, body, now=NOW)

    with pytest.raises(WebhookVerificationError):
        verify_webhook_signature(source, headers, body + b" ", now=NOW)
    with pytest.raises(WebhookVerificationError):
        verify_webhook_signature(
            source,
            {
                "X-Alert-Timestamp": str(timestamp),
                "X-Alert-Signature": _sign("wrong", timestamp, body),
            },
            body,
            now=NOW,
        )
    with pytest.raises(WebhookVerificationError):
        verify_webhook_signature(
            source,
            {
                "X-Alert-Timestamp": str(timestamp - 61),
                "X-Alert-Signature": _sign(source.signature.secret, timestamp - 61, body),
            },
            body,
            now=NOW,
        )
    with pytest.raises(WebhookVerificationError):
        verify_webhook_signature(source, {}, body, now=NOW)
    with pytest.raises(WebhookVerificationError):
        verify_webhook_signature(
            source,
            {
                "X-Alert-Timestamp": str(timestamp),
                "X-Alert-Signature": "md5=abc",
            },
            body,
            now=NOW,
        )


def test_payload_mapping_and_normalization() -> None:
    source = _source()
    trigger = parse_alert_trigger(source, _payload(status="FIRING", environment=" Production "), now=NOW)
    assert trigger.tenant_id == "default"
    assert trigger.service == "order-service"
    assert trigger.environment == "production"
    assert trigger.status.value == "firing"
    assert trigger.fingerprint == "order-latency"
    assert trigger.starts_at == datetime(2026, 12, 19, 9, 58, tzinfo=UTC)
    assert trigger.labels == {"team": "order", "region": "cn-east"}
    assert trigger.raw_payload["id"] == "alert-1"

    nested_source = source.model_copy(
        update={
            "field_mapping": {
                "source_alert_id": "alerts.0.id",
                "fingerprint": "alerts.0.fingerprint",
                "status": "alerts.0.status",
                "alert_name": "alerts.0.labels.alertname",
                "title": "alerts.0.annotations.summary",
                "description": "alerts.0.annotations.description",
                "service": "alerts.0.labels.service",
                "environment": "alerts.0.labels.env",
                "severity": "alerts.0.labels.severity",
                "starts_at": "alerts.0.startsAt",
                "labels": "alerts.0.labels",
            }
        }
    )
    nested = {
        "alerts": [
            {
                "id": "alert-9",
                "fingerprint": "fp-9",
                "status": "firing",
                "startsAt": "2026-12-19T09:50:00Z",
                "labels": {
                    "alertname": "OrderLatencyHigh",
                    "service": "order-service",
                    "env": "production",
                    "severity": "high",
                },
                "annotations": {"summary": "订单延迟", "description": "详情"},
            }
        ]
    }
    parsed = parse_alert_trigger(nested_source, nested, now=NOW)
    assert parsed.source_alert_id == "alert-9"
    assert parsed.alert_name == "OrderLatencyHigh"
    assert parsed.service == "order-service"
    assert parsed.title == "订单延迟"
    assert parsed.labels["env"] == "production"


def test_payload_validation_rejects_untrusted_input() -> None:
    source = _source()
    with pytest.raises(ValidationFailedError):
        parse_alert_trigger(source, _payload(environment="qa"), now=NOW)
    with pytest.raises(ValidationFailedError):
        parse_alert_trigger(source, _payload(severity="critical"), now=NOW)
    with pytest.raises(ValidationFailedError):
        parse_alert_trigger(source, _payload(status="pending"), now=NOW)
    with pytest.raises(ValidationFailedError):
        parse_alert_trigger(source, _payload(service="../../etc/passwd"), now=NOW)
    with pytest.raises(ValidationFailedError):
        parse_alert_trigger(source, _payload(starts_at="2030-01-01T00:00:00Z"), now=NOW)
    with pytest.raises(ValidationFailedError):
        parse_alert_trigger(source, {**(_payload()), "labels": {"x": "y" * 600}}, now=NOW)
    with pytest.raises(ValidationFailedError):
        parse_raw_json(b"not-json")
    with pytest.raises(ValidationFailedError):
        parse_raw_json(b"[]")

    fallback = parse_alert_trigger(source, _payload(fingerprint="", id="only-id"), now=NOW)
    assert fallback.fingerprint == "only-id"


def test_registry_rejects_unknown_and_duplicate_sources(test_settings: Settings) -> None:
    registry = AlertSourceRegistry.from_settings(test_settings)
    assert registry.get("order-monitor") is not None
    assert registry.get("unknown") is None
    with pytest.raises(ValueError):
        AlertSourceRegistry(
            [_source(), _source()],
            environment="development",
        )
    with pytest.raises(ValueError):
        AlertSourceRegistry(
            [_source().model_copy(update={"signature": SignatureConfig(secret="", tolerance_seconds=60)})],
            environment="development",
        )


def test_registry_rejects_weak_production_signing_secret() -> None:
    weak = _source().model_copy(
        update={
            "signature": SignatureConfig(
                secret="local-dev-only-alert-webhook-secret-change-me",
                tolerance_seconds=60,
            )
        }
    )
    with pytest.raises(ValueError, match="weak or development"):
        AlertSourceRegistry([weak], environment="production")
    strong = _source().model_copy(
        update={
            "signature": SignatureConfig(
                secret="a9d13f6fd327784e90535b9d3f336d179f17f11b0874fcf8033aef9f69c2b71a",
                tolerance_seconds=60,
            )
        }
    )
    assert AlertSourceRegistry([strong], environment="production").get("order-monitor") is not None
