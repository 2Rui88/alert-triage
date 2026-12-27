"""Request correlation, request-size limit and baseline security response headers."""

from __future__ import annotations

import json
import re
import uuid
from typing import Any

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.settings import Settings

_SAFE_REQUEST_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


class RequestContextMiddleware:
    """Pure ASGI middleware so streaming/body handling is not disturbed."""

    def __init__(self, app: ASGIApp, settings: Settings) -> None:
        self.app = app
        self.settings = settings

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        supplied = headers.get(self.settings.server.request_id_header, "").strip()
        request_id = supplied if _SAFE_REQUEST_ID.match(supplied) else uuid.uuid4().hex
        scope.setdefault("state", {})["request_id"] = request_id

        content_length = headers.get("content-length")
        if content_length is not None:
            try:
                too_large = int(content_length) > self.settings.server.max_request_body_bytes
            except ValueError:
                too_large = False
            if too_large:
                payload = json.dumps(
                    {
                        "error": {
                            "code": "PAYLOAD_TOO_LARGE",
                            "message": "Request body is too large",
                            "request_id": request_id,
                        }
                    }
                ).encode("utf-8")
                await send(
                    {
                        "type": "http.response.start",
                        "status": 413,
                        "headers": [
                            (b"content-type", b"application/json"),
                            (b"content-length", str(len(payload)).encode("ascii")),
                        ],
                    }
                )
                await send({"type": "http.response.body", "body": payload})
                return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                response_headers = MutableHeaders(scope=message)
                response_headers.setdefault(self.settings.server.request_id_header, request_id)
                if self.settings.security.security_headers_enabled:
                    path = scope.get("path", "")
                    is_docs = "/docs" in path or path.endswith("/openapi.json")
                    response_headers.setdefault("X-Content-Type-Options", "nosniff")
                    response_headers.setdefault("X-Frame-Options", "DENY")
                    response_headers.setdefault("Referrer-Policy", "no-referrer")
                    response_headers.setdefault(
                        "Permissions-Policy", "camera=(), microphone=(), geolocation=()"
                    )
                    if not is_docs:
                        response_headers.setdefault(
                            "Content-Security-Policy",
                            "default-src 'none'; frame-ancestors 'none'; base-uri 'none'",
                        )
                    if self.settings.security.session_cookie_secure:
                        response_headers.setdefault(
                            "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
                        )
            await send(message)

        await self.app(scope, receive, send_with_headers)


def install_middleware(app: Any, settings: Settings) -> None:
    app.add_middleware(RequestContextMiddleware, settings=settings)
