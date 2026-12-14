"""Wave 3 AI Tutor tests: Select-then-Synthesize (8 docs, 15-doc cap, conflicts, masking, cancel)."""

from __future__ import annotations

import asyncio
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
from rag.generation.runtime.deadline import DeadlineExceeded
from rag.generation.runtime.provenance import generation_record, sha256_json
from rag.generation.tasks.qa.render import mask_revoked
from rag.generation.tasks.qa.synthesize import VERSION as SYNTH_VERSION
from rag.indexing.rag_corpus import TextDocument, build_corpus
from rag.retrieval.corpus import load_retriever

from app.common.errors import AppError
from app.config import Settings
from app.integrations.document_client import ActiveGrant, GrantSnapshot, SourceLocation
from app.modules.tutor import generation
from app.modules.tutor.citations import locate_citations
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


class _OverviewEncoder:
    counter = _StubCounter()
    identity: ClassVar[dict] = {
        "adapter": "test-overview-bge",
        "model_sha256": "d" * 64,
        "dimension": 4,
        "passage_prefix": "",
    }

    def encode(self, texts, **_kwargs):
        vecs = np.zeros((len(texts), 4), dtype=np.float32)
        vecs[:, 0] = 1.0
        return vecs, {"items": len(texts)}


def _provenance_stub(task: str, version: str, evidence_items: list[dict]) -> dict:
    return generation_record(
        task=task,
        task_version=version,
        schema={"type": "object"},
        messages=[{"role": "user", "content": "stub"}],
        evidence_fingerprint={"evidence_sha256": sha256_json([e.get("id") for e in evidence_items])},
        generator_identity={"adapter": "test", "model_sha256": "e" * 64},
        sampling={"seed": 1, "temperature": 0.0},
        max_new_tokens=400,
        attempt=1,
        raw={"text": "{}", "seconds": 0.1, "finish_reason": "stop", "usage": {}},
        outcome="ok",
    )


def _canonical_rec(source_id: str, doc_name: str, text: str, *, page: int = 1) -> dict:
    return {
        "id": f"win_{source_id}",
        "source_id": source_id,
        "document_name": doc_name,
        "section_path": [doc_name],
        "text": text,
        "source_spans": [
            {"start": 0, "end": len(text), "source_start": 0, "source_end": len(text), "page": page}
        ],
        "page": page,
    }


