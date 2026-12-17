"""Wave 2 AI Tutor integration tests: exercise lock, comparison interleave, 2-tier bridge, privacy, and budgets."""

from __future__ import annotations

import logging
import time
from threading import Event
from types import SimpleNamespace
from typing import ClassVar
from uuid import uuid4

import numpy as np
import pytest
from rag.citations.source_quotes import sentence_unit_enums
from rag.generation.pipeline import TaskResult
from rag.generation.policy.config import TutorConfig
from rag.generation.runtime.provenance import generation_record, sha256_json
from rag.generation.tasks.qa.expand import FOLLOWUP_VERSION
from rag.indexing.rag_corpus import TextDocument, build_corpus
from rag.retrieval.corpus import load_retriever

from app.common.errors import AppError
from app.config import Settings
from app.integrations.document_client import ActiveGrant, GrantSnapshot
from app.modules.tutor import generation
from app.modules.tutor.models import TutorMode
from app.runtime.models import GenerationProvenance
from app.runtime.provenance import save_provenance
from app.runtime.rag_runtime import RagRuntime

SCHOOL_ID = uuid4()
CLASS_ID = uuid4()


class _StubCounter:
    identity: ClassVar[dict] = {"kind": "test_words", "unit": "tokens", "version": 1}

    def count(self, text: str) -> int:
        return max(1, len(text.split()))


class _BridgeEncoder:
    """Two-axis stub encoder separating periodic-table lookup (dim 0) from Na reaction (dim 1)."""

    counter = _StubCounter()
    identity: ClassVar[dict] = {
        "adapter": "test-bridge-bge",
        "model_sha256": "b" * 64,
        "dimension": 4,
        "passage_prefix": "",
    }

    def encode(self, texts, **_kwargs):
        vecs = np.zeros((len(texts), 4), dtype=np.float32)
        for i, text in enumerate(texts):
            low = text.casefold()
            if "ô số 11" in low or "bảng tuần hoàn" in low or "nguyên phân" in low:
                vecs[i, 0] = 1.0
            if "natri" in low or "2h2o" in low or "h2o" in low or "giảm phân" in low:
                vecs[i, 1] = 1.0
            if np.linalg.norm(vecs[i]) == 0.0:
                vecs[i, 2] = 1.0
            else:
                vecs[i] /= np.linalg.norm(vecs[i])
        return vecs, {"items": len(texts)}


def _provenance_stub(task: str, version: str, evidence_items: list[dict]) -> dict:
    return generation_record(
        task=task,
        task_version=version,
        schema={"type": "object"},
        messages=[{"role": "user", "content": "stub"}],
        evidence_fingerprint={"evidence_sha256": sha256_json([e.get("id") for e in evidence_items])},
        generator_identity={"adapter": "test", "model_sha256": "c" * 64},
        sampling={"seed": 1, "temperature": 0.0},
        max_new_tokens=200,
        attempt=1,
        raw={"text": "{}", "seconds": 0.1, "finish_reason": "stop", "usage": {}},
        outcome="ok",
    )


def test_settings_multihop_enabled_by_default():
    assert Settings(ai_environment="local_dev").ai_multihop_enabled is True


