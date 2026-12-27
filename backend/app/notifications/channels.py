"""Replaceable notification channel adapters.

Messages contain only a minimal summary and an authenticated deep link. Evidence content,
raw logs, alert payloads and credentials are never placed in a notification.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
from collections.abc import Mapping
from datetime import UTC
from typing import Any, Protocol

import httpx
import structlog

from app.core.clock import Clock
from app.domain.enums import NotificationChannel
from app.domain.models import Notification
from app.settings import NotificationSettings, Settings

logger = structlog.get_logger(__name__)


class NotificationDeliveryError(Exception):
    """Raised for retryable notification transport failures."""


class NotificationChannelPort(Protocol):
    channel: NotificationChannel

    async def send(self, notification: Notification) -> None: ...


class InAppChannel:
    channel = NotificationChannel.IN_APP

    async def send(self, notification: Notification) -> None:
        # In-app rows are already durable and visible; delivery is a no-op.
        return None


def feishu_signature(timestamp: int, secret: str) -> str:
    """Feishu custom-bot request signature (HMAC-SHA256 over ``timestamp\\nsecret``)."""

    string_to_sign = f"{timestamp}\n{secret}"
    digest = hmac.new(string_to_sign.encode("utf-8"), digestmod=hashlib.sha256).digest()
    return base64.b64encode(digest).decode("ascii")


class FeishuWebhookChannel:
    channel = NotificationChannel.FEISHU

    def __init__(
        self,
        settings: NotificationSettings,
        *,
        clock: Clock,
        frontend_base_url: str,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._settings = settings
        self._clock = clock
        self._frontend_base_url = frontend_base_url.rstrip("/")
        self._client = http_client
        self._owns_client = http_client is None

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=self._settings.feishu.timeout_seconds,
                follow_redirects=False,
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None and self._owns_client:
            await self._client.aclose()
            self._client = None

    def _payload(self, notification: Notification, timestamp: int) -> dict[str, Any]:
        config = self._settings.feishu
        full_link = (
            notification.link
            if notification.link.startswith(("https://", "http://"))
            else f"{self._frontend_base_url}{notification.link}"
        )
        status_key = next(
            (
                key
                for key, label in self._settings.status_labels.items()
                if label == notification.status_label
            ),
            "",
        )
        color = self._settings.status_colors.get(status_key, "blue")
        elements: list[dict[str, Any]] = [
            {
                "tag": "div",
                "text": {
                    "tag": "lark_md",
                    "content": (
                        f"**状态：** {notification.status_label}\n"
                        f"{notification.summary}\n\n"
                        "详情需登录平台查看，本卡片不包含原始日志或敏感信息。"
                    ),
                },
            }
        ]
        if full_link.startswith(("https://", "http://")):
            elements.append(
                {
                    "tag": "action",
                    "actions": [
                        {
                            "tag": "button",
                            "text": {"tag": "plain_text", "content": "登录后查看详情"},
                            "type": "primary",
                            "url": full_link,
                        }
                    ],
                }
            )
        payload: dict[str, Any] = {
            "msg_type": "interactive",
            "card": {
                "config": {"wide_screen_mode": True},
                "header": {
                    "template": color,
                    "title": {"tag": "plain_text", "content": notification.title},
                },
                "elements": elements,
            },
        }
        if config.secret:
            payload["timestamp"] = str(timestamp)
            payload["sign"] = feishu_signature(timestamp, config.secret)
        return payload

    async def send(self, notification: Notification) -> None:
        config = self._settings.feishu
        if not config.webhook_url:
            raise NotificationDeliveryError("Feishu webhook URL is not configured")
        timestamp = int(self._clock.now().astimezone(UTC).timestamp())
        payload = self._payload(notification, timestamp)
        try:
            response = await self._http().post(
                config.webhook_url,
                json=payload,
                timeout=config.timeout_seconds,
            )
        except httpx.HTTPError as exc:
            # Do not include the request URL because Feishu bot URLs contain a token.
            raise NotificationDeliveryError(f"Feishu webhook transport error: {type(exc).__name__}") from exc
        if response.status_code >= 400:
            raise NotificationDeliveryError(f"Feishu webhook returned HTTP {response.status_code}")
        try:
            body = response.json()
        except ValueError as exc:
            raise NotificationDeliveryError("Feishu webhook returned non-JSON response") from exc
        code = body.get("code", body.get("StatusCode", 0)) if isinstance(body, dict) else None
        if code not in (0, None, "0"):
            raise NotificationDeliveryError(f"Feishu webhook rejected message (code={code})")
        logger.info(
            "notification.feishu.sent",
            notification_id=notification.id,
            incident_id=notification.incident_id,
        )


def build_channels(
    settings: Settings,
    *,
    clock: Clock,
    http_client: httpx.AsyncClient | None = None,
) -> Mapping[NotificationChannel, NotificationChannelPort]:
    channels: dict[NotificationChannel, NotificationChannelPort] = {}
    if settings.notifications.in_app_enabled:
        channels[NotificationChannel.IN_APP] = InAppChannel()
    if settings.notifications.feishu.enabled:
        channels[NotificationChannel.FEISHU] = FeishuWebhookChannel(
            settings.notifications,
            clock=clock,
            frontend_base_url=settings.app.frontend_base_url,
            http_client=http_client,
        )
    return channels
