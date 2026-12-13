"""Unit tests for Map-Reduce multi-document synthesis (>= 6 documents, RBAC, fault tolerance)."""

from __future__ import annotations

import json

import pytest

from services.rag.generation.map_reduce_synthesis import (
    MapReduceSynthesizer,
    group_authorized_chunks_by_source,
)
from services.rag.pipeline import RagPipeline
from services.rag.retrieval.retrieval import AccessChangedError
from services.rag.search.retrieval_plan import SearchRequest


class _FakeMapReduceGen:
    def __init__(self, *, fail_first_map: bool = False):
        self.fail_first_map = fail_first_map
        self.map_calls = 0
        self.reduce_calls = 0
        self.counter = type("_C", (), {"identity": {"unit": "tokens"}, "count": lambda self, s: len(str(s))})()
        self.identity = {"version": "fake-mr-1"}
        self.context_tokens = 8192
        self.max_new_tokens = 512

    def count_messages(self, messages):
        return sum(len(str(m.get("content", ""))) for m in messages)

    def generate(self, messages, schema=None):
        payload = json.loads(messages[1]["content"])
        if "documents" in payload:
            self.map_calls += 1
            if self.fail_first_map and self.map_calls == 1:
                raise RuntimeError("transient 503 on batch 1")
            items = []
            for doc in payload["documents"]:
                items.append(
                    {
                        "doc_id": doc["doc_id"],
                        "relevant": True,
                        "key_points": [f"Ý chính từ {doc['source_id']}: {doc['text'][:40]}"],
                    }
                )
            return {"finish_reason": "stop", "text": json.dumps({"items": items}, ensure_ascii=False)}

        self.reduce_calls += 1
        sources = payload["sources"]
        claims = [
            {"text": f"Tổng hợp {s['title']}", "evidence": [{"id": s["id"]}]}
            for s in sources[:12]
        ]
        return {
            "finish_reason": "stop",
            "text": json.dumps(
                {
                    "status": "answered",
                    "claims": claims,
                    "conflicts": ["Tài liệu doc_01 và doc_02 có khác biệt về mốc năm"],
                },
                ensure_ascii=False,
            ),
        }


def _make_12_doc_corpus():
    children = {}
    row_ids = []
    for i in range(1, 13):
        cid = f"c_{i:02d}"
        sid = f"doc_{i:02d}"
        row_ids.append(cid)
        children[cid] = {
            "id": cid,
            "source_id": sid,
            "section_id": f"sec_{i:02d}",
            "section_path": [f"Bài {i}"],
            "text": f"Nội dung trọng tâm của Bài {i}: công thức số {i}.",
            "retrieval_eligible": True,
        }
    # Add 1 unauthorized teacher document
    children["c_secret"] = {
        "id": "c_secret",
        "source_id": "teacher_only",
        "section_id": "sec_secret",
        "section_path": ["Đáp án mật"],
        "text": "ĐÁP ÁN MẬT KHÔNG ĐƯỢC LỘ",
        "retrieval_eligible": True,
    }
    row_ids.append("c_secret")
    return children, row_ids


def test_map_reduce_synthesizes_12_docs_respects_rbac_and_tolerates_batch_failure() -> None:
    children, row_ids = _make_12_doc_corpus()
    allowed = {f"c_{i:02d}" for i in range(1, 13)}  # excludes c_secret
    docs = group_authorized_chunks_by_source(children, row_ids, allowed)
    assert len(docs) == 12
    assert all(d["source_id"] != "teacher_only" for d in docs)

    gen = _FakeMapReduceGen(fail_first_map=True)
    synth = MapReduceSynthesizer(gen, batch_size=3, max_workers=2)
    res = synth.synthesize("Tổng hợp toàn bộ công thức của 12 bài học", docs)

    assert res["status"] == "answered"
    assert res["map_reduce_trace"]["sources_total"] == 12
    assert res["map_reduce_trace"]["batches_total"] == 4
    assert res["map_reduce_trace"]["batches_failed"] == 1
    assert res["map_reduce_trace"]["sources_relevant"] == 9  # 3 surviving batches * 3 docs
    assert len(res["claims"]) == 9
    assert "mâu thuẫn" in res["answer"].lower()
    assert "ĐÁP ÁN MẬT" not in res["answer"]


def test_pipeline_map_reduce_route_rechecks_authorization_fail_closed() -> None:
    children, row_ids = _make_12_doc_corpus()
    gen = _FakeMapReduceGen()

    class _StubRetriever:
        def __init__(self):
            self.children = children
            self.row_ids = row_ids
            self.counter = gen.counter
            self.identity = {"version": "stub-1"}

    pipe = RagPipeline(
        _StubRetriever(),
        generator=gen,
        answer_policy="edu_tutor",
        enable_map_reduce_synthesis=True,
        map_reduce_min_sources=6,
    )
    allowed = {f"c_{i:02d}" for i in range(1, 13)}
    calls = {"n": 0}

    def _revoking_auth():
        calls["n"] += 1
        # Revoke c_01 mid-flight -> must fail closed with AccessChangedError!
        return allowed if calls["n"] == 1 else allowed - {"c_01"}

    with pytest.raises(AccessChangedError):
        pipe.answer(
            SearchRequest("Tổng hợp kiến thức trọng tâm của toàn bộ tài liệu"),
            authorize=_revoking_auth,
        )