def test_exercise_lock_prevents_splitting_and_followup(sqlite_db, tmp_path, monkeypatch):
    doc_id, ver_id = uuid4(), uuid4()
    scope = GrantSnapshot(
        school_id=SCHOOL_ID,
        class_id=CLASS_ID,
        grants=(
            ActiveGrant(
                document_id=doc_id,
                document_version_id=ver_id,
                source_id=str(ver_id),
                title="Đại số 9",
                access_scope="CLASS_GRANT",
            ),
        ),
    )
    runtime = RagRuntime(Settings(ai_environment="local_dev", ai_index_root=tmp_path))
    retrieve_queries: list[str] = []
    calls: list[str] = []

    def fake_retrieve(_db, _rt, q, *_a, **_kw):
        retrieve_queries.append(q)
        return [
            {
                "id": "S1",
                "text": "Phương pháp thế giải hệ phương trình bậc nhất hai ẩn.",
                "record": {
                    "id": "c1",
                    "source_id": str(ver_id),
                    "text": "Phương pháp thế giải hệ phương trình bậc nhất hai ẩn.",
                    "source_spans": [{"start": 0, "end": 53}],
                    "page": 1,
                },
            }
        ]

    def fake_retrieve_multi(*_a, **_kw):
        raise AssertionError("concrete math exercise must never be split into _retrieve_multi")

    def fake_run(spec, task, evidence, **_kwargs):
        calls.append((spec.name, task))
        assert spec.name != "qa.evidence_followup"
        if spec.name == "qa.step_plan":
            quote = evidence[0]["text"]
            return TaskResult(
                spec.name,
                spec.version,
                ok=True,
                value={
                    "status": "planned",
                    "problem": task["problem"],
                    "final_answer": "x = 6, y = 4",
                    "steps": [
                        {
                            "goal": "Biểu diễn x theo y",
                            "expected": "x = 10 - y",
                            "hint": "Rút x từ phương trình thứ nhất.",
                            "hint_more": "Từ x + y = 10 suy ra x = 10 - y.",
                            "evidence": [
                                {
                                    "source_id": evidence[0]["record"]["source_id"],
                                    "quote": quote,
                                    "source_spans": evidence[0]["record"]["source_spans"],
                                }
                            ],
                        }
                    ],
                },
            )
        return TaskResult(
            spec.name,
            spec.version,
            ok=True,
            value={
                "status": "answered",
                "claims": [{"text": "Em thử dùng phương pháp thế hoặc cộng đại số.", "basis": "general", "evidence": []}],
                "missing_parts": [],
            },
        )

    monkeypatch.setattr(generation, "_retrieve", fake_retrieve)
    monkeypatch.setattr(generation, "_retrieve_multi", fake_retrieve_multi)
    monkeypatch.setattr(runtime, "pipeline", lambda: SimpleNamespace(run=fake_run))

    generation.generate_turn(
        "Tìm x và y biết x+y=10, x-y=2",
        TutorMode.QUICK_QA,
        None,
        scope,
        Event(),
        [],
        runtime=runtime,
        database=sqlite_db,
        config=TutorConfig(allow_general_knowledge=True),
        grade=9,
        operation="ASK",
        class_name="Toán 9",
    )
    assert retrieve_queries == ["Tìm x và y biết x+y=10, x-y=2"]
    assert [name for name, _ in calls] == ["qa.quick"]
    assert calls[0][1]["guidance_only"] is True

    calls.clear()
    retrieve_queries.clear()
    generation.generate_turn(
        "Tìm x và y biết x+y=10, x-y=2",
        TutorMode.STEP_BY_STEP,
        None,
        scope,
        Event(),
        [],
        runtime=runtime,
        database=sqlite_db,
        config=TutorConfig(allow_general_knowledge=True),
        grade=9,
        operation="ASK",
        class_name="Toán 9",
    )
    assert retrieve_queries == ["Tìm x và y biết x+y=10, x-y=2"]
    assert [name for name, _ in calls] == ["qa.step_plan"]


def test_comparison_interleaves_across_documents_with_zero_extra_llm_calls(
    sqlite_db, tmp_path, monkeypatch
):
    enc = _BridgeEncoder()
    ver1, ver2 = uuid4(), uuid4()
    doc1, doc2 = uuid4(), uuid4()
    c1 = tmp_path / "c1"
    c2 = tmp_path / "c2"
    build_corpus(
        [
            TextDocument(
                str(ver1),
                "Nguyên phân là quá trình phân bào giữ nguyên bộ nhiễm sắc thể 2n.",
            )
        ],
        c1,
        encoder=enc,
        max_tokens=64,
    )
    build_corpus(
        [
            TextDocument(
                str(ver2),
                "Giảm phân gồm hai lần phân bào tạo bốn tế bào con đơn bội n.",
            )
        ],
        c2,
        encoder=enc,
        max_tokens=64,
    )
    ret1, _, _ = load_retriever(c1, encoder=enc)
    ret2, _, _ = load_retriever(c2, encoder=enc)

    scope = GrantSnapshot(
        school_id=SCHOOL_ID,
        class_id=CLASS_ID,
        grants=(
            ActiveGrant(document_id=doc1, document_version_id=ver1, source_id=str(ver1), title="Bài Nguyên phân"),
            ActiveGrant(document_id=doc2, document_version_id=ver2, source_id=str(ver2), title="Bài Giảm phân"),
        ),
    )
    runtime = RagRuntime(Settings(ai_environment="local_dev", ai_index_root=tmp_path))
    runtime._encoder = enc
    calls: list[str] = []

    def fake_run(spec, _task, evidence, **_kwargs):
        calls.append(spec.name)
        enums = sentence_unit_enums(evidence)
        assert len(evidence) >= 2
        assert {item["record"]["source_id"] for item in evidence[:2]} == {str(ver1), str(ver2)}
        assert enums.get("S1") and enums.get("S2")
        return TaskResult(
            spec.name,
            spec.version,
            ok=True,
            value={
                "status": "answered",
                "claims": [
                    {
                        "text": "Nguyên phân giữ nguyên 2n còn giảm phân tạo giao tử n.",
                        "basis": "source",
                        "evidence": [
                            {
                                "source_id": evidence[0]["record"]["source_id"],
                                "quote": evidence[0]["text"],
                                "source_spans": evidence[0]["record"]["source_spans"],
                            },
                            {
                                "source_id": evidence[1]["record"]["source_id"],
                                "quote": evidence[1]["text"],
                                "source_spans": evidence[1]["record"]["source_spans"],
                            },
                        ],
                    }
                ],
                "missing_parts": [],
            },
        )

    monkeypatch.setattr(runtime, "pipeline", lambda: SimpleNamespace(run=fake_run))
    res = generation._generate_turn(
        "So sánh nguyên phân và giảm phân",
        TutorMode.QUICK_QA,
        None,
        scope,
        Event(),
        [],
        runtime=runtime,
        database=sqlite_db,
        config=TutorConfig(allow_general_knowledge=False),
        grade=10,
        operation="ASK",
        class_name="Sinh học 10",
        corpora_list=[(scope.grants[0], ret1), (scope.grants[1], ret2)],
        deadline=time.monotonic() + 25.0,
    )
    assert calls == ["qa.quick"]
    assert res.rendered["status"] == "answered"
    cited_sources = {c["source_id"] for c in res.rendered["claims"][0]["citations"]}
    assert cited_sources == {str(ver1), str(ver2)}


