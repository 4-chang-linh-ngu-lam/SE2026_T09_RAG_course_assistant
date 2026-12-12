import asyncio
import json

import pytest
from pydantic import ValidationError
from rag.generation.contracts.evidence import evidence_items
from rag.generation.pipeline import GroundedTaskPipeline
from rag.generation.tasks.qa.quick import answer_quick

from app.config import Settings
from app.runtime.rag_runtime import RagRuntime
from app.runtime.testing_generator import ControlledTestingGenerator


def _testing_settings(**overrides):
    values = {
        "lumi_environment": "testing",
        "ai_environment": "testing",
        "ai_testing_controlled_generator_enabled": True,
        "llama_mode": "disabled",
        "llm_api_base": None,
        "llm_api_key": None,
        "llm_api_key_file": None,
    }
    values.update(overrides)
    return Settings(**values)


def test_controlled_provider_is_explicit_keyless_and_does_not_construct_openrouter(monkeypatch):
    def fail_if_instantiated(*_args, **_kwargs):
        raise AssertionError("controlled Testing must not instantiate the external provider")

    monkeypatch.setattr("app.runtime.rag_runtime.OpenAICompatibleGenerator", fail_if_instantiated)
    settings = _testing_settings()
    runtime = RagRuntime(settings)
    try:
        pipeline = runtime.pipeline()
        assert isinstance(pipeline.generator, ControlledTestingGenerator)
        assert pipeline.generator.identity["adapter"] == "testing-controlled-grounded-generator-v1"
        assert settings.llm_api_base is None
        assert settings.llm_api_key is None
    finally:
        asyncio.run(runtime.close())


@pytest.mark.parametrize(
    "overrides",
    [
        {"lumi_environment": "production", "ai_environment": "service"},
        {"lumi_environment": "testing", "ai_environment": "service"},
    ],
)
def test_production_or_service_configuration_cannot_activate_testing_provider(overrides):
    with pytest.raises(ValidationError, match="Testing"):
        _testing_settings(**overrides)


@pytest.mark.parametrize(
    "override",
    [
        {"lumi_environment": "production", "ai_environment": "service", "ai_testing_generator_fault_mode": "error"},
        {"lumi_environment": "production", "ai_environment": "service", "ai_testing_generator_latency_ms": 50},
        {"lumi_environment": "production", "ai_environment": "service", "ai_testing_recovery_delay_seconds": 1},
    ],
)
def test_testing_controls_are_rejected_outside_testing(override):
    values = {"ai_testing_controlled_generator_enabled": False, "llama_mode": "disabled"}
    values.update(override)

    with pytest.raises(ValidationError, match="available only in the isolated Testing environment"):
        Settings(**values)


def test_controlled_provider_returns_deterministic_citation_through_actual_quick_pipeline():
    record_text = "The synthetic source says version two identifies option A as the answer."
    record = {
        "id": "chunk-1",
        "source_id": "immutable-version-2",
        "text": record_text,
        "title": "Synthetic test notes",
        "section_path": ["Synthetic test notes"],
        "source_spans": [{
            "start": 0,
            "end": len(record_text),
            "source_start": 0,
            "source_end": len(record_text),
        }],
    }
    pipeline = GroundedTaskPipeline(ControlledTestingGenerator())

    result = answer_quick(
        pipeline,
        question="What does the synthetic source state?",
        evidence=evidence_items([record]),
        use_sentence_ids=True,
        judge=True,
    )

    assert result["status"] == "answered"
    assert result["semantic_grounding_verified"] == "model_judge"
    assert result["claims"][0]["evidence"][0]["source_id"] == "immutable-version-2"
    assert result["claims"][0]["evidence"][0]["quote"] == record_text


def test_controlled_provider_rejects_missing_or_unsupported_generation_context():
    provider = ControlledTestingGenerator()
    system = {"role": "system", "content": "test"}
    empty_payload = [system, {"role": "user", "content": '{"task":"qa.quick","evidence":[]}'}]
    wrong_task = [system, {"role": "user", "content": '{"task":"qa.step","evidence":[]}'}]

    with pytest.raises(ValueError, match="requires retrieved source evidence"):
        provider.generate(empty_payload, {}, profile=None, max_new_tokens=512, seed=1)
    with pytest.raises(ValueError, match="quick answers and quote entailment only"):
        provider.generate(wrong_task, {}, profile=None, max_new_tokens=512, seed=1)


@pytest.mark.parametrize(
    ("fault_mode", "error"),
    [("error", OSError), ("timeout", TimeoutError)],
)
def test_controlled_provider_fault_modes_fail_the_generation_call(fault_mode, error):
    provider = ControlledTestingGenerator(fault_mode=fault_mode)
    messages = [{"role": "user", "content": '{"task":"qa.quick","evidence":[]}'}]

    with pytest.raises(error):
        provider.generate(messages, {}, profile=None, max_new_tokens=512, seed=1)


def test_controlled_provider_latency_is_bounded_by_testing_settings(monkeypatch):
    calls = []
    monkeypatch.setattr("app.runtime.testing_generator.time.sleep", calls.append)
    provider = ControlledTestingGenerator(latency_ms=750)
    messages = [
        {"role": "system", "content": "testing"},
        {"role": "user", "content": json.dumps({
            "task": "qa.quick",
            "evidence": [{"id": "S1", "text": "The authorized source sentence."}],
        })},
    ]

    result = provider.generate(messages, {}, profile=None, max_new_tokens=512, seed=1)

    assert calls == [0.75]
    assert json.loads(result["text"])["claims"][0]["evidence"][0]["id"] == "S1"


def test_testing_provider_activation_rejects_coexisting_external_llm_configuration():
    with pytest.raises(ValidationError, match="forbids external LLM configuration"):
        _testing_settings(llm_api_base="https://openrouter.ai/api/v1")
