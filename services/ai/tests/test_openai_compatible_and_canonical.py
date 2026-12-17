from __future__ import annotations

import asyncio
import io
import json
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
from rag.generation.contracts.errors import TransientGenerationError
from rag.generation.openai_compatible import OpenAICompatibleGenerator
from rag.generation.pipeline import GroundedTaskPipeline
from rag.serving.circuit_breaker import CircuitOpenError, ServingCircuitBreaker

from app.common.errors import AppError
from app.config import Settings
from app.integrations.document_client import ActiveGrant, GrantSnapshot
from app.modules.tutor.canonical_fallback import parse_canonical_records, rank_canonical_scope
from app.modules.tutor.models import Conversation, Message, MessageRole, TutorMode
from app.modules.tutor.streaming import stream_turn
from app.runtime.rag_runtime import RagRuntime


def _base_settings(**overrides) -> Settings:
    defaults = {
        "ai_environment": "local_dev",
        "ai_database_url": "postgresql+psycopg://postgres:postgres@localhost:5432/test_ai",
        "core_api_url": "http://127.0.0.1:8000",
        "core_service_key": "core-secret",
        "document_mode": "disabled",
        "learning_mode": "disabled",
        "llama_mode": "disabled",
    }
    defaults.update(overrides)
    if defaults["llama_mode"] == "openai_compatible":
        defaults.setdefault("llm_openrouter_provider", "deepinfra")
        defaults.setdefault("llm_openrouter_service_tier", "flex")
        defaults.setdefault("llm_openrouter_max_prompt_price", "0.25")
        defaults.setdefault("llm_openrouter_max_completion_price", "1.00")
    return Settings(**defaults)


def test_openai_compatible_settings_require_base_and_key():
    with pytest.raises(ValueError, match="LLM_API_BASE and LLM_API_KEY"):
        _base_settings(llama_mode="openai_compatible")
    settings = _base_settings(
        llama_mode="openai_compatible",
        llm_api_base="https://openrouter.ai/api/v1",
        llm_api_key="sk-test-secret",
        llm_model="deepseek/deepseek-v4.1-flash",
    )
    assert settings.llama_mode == "openai_compatible"
    assert settings.llm_model == "deepseek/deepseek-v4.1-flash"


def test_openai_compatible_settings_load_key_from_secret_file(tmp_path):
    key_file = tmp_path / "openrouter.key"
    key_file.write_text("sk-mounted-secret\n", encoding="utf-8")

    settings = _base_settings(
        llama_mode="openai_compatible",
        llm_api_base="https://openrouter.ai/api/v1",
        llm_api_key_file=key_file,
    )

    assert settings.llm_api_key is not None
    assert settings.llm_api_key.get_secret_value() == "sk-mounted-secret"


def test_openai_compatible_settings_read_cloud_run_secret_file_environment(
    tmp_path, monkeypatch
):
    key_file = tmp_path / "openrouter.key"
    key_file.write_text("sk-cloud-run-secret\n", encoding="utf-8")
    monkeypatch.setenv("LLAMA_MODE", "openai_compatible")
    monkeypatch.setenv("LLM_API_BASE", "https://openrouter.ai/api/v1")
    monkeypatch.setenv("LLM_API_KEY_FILE", str(key_file))
    monkeypatch.setenv("LLM_OPENROUTER_PROVIDER", "deepinfra")
    monkeypatch.setenv("LLM_OPENROUTER_SERVICE_TIER", "flex")
    monkeypatch.setenv("LLM_OPENROUTER_MAX_PROMPT_PRICE", "0.25")
    monkeypatch.setenv("LLM_OPENROUTER_MAX_COMPLETION_PRICE", "1.00")

    settings = Settings()

    assert settings.llm_api_key is not None
    assert settings.llm_api_key.get_secret_value() == "sk-cloud-run-secret"


