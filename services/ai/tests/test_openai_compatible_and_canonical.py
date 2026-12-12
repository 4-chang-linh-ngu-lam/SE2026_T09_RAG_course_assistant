from __future__ import annotations

import io
import json
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest
from rag.generation.openai_compatible import OpenAICompatibleGenerator
from rag.generation.pipeline import GroundedTaskPipeline

from app.common.errors import AppError
from app.config import Settings
from app.integrations.document_client import ActiveGrant
from app.modules.tutor.canonical_fallback import parse_canonical_records, rank_canonical_records
from app.runtime.openrouter_budget import OpenRouterBudget
from app.runtime.rag_runtime import RagRuntime


def _base_settings(**overrides) -> Settings:
    defaults = {
        "ai_environment": "local_dev",
        "ai_database_url": "postgresql+psycopg://postgres:postgres@localhost:5432/test_ai",
        "core_api_url": "http://127.0.0.1:8000",
        "document_mode": "disabled",
        "learning_mode": "disabled",
        "llama_mode": "disabled",
    }
    defaults.update(overrides)
    return Settings(**defaults)


def _approved_external_provider(tmp_path):
    return {
        "ai_external_provider_approved": True,
        "ai_external_provider_name": "deepseek",
        "ai_external_max_prompt_price_per_million": Decimal("0.50"),
        "ai_external_max_completion_price_per_million": Decimal("1.00"),
        "ai_external_provider_quota_verified": True,
        "ai_external_provider_rpm_limit": 1,
        "ai_external_provider_tpm_limit": 17_152,
        "ai_external_billing_safety_confirmed": True,
        "ai_index_root": tmp_path / "external-ai-index",
    }


def _local_openrouter_limits():
    return {
        "ai_openrouter_local_rate_limits_enforced": True,
        "ai_openrouter_provider_rpm_limit": 1,
        "ai_openrouter_provider_tpm_limit": 25_000,
        "ai_openrouter_max_concurrent_requests": 1,
        "ai_openrouter_max_requests_per_minute": 1,
        "ai_openrouter_billing_safety_confirmed": True,
    }


def test_external_embedding_requires_explicit_quota_and_model_configuration(tmp_path):
    values = {
        **_approved_external_provider(tmp_path),
        "llama_mode": "openai_compatible",
        "llm_api_base": "https://api.example.test/v1",
        "llm_api_key": "fixture-key",
        "ai_embedding_backend": "external",
        "ai_embedding_external_endpoint": "https://embed.example.test/v1/embeddings",
        "ai_embedding_external_api_key": "fixture-embedding-key",
        "ai_embedding_external_model": "fixture-model-v1",
        "ai_embedding_external_provider": "fixture-provider",
        "ai_embedding_external_dimensions": 16,
        "ai_embedding_external_max_request_tokens": 100,
        "ai_embedding_external_price_per_million": Decimal("0.02"),
        "ai_embedding_external_rpm_limit": 1,
        "ai_embedding_external_tpm_limit": 100,
        "ai_embedding_tokenizer_path": tmp_path / "tokenizer.json",
    }
    with pytest.raises(ValueError, match="quota must be verified"):
        _base_settings(**values)
    settings = _base_settings(**values, ai_embedding_external_quota_verified=True)
    assert settings.ai_embedding_backend == "external"
    assert "fixture-embedding-key" not in repr(settings)


def test_external_reranker_requires_verified_maximum_and_quota(tmp_path):
    values = {
        **_approved_external_provider(tmp_path),
        "llama_mode": "openai_compatible",
        "llm_api_base": "https://api.example.test/v1",
        "llm_api_key": "fixture-key",
        "ai_reranker_backend": "external",
        "ai_reranker_external_endpoint": "https://rank.example.test/rerank",
        "ai_reranker_external_api_key": "fixture-reranker-key",
        "ai_reranker_external_model": "fixture-model-v1",
        "ai_reranker_external_provider": "fixture-provider",
        "ai_reranker_external_max_request_tokens": 100,
        "ai_reranker_external_price_per_million": Decimal("0.02"),
        "ai_reranker_external_rpm_limit": 1,
        "ai_reranker_external_tpm_limit": 100,
        "ai_reranker_external_quota_verified": True,
    }
    with pytest.raises(ValueError, match="billable token maximum"):
        _base_settings(**values)
    settings = _base_settings(**values, ai_reranker_external_maximum_guaranteed=True)
    assert settings.ai_reranker_backend == "external"
    assert "fixture-reranker-key" not in repr(settings)