def test_eight_doc_synthesis_uses_single_call_locates_conflicts_and_masks(
    sqlite_db, tmp_path, monkeypatch
):
    enc = _OverviewEncoder()
    grants: list[ActiveGrant] = []
    corpora: list[tuple[ActiveGrant, object]] = []
    doc_titles: dict[str, str] = {}
    texts = [
        "Ghi nhớ 1: Nhiệt độ sôi quy ước cũ là 100 độ C ở 1 atm.",
        "Ghi nhớ 2: Theo chuẩn IUPAC mới, nhiệt độ sôi chuẩn là 99.6 độ C.",
        "Ghi nhớ 3: Liên kết ion là lực hút tĩnh điện giữa các ion trái dấu.",
        "Ghi nhớ 4: Liên kết cộng hóa trị hình thành nhờ cặp electron chung.",
        "Ghi nhớ 5: Độ âm điện của Flo là lớn nhất trong bảng tuần hoàn.",
        "Ghi nhớ 6: Dung dịch axit làm quỳ tím hóa đỏ.",
        "Ghi nhớ 7: Dung dịch bazơ tan làm quỳ tím hóa xanh.",
        "Ghi nhớ 8: Phản ứng trung hòa tạo ra muối và nước.",
    ]
    for idx, body in enumerate(texts, 1):
        doc_id, ver_id = uuid4(), uuid4()
        cdir = tmp_path / f"doc_{idx}"
        build_corpus([TextDocument(str(ver_id), body)], cdir, encoder=enc, max_tokens=64)
        ret, _, _ = load_retriever(cdir, encoder=enc)
        grant = ActiveGrant(
            document_id=doc_id,
            document_version_id=ver_id,
            source_id=str(ver_id),
            access_scope="CLASS_GRANT",
        )
        doc_titles[grant.source_id] = f"Chuyên đề {idx}"
        grants.append(grant)
        corpora.append((grant, ret))

    scope = GrantSnapshot(school_id=SCHOOL_ID, class_id=CLASS_ID, grants=tuple(grants))
    runtime = RagRuntime(Settings(ai_environment="local_dev", ai_index_root=tmp_path))
    runtime._encoder = enc
    calls: list[str] = []

    def fake_run(spec, _task, evidence, **_kwargs):
        calls.append(spec.name)
        assert spec.name == "qa.synthesize"
        enums = sentence_unit_enums(evidence)
        assert len(enums) == 8
        e1, e2, e3 = evidence[0], evidence[1], evidence[2]
        return TaskResult(
            spec.name,
            spec.version,
            ok=True,
            value={
                "status": "answered",
                "claims": [
                    {
                        "text": "Các chuyên đề nêu kiến thức từ nhiệt độ sôi đến liên kết ion và axit bazơ.",
                        "basis": "source",
                        "evidence": [
                            {
                                "source_id": e1["record"]["source_id"],
                                "quote": e1["text"],
                                "source_spans": e1["record"]["source_spans"],
                            },
                            {
                                "source_id": e3["record"]["source_id"],
                                "quote": e3["text"],
                                "source_spans": e3["record"]["source_spans"],
                            },
                        ],
                    }
                ],
                "conflicts": [
                    {
                        "a": {
                            "source_id": e1["record"]["source_id"],
                            "quote": e1["text"],
                            "source_spans": e1["record"]["source_spans"],
                        },
                        "b": {
                            "source_id": e2["record"]["source_id"],
                            "quote": e2["text"],
                            "source_spans": e2["record"]["source_spans"],
                        },
                        "note": "Chuyên đề 1 ghi 100 độ C còn Chuyên đề 2 theo IUPAC ghi 99.6 độ C.",
                    }
                ],
                "missing_parts": [],
            },
            provenance=[_provenance_stub("qa.synthesize", SYNTH_VERSION, evidence)],
        )

    monkeypatch.setattr(runtime, "pipeline", lambda: SimpleNamespace(run=fake_run))
    metrics: dict = {"mode": "quick_qa", "path": "unknown"}
    res = generation._generate_turn(
        "Tổng hợp và đối chiếu kiến thức từ các tài liệu trong lớp",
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
        corpora_list=corpora,
        deadline=time.monotonic() + 25.0,
        _metrics=metrics,
    )

    assert calls == ["qa.synthesize"]
    assert metrics["path"] == "multidoc_synthesis"
    assert res.rendered["status"] == "answered"
    assert len(res.rendered["conflicts"]) == 1
    assert res.rendered["coverage"]["total_documents"] == 8

    # locate_citations enriches both claim citations and conflict citations.
    async def fake_locate(_cid, _sid, grant, _spans, _corr, **_kw):
        return SourceLocation(document_name=doc_titles.get(grant.source_id, "Tài liệu"), page=5)

    services = SimpleNamespace(
        document=SimpleNamespace(locate=fake_locate, document_name=lambda _vid: "Tài liệu"),
        correlation_id="corr-wave3",
        runtime=runtime,
    )
    asyncio.run(locate_citations(services, res, scope))
    assert res.rendered["conflicts"][0]["a"]["location"]["page"] == 5
    assert res.rendered["conflicts"][0]["b"]["location"]["document_name"] == "Chuyên đề 2"

    # Provenance persists cleanly in DB.
    with sqlite_db.SessionLocal.begin() as session:
        save_provenance(session, res.provenance)
    with sqlite_db.SessionLocal() as session:
        saved = session.query(GenerationProvenance).all()
    assert any(
        row.task_name == "qa.synthesize" and row.task_version == SYNTH_VERSION for row in saved
    )

    # Revoking doc 1 hides conflict side a and note.
    allowed_after_revoke = {g.source_id for g in grants[1:]}
    masked = mask_revoked(res.rendered, allowed_after_revoke)
    assert masked["conflicts"][0]["a"]["masked"] is True
    assert masked["conflicts"][0]["b"]["source_id"] == grants[1].source_id
    assert "100 độ C" not in masked["conflicts"][0]["note"]