def test_two_tier_bridge_triggers_followup_reauthorizes_and_leaves_no_leaks(
    sqlite_db, tmp_path, monkeypatch, caplog
):
    enc = _BridgeEncoder()
    ver_pt, ver_rx = uuid4(), uuid4()
    doc_pt, doc_rx = uuid4(), uuid4()
    c_pt = tmp_path / "pt"
    c_rx = tmp_path / "rx"
    build_corpus(
        [
            TextDocument(
                str(ver_pt),
                "Trong bảng tuần hoàn hóa học, kim loại ở ô số 11 là nguyên tố Natri (Na).",
            )
        ],
        c_pt,
        encoder=enc,
        max_tokens=64,
    )
    build_corpus(
        [
            TextDocument(
                str(ver_rx),
                "Phản ứng hóa học đặc trưng của Natri (Na): 2Na + 2H2O -> 2NaOH + H2, giải phóng khí hiđro.",
            )
        ],
        c_rx,
        encoder=enc,
        max_tokens=64,
    )
    ret_pt, _, _ = load_retriever(c_pt, encoder=enc)
    ret_rx, _, _ = load_retriever(c_rx, encoder=enc)

    scope = GrantSnapshot(
        school_id=SCHOOL_ID,
        class_id=CLASS_ID,
        grants=(
            ActiveGrant(document_id=doc_pt, document_version_id=ver_pt, source_id=str(ver_pt), title="Bảng tuần hoàn"),
            ActiveGrant(document_id=doc_rx, document_version_id=ver_rx, source_id=str(ver_rx), title="Kim loại kiềm"),
        ),
    )
    runtime = RagRuntime(Settings(ai_environment="local_dev", ai_index_root=tmp_path))
    runtime._encoder = enc
    events: list[str] = []

    def reauthorize():
        events.append("reauthorize")
        return scope

    derived_query = "Natri Na phản ứng với H2O tạo gì"

    def fake_run(spec, _task, evidence, **_kwargs):
        events.append(spec.name)
        if spec.name == "qa.evidence_followup":
            assert any(item["record"]["source_id"] == str(ver_pt) for item in evidence)
            return TaskResult(
                spec.name,
                spec.version,
                ok=True,
                value={
                    "resolved_entity": "Natri (Na)",
                    "queries": [derived_query],
                    "sufficient": False,
                },
                provenance=[_provenance_stub("qa.evidence_followup", FOLLOWUP_VERSION, evidence)],
            )
        assert spec.name == "qa.quick"
        by_src = {item["record"]["source_id"]: item for item in evidence}
        assert str(ver_pt) in by_src and str(ver_rx) in by_src
        e_pt, e_rx = by_src[str(ver_pt)], by_src[str(ver_rx)]
        return TaskResult(
            spec.name,
            spec.version,
            ok=True,
            value={
                "status": "answered",
                "claims": [
                    {
                        "text": "Ô số 11 là Natri (Na), phản ứng với nước tạo NaOH và khí H2.",
                        "basis": "source",
                        "evidence": [
                            {
                                "source_id": e_pt["record"]["source_id"],
                                "quote": e_pt["text"],
                                "source_spans": e_pt["record"]["source_spans"],
                            },
                            {
                                "source_id": e_rx["record"]["source_id"],
                                "quote": e_rx["text"],
                                "source_spans": e_rx["record"]["source_spans"],
                            },
                        ],
                    }
                ],
                "missing_parts": [],
            },
            provenance=[_provenance_stub(spec.name, spec.version, evidence)],
        )

    monkeypatch.setattr(runtime, "pipeline", lambda: SimpleNamespace(run=fake_run))
    with caplog.at_level(logging.DEBUG):
        res = generation._generate_turn(
            "Kim loại ở ô số 11 tác dụng với nước tạo ra gì?",
            TutorMode.QUICK_QA,
            None,
            scope,
            Event(),
            [],
            runtime=runtime,
            database=sqlite_db,
            config=TutorConfig(allow_general_knowledge=False),
            grade=10,
            operation="ASK",
            class_name="Hóa học 10",
            corpora_list=[(scope.grants[0], ret_pt), (scope.grants[1], ret_rx)],
            reauthorize=reauthorize,
            deadline=time.monotonic() + 25.0,
        )

    assert events == ["reauthorize", "qa.evidence_followup", "reauthorize", "qa.quick"]
    assert res.rendered["status"] == "answered"
    assert {c["source_id"] for c in res.rendered["claims"][0]["citations"]} == {
        str(ver_pt),
        str(ver_rx),
    }
    # Privacy: derived query & entity never leak to provenance, query vector cache, or logs.
    assert derived_query not in str(res.provenance)
    assert "Natri" not in str(res.provenance)
    assert derived_query not in caplog.text
    cached_queries = [q for _pid, q in runtime._query_vectors]
    assert not any("Natri" in q or "H2O" in q for q in cached_queries)

    with sqlite_db.SessionLocal.begin() as session:
        save_provenance(session, res.provenance)
    with sqlite_db.SessionLocal() as session:
        saved = session.query(GenerationProvenance).all()
    assert any(
        row.task_name == "qa.evidence_followup" and row.task_version == FOLLOWUP_VERSION
        for row in saved
    )