def test_approved_openrouter_embedding_and_reranker_share_local_rate_and_budget_caps(tmp_path):
    settings = _base_settings(
        llama_mode="openai_compatible",
        llm_api_base="https://openrouter.ai/api/v1",
        llm_api_key="sk-or-v1-fixture",
        llm_model="openai/gpt-5.5",
        ai_external_provider_approved=True,
        llm_openrouter_provider="openai/flex",
        llm_openrouter_max_prompt_price=Decimal("2.50"),
        llm_openrouter_max_completion_price=Decimal("15.00"),
        ai_index_root=tmp_path / "openrouter-index",
        **_local_openrouter_limits(),
        ai_embedding_backend="external",
        ai_embedding_external_endpoint="https://openrouter.ai/api/v1/embeddings",
        ai_embedding_external_api_key="sk-or-v1-fixture",
        ai_embedding_external_model="openai/text-embedding-3-small",
        ai_embedding_external_provider="openrouter",
        ai_embedding_external_openrouter_provider="openai",
        ai_embedding_external_dimensions=1024,
        ai_embedding_external_max_request_tokens=8192,
        ai_embedding_external_price_per_million=Decimal("0.02"),
        ai_embedding_external_quota_verified=False,
        ai_embedding_external_rpm_limit=1,
        ai_embedding_external_tpm_limit=8192,
        ai_embedding_tokenizer_encoding="cl100k_base",
        ai_reranker_backend="external",
        ai_reranker_external_endpoint="https://openrouter.ai/api/v1/rerank",
        ai_reranker_external_api_key="sk-or-v1-fixture",
        ai_reranker_external_model="cohere/rerank-5-fast",
        ai_reranker_external_provider="openrouter",
        ai_reranker_external_openrouter_provider="cohere",
        ai_reranker_external_max_request_tokens=8192,
        ai_reranker_external_price_per_million=Decimal("0.02"),
        ai_reranker_external_quota_verified=False,
        ai_reranker_external_maximum_guaranteed=True,
        ai_reranker_external_rpm_limit=1,
        ai_reranker_external_tpm_limit=8192,
    )

    assert settings.ai_openrouter_local_rate_limits_enforced is True
    assert settings.ai_embedding_external_openrouter_provider == "openai"
    assert settings.ai_reranker_external_openrouter_provider == "cohere"
    assert "sk-or-v1-fixture" not in repr(settings)


def test_mistral_ocr_uses_shared_openrouter_key_and_pinned_model(tmp_path):
    settings = _base_settings(
        llama_mode="openai_compatible",
        llm_api_base="https://openrouter.ai/api/v1",
        llm_api_key="sk-or-v1-fixture",
        llm_model="openai/gpt-5.5",
        ai_external_provider_approved=True,
        llm_openrouter_provider="openai/flex",
        llm_openrouter_max_prompt_price=Decimal("2.50"),
        llm_openrouter_max_completion_price=Decimal("15.00"),
        ai_index_root=tmp_path / "index",
        ai_ocr_backend="external",
        ai_ocr_external_auth_mode="api_key",
        ai_ocr_external_api_key="sk-or-v1-fixture",
        ai_ocr_external_endpoint="https://openrouter.ai/api/v1/chat/completions",
        ai_ocr_external_model="mistralai/mistral-small-3.2-24b-instruct",
        ai_ocr_external_provider="openrouter",
        ai_ocr_external_price_per_page_usd=Decimal("0.0023192"),
        ai_ocr_external_quota_verified=False,
        ai_ocr_external_billing_safety_confirmed=True,
        ai_ocr_external_maximum_price_guaranteed=True,
        ai_ocr_external_rpm_limit=1,
        **_local_openrouter_limits(),
    )

    assert settings.ai_ocr_external_auth_mode == "api_key"
    assert settings.ai_ocr_external_provider == "openrouter"
    assert settings.ai_ocr_external_api_key is not None
    assert settings.ai_openrouter_local_rate_limits_enforced is True

    with pytest.raises(ValueError, match="pinned Mistral model and DeepInfra route"):
        _base_settings(
            llama_mode="openai_compatible",
            llm_api_base="https://openrouter.ai/api/v1",
            llm_api_key="sk-or-v1-fixture",
            llm_model="openai/gpt-5.5",
            ai_external_provider_approved=True,
            llm_openrouter_provider="openai/flex",
            llm_openrouter_max_prompt_price=Decimal("2.50"),
            llm_openrouter_max_completion_price=Decimal("15.00"),
            ai_index_root=tmp_path / "index",
            ai_ocr_backend="external",
            ai_ocr_external_auth_mode="api_key",
            ai_ocr_external_api_key="sk-or-v1-fixture",
            ai_ocr_external_endpoint="https://api.mistral.ai/v1/ocr",
            ai_ocr_external_model="mistral-ocr-latest",
            ai_ocr_external_provider="mistral",
            ai_ocr_external_price_per_page_usd=Decimal("0.0023192"),
            ai_ocr_external_quota_verified=True,
            ai_ocr_external_billing_safety_confirmed=True,
            ai_ocr_external_maximum_price_guaranteed=True,
            ai_ocr_external_rpm_limit=1,
            **_local_openrouter_limits(),
        )


