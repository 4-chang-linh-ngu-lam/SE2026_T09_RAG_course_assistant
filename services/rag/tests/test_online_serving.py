"""Unit & FastAPI TestClient tests for Online Serving Production Layer:
  - CircuitBreaker & ResilientGenerator (concurrency 429, circuit 503, fallback, vision->text)
  - Scoped TTL ConversationStateStore (InMemoryTTL + Redis)
  - OnlineRagService & FastAPI routes (/v1/query, /v1/query/stream, /v1/serving/health, DELETE)
"""
from __future__ import annotations

import json
import threading
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from services.rag.pipeline import RagPipeline
from services.rag.retrieval.conversation_state import ConversationState
from services.rag.retrieval.global_summary import build_global_section_context
from services.rag.routes import create_app
from services.rag.serving import (
    CircuitOpenError,
    GeneratorOverloadedError,
    InMemoryTTLStateStore,
    OnlineRagService,
    RedisConversationStateStore,
    ResilientGenerator,
)


class _CharCounter:
    identity = {"version": "srv-cnt-1", "unit": "chars"}

    def count(self, text: str) -> int:
        return len(text)

    def count_messages(self, messages) -> int:
        total = 0
        for m in messages:
            c = m.get("content", "")
            if isinstance(c, str):
                total += len(c)
            elif isinstance(c, list):
                total += sum(len(b.get("text", "")) for b in c if isinstance(b, dict) and b.get("type") == "text")
        return total


class _FakeGen:
    def __init__(self, fn):
        self._fn = fn
        self.counter = _CharCounter()
        self.identity = {"version": "fake-srv-gen-1"}
        self.context_tokens = 8192
        self.max_new_tokens = 256

    def count_messages(self, messages) -> int:
        if callable(getattr(self.counter, "count_messages", None)):
            return self.counter.count_messages(messages)
        return sum(
            self.counter.count(m.get("content", ""))
            for m in messages
            if isinstance(m.get("content"), str)
        )

    def generate(self, messages, schema):
        return self._fn(messages, schema)


def _ok_edu_response(text: str = "Định luật II Newton: $F = m \\cdot a$.") -> dict:
    return {
        "finish_reason": "stop",
        "text": json.dumps({
            "status": "answered",
            "correction_note": "",
            "claims": [{"text": text, "evidence": [{"id": "S1"}]}],
            "general_knowledge_note": "",
            "clarification_question": "",
            "media_refs": [],
        }, ensure_ascii=False),
    }