def test_fifteen_doc_cap_publishes_honest_coverage_notice(sqlite_db, tmp_path, monkeypatch):
    grants = []
    canonical_map = {}
    for i in range(1, 16):
        doc_id, ver_id = uuid4(), uuid4()
        sid = str(ver_id)
        grants.append(
            ActiveGrant(
                document_id=doc_id,
                document_version_id=ver_id,
                source_id=sid,
                access_scope="CLASS_GRANT",
            )
        )
        canonical_map[ver_id] = [
            _canonical_rec(sid, f"Bài giảng {i}", f"Ghi nhớ {i}: Quy tắc hóa học trọng tâm số {i}.", page=i)
        ]

    scope = GrantSnapshot(school_id=SCHOOL_ID, class_id=CLASS_ID, grants=tuple(grants))
    runtime = RagRuntime(Settings(ai_environment="local_dev", ai_index_root=tmp_path))
    calls: list[str] = []

    def fake_run(spec, _task, evidence, **_kwargs):
        calls.append(spec.name)
        assert len({e["record"]["source_id"] for e in evidence}) == 12
        return TaskResult(
            spec.name,
            spec.version,
            ok=True,
            value={
                "status": "answered",
                "claims": [
                    {
                        "text": "Tổng hợp các quy tắc trọng tâm từ 12 tài liệu tiêu biểu.",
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
                            {
                                "source_id": evidence[2]["record"]["source_id"],
                                "quote": evidence[2]["text"],
                                "source_spans": evidence[2]["record"]["source_spans"],
                            },
                        ],
                    }
                ],
                "conflicts": [],
                "missing_parts": [],
            },
        )

    monkeypatch.setattr(runtime, "pipeline", lambda: SimpleNamespace(run=fake_run))
    res = generation._generate_turn(
        "Tổng hợp kiến thức trọng tâm các tài liệu lớp",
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
        canonical_records=canonical_map,
        corpora_list=[],
        deadline=time.monotonic() + 25.0,
    )
    assert calls == ["qa.synthesize"]
    assert res.rendered["coverage"]["total_documents"] == 15
    assert res.rendered["coverage"]["considered_documents"] == 12
    assert res.rendered["coverage"]["truncated"] is True
    assert "12/15" in (res.rendered["notice"] or "")


def test_multidoc_synthesis_cancellation_and_deadline_degradation(
    sqlite_db, tmp_path, monkeypatch
):
    grants = []
    canonical_map = {}
    for i in range(1, 7):
        doc_id, ver_id = uuid4(), uuid4()
        sid = str(ver_id)
        grants.append(ActiveGrant(document_id=doc_id, document_version_id=ver_id, source_id=sid))
        canonical_map[ver_id] = [
            _canonical_rec(sid, f"Doc {i}", f"Ghi nhớ {i}: Trọng tâm kiến thức số {i}.", page=i)
        ]

    scope = GrantSnapshot(school_id=SCHOOL_ID, class_id=CLASS_ID, grants=tuple(grants))
    runtime = RagRuntime(Settings(ai_environment="local_dev", ai_index_root=tmp_path))

    def raise_deadline(*_a, **_kw):
        raise DeadlineExceeded()

    monkeypatch.setattr(runtime, "pipeline", lambda: SimpleNamespace(run=raise_deadline))
    res_timeout = generation._generate_turn(
        "Tổng hợp kiến thức trọng tâm các tài liệu lớp",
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
        canonical_records=canonical_map,
        corpora_list=[],
        deadline=time.monotonic() + 25.0,
    )
    assert res_timeout.rendered["status"] == "insufficient_evidence"
    assert res_timeout.rendered["refusal_reason"] == "deadline_exceeded"

    cancel_ev = Event()

    def cancel_mid_synth(spec, _task, _ev, **_kwargs):
        assert spec.name == "qa.synthesize"
        cancel_ev.set()
        return TaskResult(spec.name, spec.version, ok=False, error_code="cancelled")

    monkeypatch.setattr(runtime, "pipeline", lambda: SimpleNamespace(run=cancel_mid_synth))
    with pytest.raises(AppError) as exc_info:
        generation._generate_turn(
            "Tổng hợp kiến thức trọng tâm các tài liệu lớp",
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
            canonical_records=canonical_map,
            corpora_list=[],
            deadline=time.monotonic() + 25.0,
        )
    assert exc_info.value.status_code == 409