def test_openai_compatible_settings_require_base_key_and_explicit_provider_approval(tmp_path):
    with pytest.raises(ValueError, match="LLM_API_BASE and LLM_API_KEY"):
        _base_settings(llama_mode="openai_compatible")
    with pytest.raises(ValueError, match="not been approved"):
        _base_settings(
            llama_mode="openai_compatible",
            llm_api_base="https://api.deepseek.com",
            llm_api_key="sk-test-secret",
            llm_model="deepseek-chat",
        )
    settings = _base_settings(
        llama_mode="openai_compatible",
        llm_api_base="https://api.deepseek.com",
        llm_api_key="sk-test-secret",
        llm_model="deepseek-chat",
        **_approved_external_provider(tmp_path),
    )
    assert settings.llama_mode == "openai_compatible"
    assert settings.llm_model == "deepseek-chat"


def test_openrouter_settings_load_secret_file_and_require_budget_caps(tmp_path):
    secret_file = tmp_path / "openrouter.key"
    secret_file.write_text("sk-or-v1-" + "a" * 64, encoding="ascii")
    settings = _base_settings(
        llama_mode="openai_compatible",
        llm_api_base="https://openrouter.ai/api/v1",
        llm_api_key_file=secret_file,
        llm_model="openai/gpt-5.5",
        ai_external_provider_approved=True,
        llm_openrouter_provider="openai/flex",
        llm_openrouter_max_prompt_price=Decimal("2.50"),
        llm_openrouter_max_completion_price=Decimal("15.00"),
        llm_context_tokens=16_384,
        ai_openrouter_budget_usd=Decimal("2.50"),
        ai_index_root=tmp_path / "index",
        **_local_openrouter_limits(),
    )
    assert settings.llm_api_key.get_secret_value() == "sk-or-v1-" + "a" * 64
    assert "a" * 64 not in repr(settings)

    with pytest.raises(ValueError, match="per-token price caps"):
        _base_settings(
            llama_mode="openai_compatible",
            llm_api_base="https://openrouter.ai/api/v1",
            llm_api_key_file=secret_file,
            llm_model="openai/gpt-5.5",
            ai_external_provider_approved=True,
            llm_openrouter_provider="openai/flex",
            ai_index_root=tmp_path / "index",
        )


def test_openrouter_settings_refuse_model_provider_or_ephemeral_budget_substitution(tmp_path):
    base = {
        "llama_mode": "openai_compatible",
        "llm_api_base": "https://openrouter.ai/api/v1",
        "llm_api_key": "sk-or-v1-" + "d" * 64,
        "llm_model": "openai/gpt-5.5",
        "ai_external_provider_approved": True,
        "llm_openrouter_provider": "openai/flex",
        "llm_openrouter_max_prompt_price": Decimal("2.50"),
        "llm_openrouter_max_completion_price": Decimal("15.00"),
        "ai_openrouter_budget_usd": Decimal("2.50"),
        "ai_index_root": tmp_path / "persistent-index",
        **_local_openrouter_limits(),
    }
    for overrides in (
        {"llm_model": "openai/gpt-5.4"},
        {"llm_openrouter_provider": "openai"},
        {"ai_openrouter_budget_path": tmp_path / "ephemeral.sqlite3"},
    ):
        with pytest.raises(ValueError):
            _base_settings(**(base | overrides))