@pytest.mark.parametrize("contents", ["", " \n"])
def test_openai_compatible_settings_reject_empty_secret_file(tmp_path, contents):
    key_file = tmp_path / "openrouter.key"
    key_file.write_text(contents, encoding="utf-8")

    with pytest.raises(ValueError, match="non-empty secret file"):
        _base_settings(
            llama_mode="openai_compatible",
            llm_api_base="https://openrouter.ai/api/v1",
            llm_api_key_file=key_file,
        )


def test_openai_compatible_settings_reject_missing_secret_file(tmp_path):
    with pytest.raises(ValueError, match="readable UTF-8 secret file"):
        _base_settings(
            llama_mode="openai_compatible",
            llm_api_base="https://openrouter.ai/api/v1",
            llm_api_key_file=tmp_path / "missing.key",
        )


def test_openai_compatible_settings_reject_ambiguous_secret_sources(tmp_path):
    key_file = tmp_path / "openrouter.key"
    key_file.write_text("sk-mounted-secret", encoding="utf-8")

    with pytest.raises(ValueError, match="Configure only one"):
        _base_settings(
            llama_mode="openai_compatible",
            llm_api_base="https://openrouter.ai/api/v1",
            llm_api_key="sk-env-secret",
            llm_api_key_file=key_file,
        )


def test_demo_external_only_policy_fails_closed_on_local_default_configuration():
    with pytest.raises(ValueError, match="Demo inference must use external APIs"):
        _base_settings(ai_require_external_inference=True)


@pytest.mark.parametrize("ocr_backend", ["external", "disabled"])
def test_demo_external_only_policy_accepts_pinned_api_backends(tmp_path, ocr_backend):
    ocr_settings = {"ai_ocr_backend": ocr_backend}
    if ocr_backend == "external":
        ocr_settings.update(
            ai_ocr_external_endpoint="https://openrouter.ai/api/v1/chat/completions",
            ai_ocr_external_api_key="test-ocr-key",
            ai_ocr_external_model="mistralai/mistral-small-3.2-24b-instruct",
            ai_ocr_external_provider="openrouter",
        )
    settings = _base_settings(
        ai_require_external_inference=True,
        ai_index_root=tmp_path,
        ai_embedding_backend="external",
        ai_embedding_tokenizer_encoding="cl100k_base",
        ai_embedding_external_endpoint="https://openrouter.ai/api/v1/embeddings",
        ai_embedding_external_api_key="test-embedding-key",
        ai_embedding_external_model="openai/text-embedding-3-small",
        ai_embedding_external_provider="openrouter",
        ai_embedding_external_openrouter_provider="openai",
        ai_embedding_external_dimensions=1024,
        ai_embedding_external_max_request_tokens=512,
        ai_embedding_external_price_per_million="0.02",
        ai_reranker_backend="external",
        ai_reranker_external_endpoint="https://openrouter.ai/api/v1/rerank",
        ai_reranker_external_api_key="test-reranker-key",
        ai_reranker_external_model="cohere/rerank-5-fast",
        ai_reranker_external_provider="openrouter",
        ai_reranker_external_openrouter_provider="cohere",
        ai_reranker_external_max_request_tokens=2048,
        ai_reranker_external_price_per_million="0.02",
        **ocr_settings,
        llama_mode="openai_compatible",
        llm_api_base="https://openrouter.ai/api/v1",
        llm_api_key="test-llm-key",
        llm_model="openai/gpt-5.5",
        llm_openrouter_provider="openai",
        llm_openrouter_service_tier="flex",
        llm_openrouter_max_prompt_price="2.50",
        llm_openrouter_max_completion_price="15.00",
        ai_external_provider_approved=True,
        ai_openrouter_billing_safety_confirmed=True,
        ai_openrouter_local_rate_limits_enforced=True,
        ai_openrouter_provider_rpm_limit=10,
        ai_openrouter_provider_tpm_limit=250_000,
    )

    assert settings.ai_require_external_inference is True
    assert settings.ai_embedding_backend == "external"
    assert settings.ai_reranker_backend == "external"
    assert settings.ai_ocr_backend == ocr_backend


