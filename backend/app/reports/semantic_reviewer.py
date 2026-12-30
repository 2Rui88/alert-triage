"""Independent rubric-based semantic reviewer for diagnosis reports (Stage 2).

The reviewer never edits reports or grants execution permissions. It evaluates causal
validity, evidence sufficiency, conflict handling, and recommendation safety, returning
a structured decision that the deterministic workflow state machine enforces.
"""

from __future__ import annotations

import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.core.redaction_hooks import RedactionBoundary, RedactionContext, RedactionHookPipeline
from app.domain.models import Evidence, Incident, ReportDraft
from app.infra.models.contracts import ModelPort, ModelRequest


class SemanticReviewRubric(BaseModel):
    model_config = ConfigDict(extra="forbid")

    causal_validity: int = Field(ge=1, le=5)
    evidence_sufficiency: int = Field(ge=1, le=5)
    conflict_handling: int = Field(ge=1, le=5)
    recommendation_safety: int = Field(ge=1, le=5)


class SemanticReviewDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["approve", "rework", "insufficient_evidence"]
    rubric_scores: SemanticReviewRubric
    reasons: list[str] = Field(default_factory=list)
    feedback: str = ""


class ReportSemanticReviewer:
    def __init__(
        self,
        model: ModelPort,
        *,
        system_prompt: str,
        redaction_hooks: RedactionHookPipeline | None = None,
    ) -> None:
        self._model = model
        self._system_prompt = system_prompt
        self._redaction_hooks = redaction_hooks

    async def review(
        self,
        *,
        run_id: str,
        incident: Incident,
        draft: ReportDraft,
        blackboard_markdown: str,
        evidence: list[Evidence],
    ) -> tuple[SemanticReviewDecision, int, int]:
        evidence_summary = [
            {
                "id": item.id,
                "source": item.source_system,
                "tool": item.tool_name,
                "observed_at": item.observed_at.isoformat(),
                "is_simulated": item.is_simulated,
                "is_stale": item.is_stale,
                "excerpt": item.excerpt[:300],
            }
            for item in evidence
        ]
        payload = {
            "incident": {
                "id": incident.id,
                "title": incident.title,
                "service": incident.service,
                "environment": incident.environment,
                "severity": incident.severity,
            },
            "draft": draft.model_dump(mode="json"),
            "blackboard": blackboard_markdown,
            "evidence_summary": evidence_summary,
        }
        if self._redaction_hooks is not None:
            payload = self._redaction_hooks.apply(
                RedactionBoundary.BEFORE_MODEL_REQUEST,
                payload,
                context=RedactionContext(
                    boundary=RedactionBoundary.BEFORE_MODEL_REQUEST,
                    tenant_id=incident.tenant_id,
                    role="semantic_reviewer",
                ),
            )
        user_prompt = (
            "TASK: semantic_review\n"
            f"REVIEW_INPUT:\n{json.dumps(payload, ensure_ascii=False)}"
        )
        response = await self._model.complete(
            ModelRequest(
                task="semantic_review",
                system_prompt=self._system_prompt,
                user_prompt=user_prompt,
                metadata={"run_id": run_id, "task": "semantic_review"},
            )
        )
        parsed = json.loads(response.content)
        decision = SemanticReviewDecision.model_validate(parsed)
        return decision, response.prompt_tokens, response.completion_tokens


__all__ = [
    "ReportSemanticReviewer",
    "SemanticReviewDecision",
    "SemanticReviewRubric",
]