@pytest.mark.parametrize(
    ("base", "model", "provider"),
    [
        ("https://api.deepseek.com", "deepseek-chat", None),
        ("https://openrouter.ai/api/v1", "deepseek/deepseek-v4.1-flash-1017", "deepinfra"),
    ],
)
def test_openai_compatible_generator_pipeline_roundtrip(base, model, provider):
    captured: dict = {}

    class FakeResponse(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    class FakeOpener:
        def open(self, request, timeout=None):
            captured["url"] = request.full_url
            captured["auth"] = request.get_header("Authorization")
            captured["body"] = json.loads(request.data.decode("utf-8"))
            captured["timeout"] = timeout
            body = json.dumps(
                {
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {"content": json.dumps({"answer": "ok"})},
                        }
                    ],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                }
            ).encode("utf-8")
            return FakeResponse(body)

    gen = OpenAICompatibleGenerator(
        base,
        "sk-test-123",
        model=model,
        openrouter_provider=provider,
        context_tokens=4096,
        max_new_tokens=512,
        output_ceiling=768,
    )
    gen.opener = FakeOpener()
    assert "sk-test-123" not in json.dumps(gen.identity)
    assert gen.identity["model"] == model

    pipeline = GroundedTaskPipeline(gen)
    assert pipeline.generator is gen
    schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["answer"],
        "properties": {"answer": {"type": "string"}},
    }
    raw = gen.generate(
        [{"role": "system", "content": "Be concise."}, {"role": "user", "content": "Hi"}],
        schema,
    )
    assert raw["finish_reason"] == "stop"
    assert json.loads(raw["text"]) == {"answer": "ok"}
    assert captured["url"] == f"{base}/chat/completions"
    assert captured["auth"] == "Bearer sk-test-123"
    assert captured["body"]["response_format"] == {"type": "json_object"}
    if provider is None:
        assert "provider" not in captured["body"]
    else:
        assert captured["body"]["provider"] == {"only": [provider], "allow_fallbacks": False}
    assert "JSON Schema" in captured["body"]["messages"][0]["content"]


def test_direct_external_provider_budget_uses_token_usage_and_pinned_identity():
    class Budget:
        def __init__(self):
            self.reservations = []
            self.settlements = []

        def reserve(self, **values):
            self.reservations.append(values)
            return "reservation-1"

        def settle(self, reservation_id, usage, *, provider):
            self.settlements.append((reservation_id, usage, provider))

        def reject(self, reservation_id, *, status_code):
            raise AssertionError((reservation_id, status_code))

        def mark_unknown(self, reservation_id, *, reason):
            raise AssertionError((reservation_id, reason))

    budget = Budget()
    generator = OpenAICompatibleGenerator(
        "https://api.example.test/v1",
        "test-key",
        model="test-model",
        context_tokens=2048,
        max_new_tokens=64,
        output_ceiling=128,
        external_provider="test-provider",
        external_max_price={"prompt": 0.50, "completion": 1.00},
        budget_guard=budget,
    )
    generator._http_client.close()

    def respond(request):
        assert request.headers["Authorization"] == "Bearer test-key"
        assert "provider" not in json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"content": '{"answer":"grounded"}'}, "finish_reason": "stop"}
                ],
                "usage": {"prompt_tokens": 100, "completion_tokens": 20},
            },
        )

    generator._http_client = httpx.Client(transport=httpx.MockTransport(respond))
    try:
        result = generator.generate(
            [{"role": "user", "content": "question"}],
            {"type": "object", "properties": {"answer": {"type": "string"}}},
        )
    finally:
        generator.close()
    assert result["finish_reason"] == "stop"
    assert json.loads(result["text"]) == {"answer": "grounded"}
    assert budget.reservations[0]["provider"] == "test-provider"
    assert budget.settlements[0][0] == "reservation-1"
    assert budget.settlements[0][1]["cost"] == "0.00007"
    assert budget.settlements[0][2] == "test-provider"