def test_rag_runtime_selects_external_embedding_and_reranker_without_network_calls():
    from rag.embedding.external_embedding import ExternalEmbedding
    from rag.search.external_reranker import ExternalReranker

    class Budget:
        pass

    runtime = RagRuntime(
        _base_settings(
            ai_index_root="indexes",
            ai_embedding_backend="external",
            ai_embedding_tokenizer_encoding="cl100k_base",
            ai_embedding_external_endpoint="https://openrouter.ai/api/v1/embeddings",
            ai_embedding_external_api_key="test-only-key",
            ai_embedding_external_model="openai/text-embedding-3-small",
            ai_embedding_external_provider="openai",
            ai_embedding_external_openrouter_provider="openai",
            ai_embedding_external_dimensions=1024,
            ai_embedding_external_max_request_tokens=512,
            ai_embedding_external_price_per_million="0.02",
            ai_reranker_backend="external",
            ai_reranker_external_endpoint="https://openrouter.ai/api/v1/rerank",
            ai_reranker_external_api_key="test-only-key",
            ai_reranker_external_model="cohere/rerank-5-fast",
            ai_reranker_external_provider="cohere",
            ai_reranker_external_openrouter_provider="cohere",
            ai_reranker_external_max_request_tokens=2048,
            ai_reranker_external_price_per_million="0.02",
            ai_external_provider_approved=True,
            ai_openrouter_billing_safety_confirmed=True,
            ai_openrouter_local_rate_limits_enforced=True,
            ai_openrouter_provider_rpm_limit=2,
            ai_openrouter_provider_tpm_limit=4096,
        ),
        external_budget=Budget(),
    )

    assert isinstance(runtime.encoder(), ExternalEmbedding)
    assert isinstance(runtime.reranker(), ExternalReranker)
    assert runtime.encoder().identity["dimension"] == 1024


