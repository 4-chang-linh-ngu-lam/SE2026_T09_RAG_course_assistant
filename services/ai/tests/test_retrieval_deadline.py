"""The turn deadline bounds retrieval: embedding calls and waits on pool workers."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from uuid import uuid4

from app.integrations.document_client import ActiveGrant, GrantSnapshot
from app.modules.tutor import generation
from rag.embedding import http_embedding


class _Runtime:
    def __init__(self):
        self.retrieval_pool = ThreadPoolExecutor(max_workers=2)
        self.settings = SimpleNamespace(
            ai_soft_landing_enabled=False,
            ai_global_bm25_enabled=False,
            ai_shorthand_probe_enabled=False,
        )

    def try_reranker(self):
        return None

    def has_reranker_config(self):
        return False

    def get_query_vectors(self, _pid, _queries):
        return {}

    def store_query_vectors(self, _vectors):
        pass


def _grant() -> ActiveGrant:
    version_id = uuid4()
    return ActiveGrant(document_id=uuid4(), document_version_id=version_id, source_id=str(version_id))


def test_hung_worker_does_not_hold_the_turn_past_its_deadline(monkeypatch):
    runtime = _Runtime()
    grants = (_grant(), _grant())
    retriever = SimpleNamespace(children={}, identity=None, config=None)
    release = threading.Event()
    worker_deadlines: list[float | None] = []

    def fake_call_retrieve(_retriever, request, **_kwargs):
        worker_deadlines.append(http_embedding._CALL_DEADLINE.get())
        release.wait(10)  # an embedding API that never answers
        return {"context": {"items": []}}

    monkeypatch.setattr(generation, "_call_retrieve", fake_call_retrieve)
    snapshot = GrantSnapshot(class_id=uuid4(), school_id=uuid4(), grants=grants)
    canonical = {
        grant.document_version_id: [
            {"source_id": grant.source_id, "text": "Quang hợp ở lá cây.", "chunk_index": 0}
        ]
        for grant in grants
    }
    metrics: dict = {}
    deadline = time.monotonic() + 1.0
    started = time.monotonic()
    try:
        items = generation._retrieve_records(
            object(),
            runtime,
            "Quang hợp là gì?",
            snapshot,
            threading.Event(),
            corpora=lambda: [(grant, retriever) for grant in grants],
            canonical_records=canonical,
            deadline=deadline,
            _metrics=metrics,
        )
        elapsed = time.monotonic() - started
    finally:
        release.set()
        runtime.retrieval_pool.shutdown(wait=True)

    assert elapsed < 3.0  # before the fix this waited for the hung worker (10 s here)
    assert metrics.get("fallback_used") is True
    assert items  # canonical text answers instead
    assert worker_deadlines == [deadline, deadline]  # each worker capped its own embedding calls
    assert http_embedding._CALL_DEADLINE.get() is None  # nothing leaks after the call


def test_retrieve_records_sets_embedding_deadline_for_the_calling_thread():
    seen: list[float | None] = []

    @generation._embedding_bounded_by_deadline
    def probe(*, deadline=None):
        seen.append(http_embedding._CALL_DEADLINE.get())

    probe(deadline=123.0)
    probe()
    assert seen == [123.0, None]