@pytest.mark.anyio
async def test_rag_runtime_openai_compatible_probe_and_pipeline(tmp_path):
    settings = _base_settings(
        llama_mode="openai_compatible",
        llm_api_base="https://api.deepseek.com",
        llm_api_key="sk-test-secret",
        llm_model="deepseek-chat",
        **_approved_external_provider(tmp_path),
    )
    runtime = RagRuntime(settings, openrouter_budget=OpenRouterBudget(
        tmp_path / "external-ai-index" / "budget.sqlite3",
        budget_usd=settings.ai_external_budget_usd,
        prompt_price_per_million=settings.ai_external_max_prompt_price_per_million,
        completion_price_per_million=settings.ai_external_max_completion_price_per_million,
        max_concurrent_requests=settings.ai_external_max_concurrent_requests,
        max_requests_per_minute=settings.ai_external_max_requests_per_minute,
        provider_quota_verified=settings.ai_external_provider_quota_verified,
        provider_rpm_limit=settings.ai_external_provider_rpm_limit,
        provider_tpm_limit=settings.ai_external_provider_tpm_limit,
        billing_safety_confirmed=settings.ai_external_billing_safety_confirmed,
    ))

    def model_catalog(request):
        assert request.url.path == "/models"
        assert request.headers["Authorization"] == "Bearer sk-test-secret"
        return httpx.Response(200, json={"data": [{"id": "deepseek-chat"}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(model_catalog)) as client:
        assert await runtime.probe_llama(client) == "connected"
    for code in (401, 503, 404, 405):

        def fail(_request, status=code):
            return httpx.Response(status)

        async with httpx.AsyncClient(transport=httpx.MockTransport(fail)) as client:
            if code in {404, 405}:
                assert await runtime.probe_llama(client) == "configured"
            else:
                with pytest.raises(AppError) as unavailable:
                    await runtime.probe_llama(client)
                assert unavailable.value.status_code == 503
    pipe = runtime.pipeline()
    assert pipe.generator.model == "deepseek-chat"

    disabled_runtime = RagRuntime(_base_settings(llama_mode="disabled"))
    with pytest.raises(AppError) as exc:
        disabled_runtime.pipeline()
    assert exc.value.status_code == 503


@pytest.mark.anyio
async def test_openrouter_readiness_checks_exact_model_provider_and_price_caps(tmp_path):
    settings = _base_settings(
        llama_mode="openai_compatible",
        llm_api_base="https://openrouter.ai/api/v1",
        llm_api_key="sk-or-v1-" + "b" * 64,
        llm_model="openai/gpt-5.5",
        ai_external_provider_approved=True,
        llm_openrouter_provider="openai/flex",
        llm_openrouter_max_prompt_price=Decimal("2.50"),
        llm_openrouter_max_completion_price=Decimal("15.00"),
        llm_context_tokens=16_384,
        ai_openrouter_budget_usd=Decimal("2.50"),
        ai_index_root=tmp_path / "index",
        **_local_openrouter_limits(),
    )
    budget = OpenRouterBudget(
        tmp_path / "index" / "budget.sqlite3",
        budget_usd=settings.ai_openrouter_budget_usd,
        prompt_price_per_million=settings.llm_openrouter_max_prompt_price,
        completion_price_per_million=settings.llm_openrouter_max_completion_price,
        max_concurrent_requests=1,
        max_requests_per_minute=1,
        local_rate_limits_enforced=True,
        provider_rpm_limit=1,
        provider_tpm_limit=25_000,
        billing_safety_confirmed=True,
    )
    runtime = RagRuntime(settings, openrouter_budget=budget)

    def endpoint(request):
        assert request.url.path == "/api/v1/models/openai/gpt-5.5/endpoints"
        assert request.headers["Authorization"] == "Bearer sk-or-v1-" + "b" * 64
        return httpx.Response(
            200,
            json={
                "data": {
                    "endpoints": [
                        {
                            "tag": "openai/flex",
                            "pricing": {"prompt": "0.0000025", "completion": "0.000015"},
                            "supported_parameters": ["structured_outputs"],
                            "max_prompt_tokens": 922_000,
                            "max_completion_tokens": 128_000,
                        }
                    ]
                }
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(endpoint)) as client:
        assert await runtime.probe_llama(client) == "connected"
    await runtime.close()


@pytest.mark.anyio
async def test_openrouter_readiness_fails_closed_when_pinned_provider_is_absent(tmp_path):
    settings = _base_settings(
        llama_mode="openai_compatible",
        llm_api_base="https://openrouter.ai/api/v1",
        llm_api_key="sk-or-v1-" + "c" * 64,
        llm_model="openai/gpt-5.5",
        ai_external_provider_approved=True,
        llm_openrouter_provider="openai/flex",
        llm_openrouter_max_prompt_price=Decimal("2.50"),
        llm_openrouter_max_completion_price=Decimal("15.00"),
        llm_context_tokens=16_384,
        ai_openrouter_budget_usd=Decimal("2.50"),
        ai_index_root=tmp_path / "index",
        **_local_openrouter_limits(),
    )
    budget = OpenRouterBudget(
        tmp_path / "index" / "budget.sqlite3",
        budget_usd=settings.ai_openrouter_budget_usd,
        prompt_price_per_million=settings.llm_openrouter_max_prompt_price,
        completion_price_per_million=settings.llm_openrouter_max_completion_price,
        max_concurrent_requests=1,
        max_requests_per_minute=1,
        local_rate_limits_enforced=True,
        provider_rpm_limit=1,
        provider_tpm_limit=25_000,
        billing_safety_confirmed=True,
    )
    runtime = RagRuntime(settings, openrouter_budget=budget)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(200, json={"data": {"endpoints": []}})
        )
    ) as client:
        with pytest.raises(AppError) as unavailable:
            await runtime.probe_llama(client)
    assert unavailable.value.status_code == 503
    await runtime.close()


def test_canonical_fallback_parses_and_prioritizes_requested_page():
    grant = ActiveGrant(
        document_id=uuid4(),
        document_version_id=uuid4(),
        source_id="src-1",
    )
    artifact = {
        "schema_version": "idp-canonical-1",
        "pages": [
            {
                "page_number": 1,
                "blocks": [{"type": "Paragraph", "text": "Giới thiệu chương 1 về đạo hàm."}],
            },
            {
                "page_number": 141,
                "blocks": [
                    {
                        "type": "Paragraph",
                        "text": "Trang 141 trình bày bài tập phương trình vi phân cấp hai.",
                    }
                ],
            },
        ],
    }
    records = parse_canonical_records(grant, artifact, document_name="phương trình vi phân")
    assert len(records) == 2
    ranked = rank_canonical_records(
        records,
        "Mình đang đọc phương trình vi phân, trang 141. Hãy hướng dẫn mình hiểu trang này.",
        limit=1,
    )
    assert ranked[0]["page"] == 141
    assert ranked[0]["document_name"] == "phương trình vi phân"


def test_openai_compatible_snaps_partial_quote_to_schema_enum():
    from rag.generation.openai_compatible import _normalize_response_json

    schema = {
        "type": "object",
        "properties": {
            "claims": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "evidence": {
                            "type": "array",
                            "items": {
                                "oneOf": [
                                    {
                                        "type": "object",
                                        "properties": {
                                            "id": {"const": "S1"},
                                            "quote": {
                                                "type": "string",
                                                "enum": [
                                                    "12\nChương 1. Các bài toán dẫn đến phương trình vi phân"
                                                ],
                                            },
                                        },
                                    }
                                ]
                            },
                        }
                    },
                },
            }
        },
    }
    raw = json.dumps(
        {
            "claims": [
                {
                    "text": "Chương 1 giới thiệu phương trình vi phân.",
                    "basis": "source",
                    "evidence": [
                        {"id": "S1", "quote": "Chương 1. Các bài toán dẫn đến phương trình vi phân"}
                    ],
                }
            ]
        },
        ensure_ascii=False,
    )
    normalized = json.loads(_normalize_response_json(raw, schema))
    assert (
        normalized["claims"][0]["evidence"][0]["quote"]
        == "12\nChương 1. Các bài toán dẫn đến phương trình vi phân"
    )


