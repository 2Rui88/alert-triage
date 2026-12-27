"""Recursive, deterministic redaction applied before cache/model/API boundaries."""

from __future__ import annotations

import hashlib
import re
from typing import Any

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


__all__ = ["Redactor"]
