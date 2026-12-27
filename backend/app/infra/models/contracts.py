from __future__ import annotations

from typing import Any, Protocol

from app.domain.models import DomainModel


class ModelRequest(DomainModel):
    task: str
    system_prompt: str
    user_prompt: str
    metadata: dict[str, Any] = {}


class ModelResponse(DomainModel):
    content: str
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0


class ModelPort(Protocol):
    name: str

    async def complete(self, request: ModelRequest) -> ModelResponse: ...


__all__ = ["ModelPort", "ModelRequest", "ModelResponse"]