@pytest.mark.parametrize(
    ("base", "model", "provider"),
    [
        ("https://api.deepseek.com", "deepseek-chat", None),
        ("https://openrouter.ai/api/v1", "deepseek/deepseek-v4.1-flash-1017", "deepinfra"),
        ("https://openrouter.ai/api/v1", "deepseek/deepseek-v4.1-flash-1017", None),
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
    if "openrouter.ai" not in base:
        assert "provider" not in captured["body"]
    elif provider is None:
        # Student prompts never go to a provider that keeps them.
        assert captured["body"]["provider"] == {"data_collection": "deny"}
    else:
        assert captured["body"]["provider"] == {
            "data_collection": "deny",
            "only": [provider],
            "allow_fallbacks": False,
        }
    assert "JSON Schema" in captured["body"]["messages"][0]["content"]


@pytest.mark.anyio
async def test_rag_runtime_openai_compatible_probe_and_pipeline():
    settings = _base_settings(
        llama_mode="openai_compatible",
        llm_api_base="https://openrouter.ai/api/v1",
        llm_api_key="sk-test-secret",
        llm_model="deepseek/deepseek-v4.1-flash",
    )
    runtime = RagRuntime(settings, external_budget=object())

    def model_catalog(request):
        assert request.url.path == "/api/v1/models"
        assert request.headers["Authorization"] == "Bearer sk-test-secret"
        return httpx.Response(
            200, json={"data": [{"id": "deepseek/deepseek-v4.1-flash"}]}
        )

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
    assert pipe.generator.model == "deepseek/deepseek-v4.1-flash"

    disabled_runtime = RagRuntime(_base_settings(llama_mode="disabled"))
    with pytest.raises(AppError) as exc:
        disabled_runtime.pipeline()
    assert exc.value.status_code == 503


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
    ranked = rank_canonical_scope(
        [records],
        "Mình đang đọc phương trình vi phân, trang 141. Hãy hướng dẫn mình hiểu trang này.",
        per_source=1,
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
async def test_canonical_artifact_uses_extended_timeout_and_resolves_page():
    from types import SimpleNamespace

    from app.integrations.document_client import GrantSnapshot, HttpDocumentClient
    from app.modules.tutor.canonical_fallback import resolve_canonical_page
    from app.modules.tutor.generation import locate_citations
    from app.modules.tutor.streaming import TurnResult

    seen_timeouts: list[float | None] = []
    doc_id, ver_id = uuid4(), uuid4()

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"schema_version": "idp-canonical-1", "pages": []})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://document.test"
    ) as client:
        orig_get = client.get

        async def wrapped_get(url, **kwargs):
            seen_timeouts.append(kwargs.get("timeout"))
            return await orig_get(url, **kwargs)

        client.get = wrapped_get  # type: ignore[method-assign]
        doc_client = HttpDocumentClient(
            client,
            _base_settings(
                document_mode="http",
                document_api_url="http://document.test",
                document_service_key="doc-secret",
            ),
        )
        grant = ActiveGrant(document_id=doc_id, document_version_id=ver_id, source_id=str(ver_id))
        doc_client._document_names[ver_id] = "phương trình vi phân"
        art = await doc_client.canonical_artifact(grant, "corr-1")
        assert art == {"schema_version": "idp-canonical-1", "pages": []}
        assert seen_timeouts == [30.0]

        records = [
            {"page": 1, "text": "Bìa giáo trình"},
            {"page": 7, "text": "Phóng xạ là hiện tượng một số hạt nhân nguyên tử không bền."},
        ]
        assert resolve_canonical_page(records, "hạt nhân nguyên tử không bền", []) == 7

        runtime = RagRuntime(_base_settings())
        runtime.store_canonical_records(ver_id, records)
        doc_client.locate = lambda *_args, **_kw: _raise_503()  # type: ignore[method-assign]
        services = SimpleNamespace(document=doc_client, runtime=runtime, correlation_id="corr-1")
        snapshot = GrantSnapshot(class_id=uuid4(), school_id=uuid4(), grants=(grant,))
        turn = TurnResult(
            rendered={
                "claims": [
                    {
                        "citations": [
                            {
                                "source_id": str(ver_id),
                                "quote": "hạt nhân nguyên tử không bền",
                                "source_spans": [{"start": 0, "end": 10}],
                            }
                        ]
                    }
                ]
            }
        )
        await locate_citations(services, turn, snapshot)  # type: ignore[arg-type]
        cite = turn.rendered["claims"][0]["citations"][0]
        assert cite["document_id"] == str(doc_id)
        assert cite["location"] == {"document_name": "phương trình vi phân", "page": 7}


async def _raise_503():
    raise AppError(503)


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
async def test_canonical_artifact_500_raises_503_while_404_returns_none_and_locate_reuses_snapshot():
    from types import SimpleNamespace

    from app.integrations.document_client import GrantSnapshot, HttpDocumentClient
    from app.modules.tutor.generation import locate_citations
    from app.modules.tutor.streaming import TurnResult

    doc_id, ver_id = uuid4(), uuid4()
    active_grant_calls = 0
    locate_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal active_grant_calls, locate_calls
        if request.url.path.endswith("/canonical"):
            if "missing" in str(request.url.path):
                return httpx.Response(404)
            return httpx.Response(500)
        if request.url.path.endswith("/active-grants"):
            active_grant_calls += 1
            return httpx.Response(200, json={"class_id": str(uuid4()), "items": []})
        if request.url.path == "/internal/test/locate":
            locate_calls += 1
            body = json.loads(request.content)
            return httpx.Response(
                200,
                json={
                    "class_id": body["class_id"],
                    "school_id": body["school_id"],
                    "document_version_id": body["document_version_id"],
                    "source_id": body["source_id"],
                    "location": {"document_name": "Giải tích", "page": 10},
                },
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://document.test"
    ) as client:
        doc_client = HttpDocumentClient(
            client,
            _base_settings(
                document_mode="http",
                document_api_url="http://document.test",
                document_service_key="doc-secret",
                document_locate_path="/internal/test/locate",
            ),
        )
        grant = ActiveGrant(document_id=doc_id, document_version_id=ver_id, source_id=str(ver_id))
        with pytest.raises(AppError) as exc:
            await doc_client.canonical_artifact(grant, "corr-500")
        assert exc.value.status_code == 503

        missing_doc = UUID("00000000-0000-0000-0000-000000000000")
        missing_grant = ActiveGrant(
            document_id=missing_doc, document_version_id=ver_id, source_id=str(ver_id)
        )
        # 404 still returns None cleanly
        client_404 = HttpDocumentClient(
            httpx.AsyncClient(
                transport=httpx.MockTransport(lambda _r: httpx.Response(404)),
                base_url="http://document.test",
            ),
            _base_settings(
                document_mode="http",
                document_api_url="http://document.test",
                document_service_key="doc-secret",
            ),
        )
        assert await client_404.canonical_artifact(missing_grant, "corr-404") is None
        await client_404.client.aclose()

        runtime = RagRuntime(_base_settings())
        services = SimpleNamespace(document=doc_client, runtime=runtime, correlation_id="corr-loc")
        snapshot = GrantSnapshot(class_id=uuid4(), school_id=uuid4(), grants=(grant,))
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
        assert locate_calls == 2
        assert active_grant_calls == 0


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


