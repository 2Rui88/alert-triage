"""Strict-JSON lightweight classifier; output is advisory and never lowers guards."""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.domain.enums import Complexity, RequestType, RiskLevel
from app.infra.models.contracts import ModelPort, ModelRequest


class ClassifierOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_type: RequestType
    complexity: Complexity
    risk: RiskLevel
    scenario: str = Field(default="", max_length=100)
    confidence: float = Field(ge=0, le=1)
    needs_clarification: bool = False
    write_intent: bool = False
    clarification_question: str = Field(default="", max_length=1000)
    reasons: list[str] = Field(default_factory=list, max_length=8)


class IntentClassifier:
    def __init__(self, model: ModelPort, *, system_prompt: str, max_parse_retries: int) -> None:
        self._model = model
        self._system_prompt = system_prompt
        self._max_parse_retries = max_parse_retries

    async def classify(self, context: dict[str, Any], *, run_id: str) -> ClassifierOutput:
        feedback = ""
        for _attempt in range(self._max_parse_retries + 1):
            response = await self._model.complete(
                ModelRequest(
                    task="intent_classifier",
                    system_prompt=self._system_prompt,
                    user_prompt=(
                        "TASK: intent_classifier\n"
                        + json.dumps(context, ensure_ascii=False, default=str)
                        + ("\nPREVIOUS_OUTPUT_ERRORS:\n" + feedback if feedback else "")
                    ),
                    metadata={"run_id": run_id},
                )
            )
            try:
                parsed = json.loads(response.content)
                if not isinstance(parsed, dict):
                    raise ValueError("classifier output must be a JSON object")
                return ClassifierOutput.model_validate(parsed)
            except (json.JSONDecodeError, ValueError) as exc:
                feedback = str(exc)[:400]
        raise ValueError("Classifier output was not valid after bounded retries")


__all__ = ["ClassifierOutput", "IntentClassifier"]