def test_resilient_generator_circuit_breaker_fallback_and_vision_degradation():
    now = [100.0]

    # 1. Vision-to-text graceful degradation on upstream 503
    seen_contents = []

    def vision_503_then_text(messages, schema):
        seen_contents.append(messages[-1]["content"])
        if isinstance(messages[-1]["content"], list):
            raise RuntimeError("nim http 503")
        return _ok_edu_response("Fallback text-only ok")

    rg_vis = ResilientGenerator(_FakeGen(vision_503_then_text), failure_threshold=2, clock=lambda: now[0])
    multipart = [{"role": "user", "content": [
        {"type": "text", "text": "Hỏi về hình"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
    ]}]
    out = rg_vis.generate(multipart, {})
    assert "Fallback text-only ok" in out["text"]
    assert rg_vis.health()["vision_degradations"] == 1
    assert rg_vis.health()["circuit_breaker"]["state"] == "closed"

    # 2. Circuit breaker trips after 2 failures, fast-fails with CircuitOpenError, then half-opens
    def always_fail(messages, schema):
        raise RuntimeError("nim down")

    rg_cb = ResilientGenerator(
        _FakeGen(always_fail), failure_threshold=2, recovery_timeout_seconds=10.0, clock=lambda: now[0]
    )
    for _ in range(2):
        with pytest.raises(RuntimeError, match="nim down"):
            rg_cb.generate([{"role": "user", "content": "hi"}], {})
    assert rg_cb.breaker.snapshot()["state"] == "open"
    with pytest.raises(CircuitOpenError):
        rg_cb.generate([{"role": "user", "content": "hi"}], {})

    # With fallback configured, open circuit transparently routes to fallback
    rg_fb = ResilientGenerator(
        _FakeGen(always_fail),
        fallback=_FakeGen(lambda m, s: _ok_edu_response("From fallback model")),
        failure_threshold=1,
        clock=lambda: now[0],
    )
    res_fb = rg_fb.generate([{"role": "user", "content": "hi"}], {})
    assert "From fallback model" in res_fb["text"]
    assert rg_fb.health()["fallback_calls"] == 1

    # 3. Concurrency limiter raises GeneratorOverloadedError
    gate = threading.Event()
    started = threading.Event()

    def slow_gen(messages, schema):
        started.set()
        gate.wait(timeout=3.0)
        return _ok_edu_response()

    rg_conc = ResilientGenerator(_FakeGen(slow_gen), max_concurrency=1, acquire_timeout_seconds=0.05)
    t = threading.Thread(target=lambda: rg_conc.generate([{"role": "user", "content": "1"}], {}))
    t.start()
    started.wait(timeout=2.0)
    with pytest.raises(GeneratorOverloadedError):
        rg_conc.generate([{"role": "user", "content": "2"}], {})
    gate.set()
    t.join(timeout=2.0)
    assert rg_conc.health()["overloaded_rejects"] == 1


def test_scoped_ttl_state_stores_memory_and_redis():
    now = [1000.0]
    store = InMemoryTTLStateStore(ttl_seconds=60, max_entries=10, clock=lambda: now[0])
    st = ConversationState(summary="Định luật II Newton", entities=("Newton",), turn_count=2, last_query="F=ma?")
    store.save("t1", "userA", "conv1", st)

    # User A reads own state; User B with same conversation_id gets clean empty state!
    assert store.load("t1", "userA", "conv1").summary == "Định luật II Newton"
    assert store.load("t1", "userB", "conv1").summary == ""

    # TTL expiry clears state automatically
    now[0] += 61.0
    assert store.load("t1", "userA", "conv1").summary == ""

    # Redis store adapter with fake Redis client + corrupt JSON fail-closed
    class _FakeRedis:
        def __init__(self):
            self.data = {}
        def get(self, k):
            return self.data.get(k)
        def setex(self, k, ttl, v):
            self.data[k] = v
        def delete(self, k):
            self.data.pop(k, None)

    rclient = _FakeRedis()
    rstore = RedisConversationStateStore(rclient, ttl_seconds=120)
    rstore.save("t1", "userA", "conv1", st)
    loaded = rstore.load("t1", "userA", "conv1")
    assert loaded.entities == ("Newton",)
    assert loaded.turn_count == 2
    rclient.data["lumi:rag:conv:t1:userA:conv1"] = "{corrupt-json"
    assert rstore.load("t1", "userA", "conv1") == ConversationState()
    rstore.delete("t1", "userA", "conv1")
    assert "lumi:rag:conv:t1:userA:conv1" not in rclient.data


def test_fastapi_online_serving_endpoints_auth_sse_and_backpressure():
    children = {
        "c1": {
            "id": "c1", "source_id": "src-phys", "section_id": "s1",
            "section_path": ["Vật lí 10", "Định luật II Newton"],
            "text": "Định luật II Newton: a = F / m.",
            "source_spans": [{"start": 0, "end": 31, "source_start": 0, "source_end": 31}],
        }
    }

    class _Ret:
        def __init__(self):
            self.children = children
            self.counter = _CharCounter()
            self.identity = {"version": "srv-ret-1"}
        def retrieve(self, req, *, authorize, **_kw):
            ctx = build_global_section_context(children, ["c1"], authorize(), query=req.query, counter=self.counter, max_tokens=4096)
            return {"context": ctx, "results": [], "trace": {"mode": ctx["mode"]}}

    rg = ResilientGenerator(_FakeGen(lambda m, s: _ok_edu_response()), max_concurrency=4)
    pipe = RagPipeline(_Ret(), generator=rg, answer_policy="edu_tutor")

    def authorizer(tenant_id, user_id, class_id, scope):
        if class_id != "class_10A":
            raise PermissionError("user not enrolled in class")
        return {"c1"}

    svc = OnlineRagService(pipe, authorizer=authorizer)
    dummy_runtime = SimpleNamespace(start=lambda: None, stop=lambda: None)
    app = create_app(runtime=dummy_runtime, query_service=svc)

    # Verify routes & internal token auth dependency are registered cleanly on FastAPI app.
    routes_by_path = {getattr(r, "path", None): r for r in app.routes}
    assert "/v1/query" in routes_by_path
    assert "/v1/query/stream" in routes_by_path
    assert "/v1/serving/health" in routes_by_path
    assert "/v1/conversations/{conversation_id}" in routes_by_path

    from services.rag.routes import OnlineQueryRequest
    from services.rag.worker.auth import require_scope

    read_auth = require_scope("READ")
    with pytest.raises(HTTPException) as exc401:
        read_auth(value="")
    assert exc401.value.status_code == 401
    assert read_auth(value="local-rag-token") == "READ"

    query_ep = routes_by_path["/v1/query"].endpoint
    stream_ep = routes_by_path["/v1/query/stream"].endpoint
    delete_ep = routes_by_path["/v1/conversations/{conversation_id}"].endpoint
    health_ep = routes_by_path["/v1/serving/health"].endpoint

    # Unauthorized class -> HTTP 403 fail-closed
    with pytest.raises(HTTPException) as exc403:
        query_ep(OnlineQueryRequest(tenant_id="t1", user_id="u1", class_id="class_SECRET", query="F=ma?"))
    assert exc403.value.status_code == 403

    # Authorized multi-turn query -> 200 & conversation_turn increments
    body1 = query_ep(OnlineQueryRequest(
        tenant_id="t1", user_id="u1", class_id="class_10A",
        conversation_id="conv-1", query="Định luật II Newton là gì?",
    ))
    assert body1["status"] == "answered"
    assert body1["conversation_turn"] == 1

    # SSE streaming endpoint emits status + claim + done
    sse_resp = stream_ep(OnlineQueryRequest(
        tenant_id="t1", user_id="u1", class_id="class_10A",
        conversation_id="conv-1", query="Công thức là gì?",
    ))
    assert sse_resp.media_type == "text/event-stream"
    sse_text = "".join(svc.stream_query(
        __import__("services.rag.serving.service", fromlist=["QueryRequestPayload"]).QueryRequestPayload(
            tenant_id="t1", user_id="u1", class_id="class_10A",
            conversation_id="conv-1", query="Công thức là gì?",
        )
    ))
    assert "event: status" in sse_text
    assert "event: claim" in sse_text
    assert "event: done" in sse_text

    # Delete conversation wipes state
    del_resp = delete_ep("conv-1", tenant_id="t1", user_id="u1")
    assert del_resp == {"status": "deleted", "conversation_id": "conv-1"}
    assert svc.state_store.load("t1", "u1", "conv-1").turn_count == 0

    # Serving health reports metrics & circuit breaker
    hdata = health_ep()
    assert hdata["counts"]["answered"] == 2
    assert hdata["counts"]["auth_denied_403"] == 1
    assert hdata["generator"]["circuit_breaker"]["state"] == "closed"


def test_production_encoder_guard_and_canonical_assets_extraction(monkeypatch, tmp_path):
    from services.rag.ingestion.cli import DeterministicTestEncoder
    from services.rag.ingestion.pipeline import DocumentRagPipeline
    from services.rag.routes import _resolve_encoder
    import uuid

    monkeypatch.setenv("RAG_ENV", "production")
    with pytest.raises(RuntimeError, match="forbidden in production"):
        _resolve_encoder(None)
    with pytest.raises(RuntimeError, match="forbidden when RAG_ENV != 'local'"):
        _resolve_encoder(DeterministicTestEncoder())

    monkeypatch.setenv("RAG_ENV", "local")
    assert isinstance(_resolve_encoder(None), DeterministicTestEncoder)

    # Verify DocumentRagPipeline._extract_canonical_assets preserves table assets from canonical.json
    canon = {
        "source_path": "diali12.md",
        "pages": [{
            "page_number": 4,
            "blocks": [{
                "block_id": "b1", "type": "Table", "caption": "Bảng 4.1",
                "section_path": ["Địa lí 12", "Cơ cấu GDP"],
                "markdown": "| Khu vực | 2021 |\n|---|---|\n| Công nghiệp | 37.5 |",
            }],
        }],
    }
    (tmp_path / "canonical.json").write_text(json.dumps(canon, ensure_ascii=False), encoding="utf-8")
    dummy_pipe = object.__new__(DocumentRagPipeline)
    vid = uuid.uuid4()
    extracted = dummy_pipe._extract_canonical_assets(vid, tmp_path)
    assert len(extracted) == 1
    assert extracted[0]["kind"] == "table"
    assert extracted[0]["label"] == "Bảng 4.1"
    assert extracted[0]["page_number"] == 4


def test_live_published_corpus_cache_and_fail_closed_auth(tmp_path, monkeypatch):
    import hashlib
    from services.rag.indexing.rag_corpus import TextDocument, build_corpus
    from services.rag.ingestion.cli import DeterministicTestEncoder
    from services.rag.serving.live_loader import (
        LiveOnlineRagService,
        PublishedCorpusCache,
        resolve_runtime_encoder,
    )
    from services.rag.serving.service import QueryRequestPayload

    monkeypatch.setenv("RAG_BGE_MODEL_PATH", "/models/bge.onnx")
    monkeypatch.delenv("RAG_BGE_TOKENIZER_PATH", raising=False)
    with pytest.raises(RuntimeError, match="must be set together"):
        resolve_runtime_encoder(None)
    monkeypatch.delenv("RAG_BGE_MODEL_PATH", raising=False)

    # Build a real corpus bundle on disk and expose via fake in-memory S3 storage
    enc = DeterministicTestEncoder()
    src_bundle_dir = tmp_path / "built_bundle"
    build_corpus(
        [
            TextDocument(
                source_id="ver-1",
                text="# Định luật II Newton\nGia tốc tỷ lệ thuận với lực tác dụng: F = m * a.",
                format="markdown",
            )
        ],
        src_bundle_dir,
        encoder=enc,
    )

    objects: dict[str, bytes] = {}
    prefix = "ai/corpora/gen-1/ver-1/att-1"
    for p in src_bundle_dir.rglob("*"):
        if p.is_file():
            rel = p.relative_to(src_bundle_dir).as_posix()
            objects[f"{prefix}/{rel}"] = p.read_bytes()
    manifest_key = f"{prefix}/manifest.json"
    manifest_sha = hashlib.sha256(objects[manifest_key]).hexdigest()

    class _FakeS3Storage:
        def read_bytes(self, key: str, *, expected_sha256: str | None = None) -> bytes:
            data = objects[key]
            if expected_sha256 and hashlib.sha256(data).hexdigest() != expected_sha256:
                raise ValueError("sha mismatch")
            return data

        def head(self, key: str):
            data = objects.get(key)
            if data is None:
                return None
            return types.SimpleNamespace(sha256=hashlib.sha256(data).hexdigest(), size=len(data))

    class _FakeDocs:
        def list_published_versions(self):
            return [
                {
                    "id": "ver-1",
                    "document_id": "doc-vatli-10",
                    "indexing_run_id": "run-1",
                }
            ]

    class _FakeIndexing:
        def get_run(self, run_id: str):
            if run_id == "run-1":
                return {
                    "id": "run-1",
                    "status": "VERIFIED",
                    "artifact_manifest_key": manifest_key,
                    "artifact_manifest_sha256": manifest_sha,
                }
            return None

    fake_gen = _FakeGen(lambda m, s: _ok_edu_response())
    fake_gen.counter = enc.counter
    cache = PublishedCorpusCache(
        documents=_FakeDocs(),
        indexing=_FakeIndexing(),
        ai_storage=_FakeS3Storage(),
        encoder=enc,
        generator=ResilientGenerator(fake_gen),
        work_root=tmp_path / "work",
        refresh_interval_seconds=60.0,
    )
    live_svc = LiveOnlineRagService(
        cache,
        state_store=InMemoryTTLStateStore(ttl_seconds=60),
        state_store_backend="memory",
        allow_all_published_local=False,
    )

    # Without authorized_document_ids -> fail-closed PermissionError
    with pytest.raises(PermissionError, match="trusted core service"):
        live_svc.query(
            QueryRequestPayload(
                tenant_id="t1", user_id="u1", class_id="c1", query="F = ma?"
            )
        )

    # With wrong authorized_document_ids -> fail-closed PermissionError
    with pytest.raises(PermissionError, match="no authorized published"):
        live_svc.query(
            QueryRequestPayload(
                tenant_id="t1",
                user_id="u1",
                class_id="c1",
                query="F = ma?",
                authorized_document_ids=("doc-other",),
            )
        )

    # With granted document_id -> answers from live published corpus
    ans = live_svc.query(
        QueryRequestPayload(
            tenant_id="t1",
            user_id="u1",
            class_id="c1",
            conversation_id="conv-live",
            query="Định luật II Newton là gì?",
            authorized_document_ids=("doc-vatli-10",),
        )
    )
    assert ans["status"] == "answered"
    assert ans["conversation_turn"] == 1

    h = live_svc.health()
    assert h["published_documents"] == 1
    assert h["state_store"] == "memory"
    assert h["counts"]["answered"] == 1
    assert h["counts"]["auth_denied_403"] == 2


def test_pdf_page_limit_guard(tmp_path):
    import fitz
    from services.rag.ingestion.idp import _check_pdf_page_limit

    pdf_path = tmp_path / "three_pages.pdf"
    doc = fitz.open()
    for i in range(3):
        page = doc.new_page()
        page.insert_text((72, 72), f"Page {i + 1}")
    doc.save(pdf_path)
    doc.close()

    _check_pdf_page_limit(pdf_path, max_pages=3)
    with pytest.raises(ValueError, match="exceeding the limit of 2 pages"):
        _check_pdf_page_limit(pdf_path, max_pages=2)


def test_core_access_client_fail_closed_and_school_scope(monkeypatch):
    import io
    from services.rag.serving.core_access import (
        CoreAccessClient,
        CoreAccessDecision,
        build_core_access_client,
    )

    monkeypatch.setenv("CORE_API_URL", "http://core:8000")
    monkeypatch.delenv("INTERNAL_SERVICE_SECRET", raising=False)
    with pytest.raises(RuntimeError, match="INTERNAL_SERVICE_SECRET"):
        build_core_access_client()

    secret = "s" * 40
    client = CoreAccessClient(base_url="http://core:8000", service_key=secret)

    class _FakeResp:
        def __init__(self, status: int, payload: dict):
            self.status = status
            self._data = json.dumps(payload).encode("utf-8")

        def read(self, _n=-1):
            return self._data

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    # 1. Allowed + matching school_id -> passes
    client._opener = SimpleNamespace(
        open=lambda req, timeout=3.0: _FakeResp(
            200,
            {
                "allowed": True,
                "class_id": "cls-1",
                "user_id": "usr-1",
                "action": "use_ai_tutor",
                "school_id": "school-A",
                "class_status": "ACTIVE",
            },
        )
    )
    decision = client.verify_ai_tutor_access(
        tenant_id="school-A", user_id="usr-1", class_id="cls-1"
    )
    assert isinstance(decision, CoreAccessDecision)
    assert decision.allowed is True

    # 2. Cross-school tenant mismatch -> fail-closed PermissionError
    with pytest.raises(PermissionError, match="school scope"):
        client.verify_ai_tutor_access(
            tenant_id="school-B", user_id="usr-1", class_id="cls-1"
        )

    # 3. Core returns allowed=False (archived class / non-member / admin) -> PermissionError
    client._opener = SimpleNamespace(
        open=lambda req, timeout=3.0: _FakeResp(
            200,
            {
                "allowed": False,
                "class_id": "cls-1",
                "user_id": "usr-1",
                "action": "use_ai_tutor",
                "school_id": "school-A",
                "class_status": "ARCHIVED",
            },
        )
    )
    with pytest.raises(PermissionError, match="not authorized"):
        client.verify_ai_tutor_access(
            tenant_id="school-A", user_id="usr-1", class_id="cls-1"
        )

    # 4. Network error / Core down -> fail-closed PermissionError
    def _boom(_req, timeout=3.0):
        raise OSError("connection refused")

    client._opener = SimpleNamespace(open=_boom)
    with pytest.raises(PermissionError, match="failing closed"):
        client.verify_ai_tutor_access(
            tenant_id="school-A", user_id="usr-1", class_id="cls-1"
        )


def test_qdrant_multi_backend_and_prometheus_online_metrics(tmp_path):
    import uuid
    import numpy as np
    from services.rag.indexing.qdrant_store import (
        MultiGenerationQdrantDenseBackend,
        collection_name,
    )

    gen1 = str(uuid.uuid4())
    gen2 = str(uuid.uuid4())
    queried_collections: list[str] = []

    class _FakeQdrantClient:
        def query_points(self, *, collection_name: str, query, query_filter, limit, **_kw):
            queried_collections.append(collection_name)
            if collection_name.endswith(uuid.UUID(gen1).hex):
                pts = [SimpleNamespace(payload={"chunk_id": "c1"}, score=0.91)]
            else:
                pts = [SimpleNamespace(payload={"chunk_id": "c2"}, score=0.85)]
            return SimpleNamespace(points=pts)

    backend = MultiGenerationQdrantDenseBackend(
        _FakeQdrantClient(),
        version_to_generation={"ver-1": gen1, "ver-2": gen2},
        encoder_profile_id="prof-1",
    )
    hits = backend.search(
        np.ones(4, dtype=np.float32),
        document_version_ids=["ver-1", "ver-2"],
        limit=5,
    )
    assert hits == [("c1", 0.91), ("c2", 0.85)]
    assert set(queried_collections) == {collection_name(gen1), collection_name(gen2)}

    # Only authorized version's collection is queried
    queried_collections.clear()
    hits_only_1 = backend.search(
        np.ones(4, dtype=np.float32),
        document_version_ids=["ver-1"],
        limit=5,
    )
    assert hits_only_1 == [("c1", 0.91)]
    assert queried_collections == [collection_name(gen1)]

    # Verify /metrics.prom exports online serving metrics alongside worker metrics
    fake_runtime = SimpleNamespace(
        start=lambda: None,
        stop=lambda: None,
        jobs=SimpleNamespace(),
        manager=SimpleNamespace(
            threads=[],
            metrics=SimpleNamespace(
                snapshot=lambda _jobs: {
                    "by_status": {"SUCCEEDED": 2},
                    "events": {},
                    "oldest_queued_seconds": 0,
                    "durations": {},
                    "gauges": {},
                    "alerts": [],
                }
            ),
        ),
    )
    fake_svc = SimpleNamespace(
        health=lambda: {
            "status": "ok",
            "dense_backend": "qdrant",
            "published_documents": 3,
            "counts": {
                "total_requests": 10,
                "answered": 8,
                "misconception_corrected": 1,
                "needs_clarification": 0,
                "insufficient_evidence": 0,
                "generation_failed": 0,
                "overloaded_429": 0,
                "circuit_open_503": 0,
                "auth_denied_403": 1,
            },
            "latency_ms": {"p50": 1500.0, "p95": 2400.0},
            "generator": {
                "in_flight": 2,
                "total_calls": 9,
                "overloaded_rejects": 0,
                "vision_degradations": 0,
                "circuit_breaker": {"state": "closed", "total_trips": 0},
            },
        }
    )
    app = create_app(runtime=fake_runtime, query_service=fake_svc)
    prom_ep = next(r.endpoint for r in app.routes if getattr(r, "path", None) == "/metrics.prom")
    prom_text = prom_ep().body.decode("utf-8")
    assert "rag_query_requests_total 10" in prom_text
    assert 'rag_query_outcomes_total{outcome="answered"} 8' in prom_text
    assert 'rag_query_outcomes_total{outcome="auth_denied_403"} 1' in prom_text
    assert 'rag_query_latency_seconds{quantile="0.5"} 1.5' in prom_text
    assert 'rag_query_latency_seconds{quantile="0.95"} 2.4' in prom_text
    assert "rag_published_documents 3" in prom_text
    assert 'rag_serving_dense_backend_info{backend="qdrant"} 1' in prom_text
    assert "rag_llm_in_flight 2" in prom_text
    assert "rag_circuit_breaker_open 0" in prom_text


def test_answer_cache_isolation_and_per_tenant_user_quota(tmp_path):
    import hashlib
    from fastapi import HTTPException
    from services.rag.indexing.rag_corpus import TextDocument, build_corpus
    from services.rag.ingestion.cli import DeterministicTestEncoder
    from services.rag.routes import OnlineQueryRequest
    from services.rag.serving.cache_quota import (
        InMemoryQuotaLimiter,
        InMemoryTTLAnswerCache,
        QuotaExceededError,
        RedisAnswerCache,
        RedisQuotaLimiter,
        build_answer_cache_key,
    )
    from services.rag.serving.live_loader import (
        LiveOnlineRagService,
        PublishedCorpusCache,
    )
    from services.rag.serving.service import QueryRequestPayload

    # 1. Cache key isolation: tenant, class, corpus fingerprint, authorized docs
    k1 = build_answer_cache_key(
        tenant_id="school-A", class_id="10A1", corpus_fingerprint="fp1",
        authorized_document_ids=("doc-1",), scope_source_ids=(), query="  Định luật II Newton? ",
    )
    k1_norm = build_answer_cache_key(
        tenant_id="school-A", class_id="10A1", corpus_fingerprint="fp1",
        authorized_document_ids=("doc-1",), scope_source_ids=(), query="định luật ii   newton?",
    )
    k_diff_class = build_answer_cache_key(
        tenant_id="school-A", class_id="10A2", corpus_fingerprint="fp1",
        authorized_document_ids=("doc-1",), scope_source_ids=(), query="Định luật II Newton?",
    )
    k_diff_fp = build_answer_cache_key(
        tenant_id="school-A", class_id="10A1", corpus_fingerprint="fp2",
        authorized_document_ids=("doc-1",), scope_source_ids=(), query="Định luật II Newton?",
    )
    assert k1 == k1_norm
    assert k1 != k_diff_class
    assert k1 != k_diff_fp

    # 2. RedisAnswerCache + RedisQuotaLimiter with fake Redis client
    class _FakeRedis:
        def __init__(self):
            self.kv = {}
            self.exp = {}
        def get(self, k):
            return self.kv.get(k)
        def setex(self, k, ttl, val):
            self.kv[k] = val.encode("utf-8") if isinstance(val, str) else val
            self.exp[k] = ttl
        def incr(self, k):
            self.kv[k] = int(self.kv.get(k, 0)) + 1
            return self.kv[k]
        def expire(self, k, ttl):
            self.exp[k] = ttl

    fr = _FakeRedis()
    rcache = RedisAnswerCache(fr, ttl_seconds=600)
    rcache.set(k1, {"status": "answered", "answer": "a = F/m"})
    assert rcache.get(k1)["answer"] == "a = F/m"
    assert fr.exp[k1] == 600

    rquota = RedisQuotaLimiter(fr, tenant_rpm=3, tenant_daily=10, user_rpm=2, clock=lambda: 1000.0)
    rquota.check_and_consume("school-A", "u1")
    rquota.check_and_consume("school-A", "u1")
    with pytest.raises(QuotaExceededError) as exc_u:
        rquota.check_and_consume("school-A", "u1")
    assert exc_u.value.scope == "user_minute"
    # Second user in same school consumes 3rd tenant slot, 4th trips tenant_minute
    rquota.check_and_consume("school-A", "u2")
    with pytest.raises(QuotaExceededError) as exc_t:
        rquota.check_and_consume("school-A", "u2")
    assert exc_t.value.scope == "tenant_minute"

    # 3. End-to-end LiveOnlineRagService: cache hit skips LLM, unauth still 403, quota returns 429
    enc = DeterministicTestEncoder()
    src_dir = tmp_path / "bundle"
    build_corpus(
        [TextDocument(source_id="v1", text="# Vật lí 10\nĐịnh luật II Newton: a = F / m.", format="markdown")],
        src_dir,
        encoder=enc,
    )
    objects = {
        f"ai/corpora/g1/v1/a1/{p.relative_to(src_dir).as_posix()}": p.read_bytes()
        for p in src_dir.rglob("*") if p.is_file()
    }
    mkey = "ai/corpora/g1/v1/a1/manifest.json"
    msha = hashlib.sha256(objects[mkey]).hexdigest()

    class _S3:
        def read_bytes(self, key, *, expected_sha256=None):
            return objects[key]
        def head(self, key):
            return SimpleNamespace(sha256=hashlib.sha256(objects[key]).hexdigest(), size=len(objects[key])) if key in objects else None

    llm_calls = {"n": 0}
    def _counting_gen(_m, _s):
        llm_calls["n"] += 1
        return _ok_edu_response()

    fgen = _FakeGen(_counting_gen)
    fgen.counter = enc.counter
    cache = PublishedCorpusCache(
        documents=SimpleNamespace(list_published_versions=lambda: [{"id": "v1", "document_id": "doc-1", "indexing_run_id": "r1"}]),
        indexing=SimpleNamespace(get_run=lambda _id: {"id": "r1", "status": "VERIFIED", "artifact_manifest_key": mkey, "artifact_manifest_sha256": msha}),
        ai_storage=_S3(),
        encoder=enc,
        generator=ResilientGenerator(fgen),
        work_root=tmp_path / "work",
    )
    live_svc = LiveOnlineRagService(
        cache,
        state_store=InMemoryTTLStateStore(ttl_seconds=60),
        state_store_backend="memory",
        answer_cache=InMemoryTTLAnswerCache(ttl_seconds=60),
        quota_limiter=InMemoryQuotaLimiter(tenant_rpm=10, tenant_daily=10, user_rpm=2, clock=lambda: 2000.0),
    )

    # First call: cache miss -> calls LLM once
    r1 = live_svc.query(QueryRequestPayload(
        tenant_id="school-A", user_id="student-1", class_id="10A1",
        query="Định luật II Newton?", authorized_document_ids=("doc-1",),
    ))
    assert r1["status"] == "answered"
    assert r1["cache_hit"] is False
    assert llm_calls["n"] == 1

    # Second call (different whitespace/case, same class & doc): cache hit -> LLM NOT called again
    r2 = live_svc.query(QueryRequestPayload(
        tenant_id="school-A", user_id="student-1", class_id="10A1",
        query="  định luật II   newton? ", authorized_document_ids=("doc-1",),
    ))
    assert r2["status"] == "answered"
    assert r2["cache_hit"] is True
    assert llm_calls["n"] == 1

    # Unauthorized user with same cached query -> STILL fails closed 403 before cache
    with pytest.raises(PermissionError):
        live_svc.query(QueryRequestPayload(
            tenant_id="school-A", user_id="intruder", class_id="10A1",
            query="Định luật II Newton?", authorized_document_ids=None,
        ))

    # 3rd call by student-1 exceeds user_rpm=2 -> HTTP 429 with Retry-After via FastAPI route
    app = create_app(runtime=SimpleNamespace(start=lambda: None, stop=lambda: None), query_service=live_svc)
    query_ep = next(r.endpoint for r in app.routes if getattr(r, "path", None) == "/v1/query")
    with pytest.raises(HTTPException) as exc429:
        query_ep(OnlineQueryRequest(
            tenant_id="school-A", user_id="student-1", class_id="10A1",
            query="Định luật II Newton?", authorized_document_ids=["doc-1"],
        ))
    assert exc429.value.status_code == 429
    assert "Retry-After" in (exc429.value.headers or {})

    h = live_svc.health()
    assert h["counts"]["cache_hits"] == 1
    assert h["counts"]["cache_misses"] == 1
    assert h["counts"]["quota_exceeded_429"] == 1
    assert h["counts"]["auth_denied_403"] == 1
