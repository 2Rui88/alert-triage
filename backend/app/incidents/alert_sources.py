"""Alert source configuration, webhook authentication and payload normalization."""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.core.errors import ValidationFailedError, WebhookVerificationError
from app.domain.enums import AlertStatus
from app.domain.models import DomainModel
from app.settings import Settings, load_policy_config

TIMESTAMP_HEADER = "x-alert-timestamp"
SIGNATURE_HEADER = "x-alert-signature"


class SignatureConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    secret: str
    tolerance_seconds: int = Field(gt=0, le=3600)


class AlertSourceConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,62}$")
    description: str | None = None
    enabled: bool
    tenant_id: str
    signature: SignatureConfig
    allowed_environments: list[str]
    allowed_severities: list[str]
    field_mapping: dict[str, str]


class AlertTrigger(DomainModel):
    """Normalized input that starts or updates an incident."""

    tenant_id: str
    source: str
    source_alert_id: str | None = None
    fingerprint: str
    status: AlertStatus
    alert_name: str
    title: str
    description: str | None = None
    service: str
    environment: str
    severity: str
    starts_at: datetime
    labels: dict[str, str] = Field(default_factory=dict)
    raw_payload: dict[str, Any] = Field(default_factory=dict)
    is_manual: bool = False
    is_simulated: bool = False


class _CanonicalPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    source_alert_id: str | None = Field(default=None, max_length=200)
    fingerprint: str | None = Field(default=None, max_length=256)
    status: str
    alert_name: str = Field(min_length=1, max_length=160)
    title: str = Field(min_length=1, max_length=300)
    description: str | None = Field(default=None, max_length=8000)
    service: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
    environment: str = Field(min_length=1, max_length=32)
    severity: str = Field(min_length=1, max_length=32)
    starts_at: datetime | None = None
    labels: dict[str, str] = Field(default_factory=dict)

    @field_validator("labels")
    @classmethod
    def _limit_labels(cls, value: dict[str, str]) -> dict[str, str]:
        if len(value) > 50:
            raise ValueError("labels must contain at most 50 entries")
        for key, item in value.items():
            if len(key) > 100 or len(item) > 500:
                raise ValueError("label key/value is too long")
        return value


def _resolve_path(payload: Any, path: str) -> Any:
    current = payload
    for segment in path.split("."):
        if isinstance(current, Mapping):
            if segment not in current:
                return None
            current = current[segment]
        elif isinstance(current, list) and segment.isdigit():
            index = int(segment)
            if index >= len(current):
                return None
            current = current[index]
        else:
            return None
    return current


def _mapped_values(payload: Mapping[str, Any], mapping: Mapping[str, str]) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for target, path in mapping.items():
        values[target] = _resolve_path(payload, path)
    return values


class AlertSourceRegistry:
    """Validated source catalog; constructing it fails closed on bad configuration."""

    def __init__(self, sources: list[AlertSourceConfig], *, environment: str) -> None:
        self._sources = {source.name: source for source in sources}
        if len(self._sources) != len(sources):
            raise ValueError("Duplicate alert source names in configuration")
        for source in sources:
            if not source.signature.secret.strip():
                raise ValueError(f"Alert source {source.name!r} has an empty signing secret")
            if environment == "production" and source.enabled:
                secret = source.signature.secret.strip()
                lowered = secret.lower()
                weak = (
                    len(secret) < 32
                    or lowered.startswith(("dev-", "local-dev", "test-only", "test-secret"))
                    or any(
                        marker in lowered for marker in ("change-me", "changeme", "example", "placeholder")
                    )
                )
                if weak:
                    raise ValueError(
                        f"Alert source {source.name!r} uses a weak or development "
                        "signing secret in production"
                    )

    @classmethod
    def from_settings(cls, settings: Settings) -> AlertSourceRegistry:
        config = load_policy_config(settings, settings.alerts.sources_path)
        raw_sources = config.get("sources")
        if not isinstance(raw_sources, list) or not raw_sources:
            raise ValueError("alert_sources configuration must define at least one source")
        try:
            sources = [AlertSourceConfig.model_validate(item) for item in raw_sources]
        except ValidationError as exc:
            raise ValueError(f"Invalid alert_sources configuration: {exc}") from exc
        return cls(sources, environment=settings.app.environment)

    def get(self, name: str) -> AlertSourceConfig | None:
        source = self._sources.get(name)
        if source is None or not source.enabled:
            return None
        return source

    def names(self) -> list[str]:
        return sorted(self._sources)


