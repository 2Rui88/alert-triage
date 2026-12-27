"""Deterministic non-production model fixture driven by versioned YAML scripts."""

from __future__ import annotations

import asyncio
import fnmatch
import json
from collections import defaultdict
from typing import Any

import yaml

from app.core.errors import ModelUnavailableError
from app.infra.models.contracts import ModelRequest, ModelResponse
from app.settings import Settings, resolve_config_path


class ScriptedModelProvider:
    name = "scripted"

    def __init__(self, settings: Settings) -> None:
        if settings.app.environment == "production" or settings.model.provider != "scripted":
            raise ModelUnavailableError("Scripted model is only available outside production")
        if not settings.model.scripted_script_path:
            raise ModelUnavailableError("Scripted model script path is not configured")
        path = resolve_config_path(settings, settings.model.scripted_script_path)
        self._document = yaml.safe_load(path.read_text(encoding="utf-8"))
        self._calls: defaultdict[tuple[str, str], int] = defaultdict(int)
        self._lock = asyncio.Lock()
        self._model_name = settings.model.model_name

    async def complete(self, request: ModelRequest) -> ModelResponse:
        run_id = str(request.metadata.get("run_id", "unknown"))
        key = (run_id, request.task)
        async with self._lock:
            self._calls[key] += 1
            call = self._calls[key]
        prompt = f"{request.system_prompt}\n{request.user_prompt}"
        for sequence in self._document.get("sequences", []):
            match = sequence.get("match", {})
            if not self._run_matches(match.get("run_id", "*"), run_id):
                continue
            required = match.get("all_prompt_contains", [])
            if any(str(fragment) not in prompt for fragment in required):
                continue
            alternatives = match.get("any_prompt_contains", [])
            if alternatives and not any(str(fragment) in prompt for fragment in alternatives):
                continue
            for turn in sequence.get("turns", []):
                expected = turn.get("call")
                if expected is not None:
                    allowed = expected if isinstance(expected, list) else [expected]
                    if call not in allowed:
                        continue
                response = self._render(turn.get("response"), request.metadata)
                content = response if isinstance(response, str) else json.dumps(response, ensure_ascii=False)
                return ModelResponse(content=content, model=self._model_name)
        raise ModelUnavailableError(f"No scripted response for task={request.task} call={call}")

    @staticmethod
    def _run_matches(pattern: Any, run_id: str) -> bool:
        patterns = pattern if isinstance(pattern, list) else str(pattern).split(",")
        return any(fnmatch.fnmatchcase(run_id, str(item).strip()) for item in patterns)

    @classmethod
    def _render(cls, value: Any, metadata: dict[str, Any]) -> Any:
        if isinstance(value, dict):
            return {key: cls._render(item, metadata) for key, item in value.items()}
        if isinstance(value, list):
            return [cls._render(item, metadata) for item in value]
        if not isinstance(value, str):
            return value
        if value == "{{all_evidence_ids}}":
            return list(metadata.get("all_evidence_ids", []))
        replacements = {
            "{{service}}": str(metadata.get("service", "")),
            "{{environment}}": str(metadata.get("environment", "")),
            "{{run_id}}": str(metadata.get("run_id", "")),
            "{{last_evidence_id}}": str(metadata.get("last_evidence_id", "")),
        }
        result = value
        # The development script historically used {service} in prose as well.
        for marker, replacement in replacements.items():
            result = result.replace(marker, replacement)
        result = result.replace("{service}", str(metadata.get("service", "")))
        result = result.replace("{environment}", str(metadata.get("environment", "")))
        if result == "{{all_evidence_ids}}":
            return list(metadata.get("all_evidence_ids", []))
        return result


__all__ = ["ScriptedModelProvider"]
