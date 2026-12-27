"""Fixture-model contract tests, kept honest about being non-production."""

from __future__ import annotations

import json

import pytest

from app.domain.enums import Complexity
from app.infra.models.contracts import ModelRequest
from app.infra.models.scripted import ScriptedModelProvider
from app.settings import load_settings


@pytest.mark.asyncio
async def test_development_script_renders_last_and_all_evidence_as_lists() -> None:
    settings = load_settings("development", environ={})
    provider = ScriptedModelProvider(settings)
    metadata = {
        "run_id": "run_script_probe",
        "service": "payment-service",
        "environment": "development",
        "last_evidence_id": "ev_last",
        "all_evidence_ids": ["ev_first", "ev_last"],
    }

    def request() -> ModelRequest:
        return ModelRequest(
            task="c2_investigation",
            system_prompt="TASK: c2_investigation",
            user_prompt="TASK: c2_investigation",
            metadata=metadata,
        )

    first = json.loads((await provider.complete(request())).content)
    assert first["action"] == "call_tool"
    second = json.loads((await provider.complete(request())).content)
    assert second["action"] == "call_tool"
    third = json.loads((await provider.complete(request())).content)
    claim = third["report"]["causal_chain"][0]
    assert claim["claim"].startswith("最近一次")
    assert claim["evidence_ids"] == ["ev_last"]
    assert third["report"]["evidence_ids"] == ["ev_first", "ev_last"]

    # Only the deterministically recognized C1 status route bypasses the scripted classifier.
    classifier = await provider.complete(
        ModelRequest(
            task="intent_classifier",
            system_prompt="TASK: intent_classifier",
            user_prompt="TASK: intent_classifier",
            metadata={"run_id": "run_script_probe"},
        )
    )
    assert json.loads(classifier.content)["complexity"] == Complexity.C2.value