@pytest.mark.anyio
async def test_canonical_artifact_fails_closed_without_document_contract():
    from app.integrations.document_client import HttpDocumentClient
    from app.modules.tutor.canonical_fallback import resolve_canonical_page

    requests: list[httpx.Request] = []
    doc_id, ver_id = uuid4(), uuid4()

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"schema_version": "idp-canonical-1", "pages": []})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://document.test"
    ) as client:
        doc_client = HttpDocumentClient(
            client,
            _base_settings(
                document_mode="http",
                document_api_url="http://document.test",
            ),
        )
        grant = ActiveGrant(document_id=doc_id, document_version_id=ver_id, source_id=str(ver_id))
        with pytest.raises(AppError) as blocked:
            await doc_client.canonical_artifact(grant, "corr-1")
        assert blocked.value.status_code == 503
        assert requests == []

        records = [
            {"page": 1, "text": "Bìa giáo trình"},
            {"page": 7, "text": "Phóng xạ là hiện tượng một số hạt nhân nguyên tử không bền."},
        ]
        assert resolve_canonical_page(records, "hạt nhân nguyên tử không bền", []) == 7


def test_fit_quotable_evidence_stays_under_snippet_budget():
    from rag.citations.source_quotes import source_quote_enums

    from app.modules.tutor.canonical_fallback import fit_quotable_evidence

    grant = ActiveGrant(
        document_id=uuid4(),
        document_version_id=uuid4(),
        source_id="src-budget",
    )
    pages = [
        {
            "page_number": p,
            "blocks": [
                {
                    "type": "Paragraph",
                    "text": "; ".join(f"Mệnh đề {p}.{i} về phóng xạ hạt nhân" for i in range(60)),
                }
            ],
        }
        for p in range(7, 13)
    ]
    records = parse_canonical_records(grant, {"schema_version": "idp-canonical-1", "pages": pages})
    assert len(records) >= 6
    fitted = fit_quotable_evidence(records)
    assert len(fitted) >= 1
    assert fitted[0]["record"]["page"] == 7
    enums = source_quote_enums(fitted)
    assert "S1" in enums


