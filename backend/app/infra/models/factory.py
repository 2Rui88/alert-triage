from __future__ import annotations

from app.infra.models.contracts import ModelPort
from app.infra.models.openai_compatible import OpenAICompatibleModelProvider
from app.infra.models.scripted import ScriptedModelProvider
from app.settings import Settings


def build_model_provider(settings: Settings) -> ModelPort:
    if settings.model.provider == "scripted":
        return ScriptedModelProvider(settings)
    return OpenAICompatibleModelProvider(settings)


__all__ = ["build_model_provider"]
