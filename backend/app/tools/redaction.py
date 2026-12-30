"""Recursive, deterministic redaction applied before cache/model/API boundaries."""

from __future__ import annotations

import hashlib
import re
from typing import Any

from app.core.redaction_hooks import RedactionContext, RedactionHookPipeline
from app.domain.enums import EvidenceClassification


class Redactor:
    def __init__(self, config: dict[str, Any], *, policy_name: str = "default") -> None:
        policies = config.get("policies", {})
        self.policy = policies.get(policy_name) or policies.get("default") or {}
        keys = self.policy.get("sensitive_keys", [])
        self._sensitive = {str(key).lower().replace("-", "_") for key in keys}
        self._hash_keys = {str(key).lower() for key in self.policy.get("hash_keys", [])}
        self._placeholder = str(self.policy.get("placeholder", "[REDACTED]"))
        self._max_string = int(self.policy.get("max_string_chars", 12000))
        self._patterns = [re.compile(str(item["regex"])) for item in self.policy.get("text_patterns", [])]

    @property
    def classification(self) -> EvidenceClassification:
        value = str(self.policy.get("classification", "internal"))
        try:
            return EvidenceClassification(value)
        except ValueError:
            return EvidenceClassification.INTERNAL

    def redact(self, value: Any, *, key: str = "") -> Any:
        normalised_key = key.lower().replace("-", "_")
        if normalised_key in self._sensitive or any(
            marker in normalised_key for marker in ("password", "secret", "private_key", "access_token")
        ):
            return self._placeholder
        if normalised_key in self._hash_keys and value not in (None, ""):
            digest = hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:16]
            return f"[HASHED:{digest}]"
        if isinstance(value, dict):
            return {str(item_key): self.redact(item, key=str(item_key)) for item_key, item in value.items()}
        if isinstance(value, list):
            return [self.redact(item, key=key) for item in value]
        if isinstance(value, tuple):
            return [self.redact(item, key=key) for item in value]
        if isinstance(value, str):
            text = value
            for pattern in self._patterns:
                text = pattern.sub(self._placeholder, text)
            if len(text) > self._max_string:
                text = text[: self._max_string] + "…[TRUNCATED]"
            return text
        return value


class RuleEngineRedactionHook:
    """Rule-engine redaction hook backed by YAML redaction policies."""

    def __init__(self, config: dict[str, Any]) -> None:
        self._config = config
        self._cache: dict[str, Redactor] = {}

    def for_policy(self, policy_name: str = "default") -> Redactor:
        if policy_name not in self._cache:
            self._cache[policy_name] = Redactor(self._config, policy_name=policy_name)
        return self._cache[policy_name]

    def classification_for(self, policy_name: str = "default") -> EvidenceClassification:
        return self.for_policy(policy_name).classification

    def apply(self, value: Any, *, context: RedactionContext, key: str = "") -> Any:
        return self.for_policy(context.policy_name).redact(value, key=key)


def build_default_redaction_pipeline(config: dict[str, Any]) -> RedactionHookPipeline:
    pipeline = RedactionHookPipeline()
    pipeline.register(RuleEngineRedactionHook(config))
    return pipeline


__all__ = ["Redactor", "RuleEngineRedactionHook", "build_default_redaction_pipeline"]