def test_openai_compatible_fallback_model_and_independent_circuit_breaker():
    requests_seen: list[dict] = []
    mode = {"primary": 429, "fallback": 200}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        requests_seen.append(body)
        if body["model"] == "primary/model":
            status = mode["primary"]
            if status >= 400:
                return httpx.Response(status, json={"error": {"message": f"status {status}"}})
            return httpx.Response(
                200,
                json={"choices": [{"finish_reason": "stop", "message": {"content": '{"answer":"p"}'}}]},
            )
        status = mode["fallback"]
        if status >= 400:
            return httpx.Response(status, json={"error": {"message": f"fallback {status}"}})
        return httpx.Response(
            200,
            json={"choices": [{"finish_reason": "stop", "message": {"content": '{"answer":"fb"}'}}]},
        )

    primary_cb = ServingCircuitBreaker(failure_threshold=2, recovery_timeout_seconds=60.0)
    fallback_cb = ServingCircuitBreaker(failure_threshold=2, recovery_timeout_seconds=60.0)
    schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["answer"],
        "properties": {"answer": {"type": "string"}},
    }
    msgs = [{"role": "system", "content": "Be concise."}, {"role": "user", "content": "Hi"}]

    with OpenAICompatibleGenerator(
        "https://openrouter.ai/api/v1",
        "sk-or-test-key",
        model="primary/model",
        openrouter_provider="deepinfra/fp8",
        fallback_model="fallback/model",
        fallback_openrouter_provider=None,
        context_tokens=4096,
        max_new_tokens=256,
        output_ceiling=512,
        circuit_breaker=primary_cb,
        fallback_circuit_breaker=fallback_cb,
    ) as gen:
        gen._http_client = httpx.Client(transport=httpx.MockTransport(handler))

        # 2 transient 429s open primary_cb while fallback_cb stays closed and succeeds without primary provider.
        res1 = gen.generate(msgs, schema, retry_transient=False)
        res2 = gen.generate(msgs, schema, retry_transient=False)
        assert json.loads(res1["text"]) == {"answer": "fb"}
        assert json.loads(res2["text"]) == {"answer": "fb"}
        assert len(requests_seen) == 4
        assert requests_seen[0]["provider"] == {
            "data_collection": "deny",
            "only": ["deepinfra/fp8"],
            "allow_fallbacks": False,
        }
        # The fallback drops the primary's pin but keeps refusing prompt-keeping providers.
        assert requests_seen[1]["provider"] == {"data_collection": "deny"}
        assert primary_cb.state == "open"
        assert fallback_cb.state == "closed"

        # Call 3: primary_cb is open, so primary HTTP call is skipped and fallback runs directly.
        before_call3 = len(requests_seen)
        res3 = gen.generate(msgs, schema, retry_transient=False)
        assert json.loads(res3["text"]) == {"answer": "fb"}
        assert len(requests_seen) - before_call3 == 1
        assert requests_seen[-1]["model"] == "fallback/model"

        # Now make fallback fail twice with 503 -> fallback_cb opens independently.
        mode["fallback"] = 503
        with pytest.raises(TransientGenerationError):
            gen.generate(msgs, schema, retry_transient=False)
        with pytest.raises(TransientGenerationError):
            gen.generate(msgs, schema, retry_transient=False)
        assert fallback_cb.state == "open"
        with pytest.raises(CircuitOpenError):
            gen.generate(msgs, schema, retry_transient=False)

    # Non-transient 400 must NOT invoke fallback.
    non_transient_calls: list[str] = []

    def handler_400(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        non_transient_calls.append(body["model"])
        return httpx.Response(400, json={"error": {"message": "bad request"}})

    with OpenAICompatibleGenerator(
        "https://openrouter.ai/api/v1",
        "sk-or-test-key",
        model="primary/model",
        openrouter_provider="deepinfra/fp8",
        fallback_model="fallback/model",
        fallback_openrouter_provider="together/fp8",
        context_tokens=4096,
        max_new_tokens=256,
        output_ceiling=512,
    ) as gen_400:
        gen_400._http_client = httpx.Client(transport=httpx.MockTransport(handler_400))
        with pytest.raises(OSError, match="HTTP 400"):
            gen_400.generate(msgs, schema, retry_transient=False)
    assert non_transient_calls == ["primary/model"]


def test_stream_turn_redacts_upstream_secret_on_unexpected_error(sqlite_db):
    school_id, class_id, user_id, conv_id = uuid4(), uuid4(), uuid4(), uuid4()
    with sqlite_db.SessionLocal.begin() as session:
        session.add(
            Conversation(
                id=conv_id,
                school_id=school_id,
                class_id=class_id,
                user_id=user_id,
                title="Kiểm tra SSE an toàn",
                default_mode=TutorMode.QUICK_QA,
            )
        )

    user = SimpleNamespace(id=user_id, school_id=school_id, roles=("STUDENT",))

    async def allow_access(*_a, **_kw):
        return SimpleNamespace(allowed=True, class_status="ACTIVE")

    async def allow_learning(*_a, **_kw):
        return None

    async def active_grants(*_a, **_kw):
        return GrantSnapshot(school_id=school_id, class_id=class_id, grants=())

    core = SimpleNamespace(check_access=allow_access)
    learning = SimpleNamespace(require_tutor_available=allow_learning)
    document = SimpleNamespace(active_grants=active_grants)
    runtime = RagRuntime(_base_settings(document_mode="disabled"))

    def crashing_generate(*_a, **_kw):
        raise RuntimeError("upstream 503 Bearer sk-or-v1-TOPSECRET999")

    async def collect_sse() -> list[bytes]:
        events = stream_turn(
            sqlite_db,
            runtime,
            core,  # type: ignore[arg-type]
            document,  # type: ignore[arg-type]
            learning,  # type: ignore[arg-type]
            user,  # type: ignore[arg-type]
            conv_id,
            "Giải thích phương trình vi phân",
            TutorMode.QUICK_QA,
            "corr-sse-secret",
            crashing_generate,
            use_history=True,
        )
        return [chunk async for chunk in events]

    chunks = asyncio.run(collect_sse())
    joined = b"".join(chunks).decode("utf-8")
    assert "FAILED" in joined
    for leaked in ("TOPSECRET999", "sk-or-v1", "Bearer"):
        assert leaked not in joined

    with sqlite_db.SessionLocal() as session:
        rows = session.query(Message).filter(Message.conversation_id == conv_id).all()
        assert any(r.role == MessageRole.ASSISTANT and r.status.value == "FAILED" for r in rows)
        serialized_db = json.dumps(
            [{"content": r.content, "rendered": r.rendered_payload_json} for r in rows],
            ensure_ascii=False,
        )
        for leaked in ("TOPSECRET999", "sk-or-v1", "Bearer"):
            assert leaked not in serialized_db