def verify_webhook_signature(
    source: AlertSourceConfig,
    headers: Mapping[str, str],
    raw_body: bytes,
    *,
    now: datetime,
) -> None:
    """Verify timestamp tolerance and HMAC-SHA256 over ``{timestamp}.{raw_body}``."""

    normalized_headers = {key.lower(): value for key, value in headers.items()}
    timestamp_raw = normalized_headers.get(TIMESTAMP_HEADER)
    signature_raw = normalized_headers.get(SIGNATURE_HEADER)
    if not timestamp_raw or not signature_raw:
        raise WebhookVerificationError("Webhook signature headers are missing")
    try:
        timestamp = int(timestamp_raw)
    except ValueError as exc:
        raise WebhookVerificationError("Invalid webhook timestamp") from exc
    if abs(int(now.timestamp()) - timestamp) > source.signature.tolerance_seconds:
        raise WebhookVerificationError("Webhook timestamp is outside the allowed window")
    if not signature_raw.startswith("sha256="):
        raise WebhookVerificationError("Invalid webhook signature format")
    provided = signature_raw.removeprefix("sha256=").strip().lower()
    message = f"{timestamp}.".encode("ascii") + raw_body
    expected = hmac.new(source.signature.secret.encode("utf-8"), message, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(provided.encode("ascii"), expected.encode("ascii")):
        raise WebhookVerificationError("Webhook signature verification failed")


def parse_alert_trigger(
    source: AlertSourceConfig,
    raw_payload: Mapping[str, Any],
    *,
    now: datetime,
) -> AlertTrigger:
    """Map a monitor payload into the canonical alert trigger and validate it."""

    mapped = _mapped_values(raw_payload, source.field_mapping)
    try:
        canonical = _CanonicalPayload.model_validate(mapped)
    except ValidationError as exc:
        raise ValidationFailedError("Alert payload does not match the required schema") from exc

    status = canonical.status.strip().lower()
    if status not in {AlertStatus.FIRING.value, AlertStatus.RESOLVED.value}:
        raise ValidationFailedError("Alert status must be 'firing' or 'resolved'")
    environment = canonical.environment.strip().lower()
    severity = canonical.severity.strip().lower()
    if environment not in source.allowed_environments:
        raise ValidationFailedError("Alert environment is not allowed for this source")
    if severity not in source.allowed_severities:
        raise ValidationFailedError("Alert severity is not allowed for this source")
    fingerprint = (canonical.fingerprint or "").strip()
    source_alert_id = (canonical.source_alert_id or "").strip() or None
    if not fingerprint:
        if not source_alert_id:
            raise ValidationFailedError("Alert requires a fingerprint or source_alert_id")
        fingerprint = source_alert_id
    starts_at = canonical.starts_at or now
    if starts_at.tzinfo is None:
        starts_at = starts_at.replace(tzinfo=UTC)
    starts_at = starts_at.astimezone(UTC)
    if starts_at > now + timedelta(minutes=5):
        raise ValidationFailedError("Alert starts_at is too far in the future")
    return AlertTrigger(
        tenant_id=source.tenant_id,
        source=source.name,
        source_alert_id=source_alert_id,
        fingerprint=fingerprint,
        status=AlertStatus(status),
        alert_name=canonical.alert_name.strip(),
        title=canonical.title.strip(),
        description=canonical.description.strip() if canonical.description else None,
        service=canonical.service.strip(),
        environment=environment,
        severity=severity,
        starts_at=starts_at,
        labels={str(key): str(value) for key, value in canonical.labels.items()},
        raw_payload=dict(raw_payload),
    )


def parse_raw_json(raw_body: bytes) -> dict[str, Any]:
    try:
        decoded = raw_body.decode("utf-8")
        payload = json.loads(decoded)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValidationFailedError("Webhook body must be valid UTF-8 JSON") from exc
    if not isinstance(payload, dict):
        raise ValidationFailedError("Webhook body must be a JSON object")
    return payload