def test_followup_skips_on_tight_deadline_and_propagates_cancel(sqlite_db, tmp_path, monkeypatch):
    doc_id, ver_id = uuid4(), uuid4()
    scope = GrantSnapshot(
        school_id=SCHOOL_ID,
        class_id=CLASS_ID,
        grants=(
            ActiveGrant(
                document_id=doc_id,
                document_version_id=ver_id,
                source_id=str(ver_id),
                title="Hóa học 10",
            ),
        ),
    )
    runtime = RagRuntime(Settings(ai_environment="local_dev", ai_index_root=tmp_path))
    monkeypatch.setattr(
        generation,
        "_retrieve",
        lambda *_a, **_kw: [
            {
                "id": "S1",
                "text": "Kim loại ở ô số 11 là Natri (Na).",
                "record": {
                    "id": "c1",
                    "source_id": str(ver_id),
                    "text": "Kim loại ở ô số 11 là Natri (Na).",
                    "source_spans": [{"start": 0, "end": 34}],
                    "page": 1,
                },
            }
        ],
    )

    calls: list[str] = []

    def fake_tight(spec, _task, evidence, **_kwargs):
        calls.append(spec.name)
        assert spec.name == "qa.quick"
        return TaskResult(
            spec.name,
            spec.version,
            ok=True,
            value={
                "status": "answered",
                "claims": [
                    {
                        "text": "Ô số 11 là Natri.",
                        "basis": "source",
                        "evidence": [
                            {
                                "source_id": evidence[0]["record"]["source_id"],
                                "quote": evidence[0]["text"],
                                "source_spans": evidence[0]["record"]["source_spans"],
                            }
                        ],
                    }
                ],
                "missing_parts": [],
            },
        )

    monkeypatch.setattr(runtime, "pipeline", lambda: SimpleNamespace(run=fake_tight))
    res = generation._generate_turn(
        "Kim loại ở ô số 11 tác dụng với nước tạo ra gì?",
        TutorMode.QUICK_QA,
        None,
        scope,
        Event(),
        [],
        runtime=runtime,
        database=sqlite_db,
        config=TutorConfig(allow_general_knowledge=False),
        grade=10,
        operation="ASK",
        deadline=time.monotonic() + 4.0,
    )
    assert calls == ["qa.quick"]
    assert res.rendered["status"] == "answered"

    cancel_ev = Event()

    def fake_cancel(spec, _task, _ev, **_kwargs):
        assert spec.name == "qa.evidence_followup"
        cancel_ev.set()
        return TaskResult(spec.name, spec.version, ok=False, error_code="cancelled")

    monkeypatch.setattr(runtime, "pipeline", lambda: SimpleNamespace(run=fake_cancel))
    with pytest.raises(AppError) as exc_info:
        generation._generate_turn(
            "Kim loại ở ô số 11 tác dụng với nước tạo ra gì?",
            TutorMode.QUICK_QA,
            None,
            scope,
            cancel_ev,
            [],
            runtime=runtime,
            database=sqlite_db,
            config=TutorConfig(allow_general_knowledge=False),
            grade=10,
            operation="ASK",
            deadline=time.monotonic() + 25.0,
        )
    assert exc_info.value.status_code == 409