@pytest.mark.anyio
async def test_citation_location_revalidates_exact_document_scope(service_auth):
    from types import SimpleNamespace

    from app.integrations.document_client import GrantSnapshot, HttpDocumentClient
    from app.modules.tutor.generation import locate_citations
    from app.modules.tutor.streaming import TurnResult

    doc_id, ver_id = uuid4(), uuid4()
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.url.path == "/internal/v1/rag-scope/validate"
        assert request.method == "POST"
        return httpx.Response(200, json={"valid": True, "invalid_documents": []})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://document.test"
    ) as client:
        settings = service_auth.settings(
            document_mode="http", document_api_url="http://document.test"
        )
        doc_client = HttpDocumentClient(client, settings)
        grant = ActiveGrant(
            document_id=doc_id,
            document_version_id=ver_id,
            source_id=str(ver_id),
            index_ref="generation-v1",
        )
        runtime = RagRuntime(_base_settings())
        services = SimpleNamespace(document=doc_client, runtime=runtime, correlation_id="corr-loc")
        class_id, school_id = uuid4(), uuid4()
        snapshot = GrantSnapshot(class_id=class_id, school_id=school_id, grants=(grant,))
        turn = TurnResult(
            rendered={
                "claims": [
                    {
                        "citations": [
                            {
                                "source_id": str(ver_id),
                                "quote": "q1",
                                "source_spans": [{"start": 0, "end": 5}],
                            },
                            {
                                "source_id": str(ver_id),
                                "quote": "q2",
                                "source_spans": [{"start": 10, "end": 20}],
                            },
                        ]
                    }
                ]
            }
        )
        await locate_citations(services, turn, snapshot)  # type: ignore[arg-type]
        cite = turn.rendered["claims"][0]["citations"][0]
        assert cite["document_id"] == str(doc_id)
        assert cite["location"] == {"document_name": "Tài liệu lớp học"}
        assert len(requests) == 2


def test_rag_runtime_lru_bounds_and_targeted_quiz_fact_eviction():
    runtime = RagRuntime(_base_settings())
    versions = [uuid4() for _ in range(runtime.MAX_CACHED_CANONICAL + 3)]
    for idx, ver in enumerate(versions):
        runtime.store_canonical_records(ver, [{"page": 1, "text": f"doc {idx}"}])
    assert not runtime.has_canonical_records(versions[0])
    assert runtime.has_canonical_records(versions[-1])

    v_a, v_b = uuid4(), uuid4()
    runtime.update_quiz_facts(
        {"fact:a": [{"statement": "A"}], "fact:b": [{"statement": "B"}]},
        version_by_key={"fact:a": v_a, "fact:b": v_b},
    )
    runtime.evict_canonical_records(v_a)
    assert "fact:a" not in runtime.snapshot_quiz_facts()
    assert runtime.snapshot_quiz_facts({"fact:b"}) == {"fact:b": [{"statement": "B"}]}
