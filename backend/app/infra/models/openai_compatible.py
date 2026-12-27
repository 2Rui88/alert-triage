"""Minimal OpenAI-compatible JSON chat provider with bounded retries."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

from app.core.errors import ModelUnavailableError
from app.infra.models.contracts import ModelRequest, ModelResponse
from app.settings import Settings


class OpenAICompatibleModelProvider:
    name = "openai_compatible"

    def __init__(self, settings: Settings, *, http_client: httpx.AsyncClient | None = None) -> None:
        self._config = settings.model
        self._client = http_client or httpx.AsyncClient(
            timeout=self._config.timeout_seconds, follow_redirects=False
        )
        self._owns_client = http_client is None

    async def complete(self, request: ModelRequest) -> ModelResponse:
        payload: dict[str, Any] = {
            "model": self._config.model_name,
            "temperature": self._config.temperature,
            "max_tokens": self._config.max_tokens,
            "messages": [
                {"role": "system", "content": request.system_prompt},
                {"role": "user", "content": request.user_prompt},
            ],
        }
        if self._config.json_response_format:
            payload["response_format"] = {"type": "json_object"}
        url = self._config.base_url.rstrip("/") + "/chat/completions"
        last_error: Exception | None = None
        for attempt in range(self._config.max_retries + 1):
            try:
                response = await self._client.post(
                    url,
                    json=payload,
                    headers={"Authorization": f"Bearer {self._config.api_key}"},
                    timeout=self._config.timeout_seconds,
                )
                if response.status_code >= 400:
                    raise ModelUnavailableError(f"Model provider returned HTTP {response.status_code}")
                body = response.json()
                content = body["choices"][0]["message"]["content"]
                if not isinstance(content, str) or not content.strip():
                    raise ValueError("empty model content")
                usage = body.get("usage", {})
                return ModelResponse(
                    content=content,
                    model=str(body.get("model") or self._config.model_name),
                    prompt_tokens=int(usage.get("prompt_tokens", 0)),
                    completion_tokens=int(usage.get("completion_tokens", 0)),
                )
            except (
                httpx.HTTPError,
                ValueError,
                KeyError,
                IndexError,
                TypeError,
                ModelUnavailableError,
            ) as exc:
                last_error = exc
                if attempt < self._config.max_retries:
                    await asyncio.sleep(self._config.retry_backoff_seconds * (2**attempt))
        raise ModelUnavailableError("Model provider is unavailable after bounded retries") from last_error

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()


__all__ = ["OpenAICompatibleModelProvider"]
