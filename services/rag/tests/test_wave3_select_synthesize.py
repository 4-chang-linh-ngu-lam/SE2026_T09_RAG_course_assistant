"""Wave 3 RAG tests: Select-then-Synthesize selector, qa.synthesize contract, and render/masking."""
from __future__ import annotations

from rag.citations.source_quotes import sentence_unit_enums
from rag.generation.pipeline import TaskResult
from rag.generation.registry import catalog
from rag.generation.tasks.qa.render import mask_revoked, render_answer
from rag.generation.tasks.qa.synthesize import SYNTHESIZE, VERSION, synthesize_multidoc
from rag.retrieval.multidoc_select import (
    is_multidoc_synthesis_query,
    select_multidoc_evidence,
)


def _record(source_id: str, text: str, *, page: int = 1, dense: float = 0.0, doc_name: str = "") -> dict:
    rec = {
        "id": f"c_{source_id}",
        "source_id": source_id,
        "text": text,
        "section_path": [f"Tài liệu {source_id}"],
        "source_spans": [{"start": 0, "end": len(text), "source_start": 0, "source_end": len(text), "page": page}],
        "page": page,
    }
    if dense:
        rec["_dense_score"] = dense
    if doc_name:
        rec["document_name"] = doc_name
    return rec


def test_is_multidoc_synthesis_query_gates():
    q_overview = "Tổng hợp kiến thức trọng tâm các tài liệu lớp"
    assert is_multidoc_synthesis_query(q_overview, authorized_doc_count=5) is False
    assert is_multidoc_synthesis_query(q_overview, authorized_doc_count=6) is True
    assert (
        is_multidoc_synthesis_query(
            "Đối chiếu các quy định trong tất cả tài liệu", authorized_doc_count=8
        )
        is True
    )
    assert is_multidoc_synthesis_query("Giải phương trình x^2 - 5x + 6 = 0", authorized_doc_count=10) is False
    assert is_multidoc_synthesis_query("Tóm tắt chương 3", authorized_doc_count=8) is False
    assert is_multidoc_synthesis_query("Tổng hợp trang 12", authorized_doc_count=8) is False
    assert is_multidoc_synthesis_query("Tổng hợp chương 3 từ các tài liệu lớp", authorized_doc_count=8) is True


def test_select_multidoc_evidence_cross_encoder_lexical_fallback_and_12_doc_cap():
    long_text_1 = (
        "Mục tiêu bài học giới thiệu tổng quan. "
        "Liên kết ion là lực hút tĩnh điện giữa ion dương và ion âm. "
        "Ví dụ điển hình là tinh thể muối ăn NaCl bền vững. "
        "Bài tập vận dụng: Hãy nêu thêm hai hợp chất khác."
    )
    long_text_2 = (
        "Lời mở đầu về phân loại liên kết. "
        "Liên kết cộng hóa trị được hình thành bằng cặp electron dùng chung. "
        "Trong phân tử H2O có hai cặp electron dùng chung. "
        "Hoạt động luyện tập ở cuối tiết."
    )
    unrelated_text = "Hôm nay sân trường tổ chức giải bóng đá giao hữu lớp 10."

    per_doc = [
        {"source_id": "v1", "document_name": "Hóa 10 - Ion", "records": [_record("v1", long_text_1, page=12)]},
        {"source_id": "v2", "document_name": "Hóa 10 - CHT", "records": [_record("v2", long_text_2, page=18)]},
        {"source_id": "v3", "document_name": "Bản tin", "records": [_record("v3", unrelated_text, page=2)]},
    ]

    def fake_reranker(_q: str, sentences: list[str]) -> list[float]:
        return [
            0.95 if ("lực hút" in s or "dùng chung" in s) else (0.01 if "bóng đá" in s else 0.12)
            for s in sentences
        ]

    res_ce = select_multidoc_evidence(
        "Tổng hợp kiến thức về liên kết hóa học",
        per_doc,
        score_sentences_fn=fake_reranker,
        sentences_per_doc=1,
    )
    assert res_ce["scoring_mode"] == "cross_encoder"
    assert [d["source_id"] for d in res_ce["selected_docs"]] == ["v1", "v2"]
    assert [d["source_id"] for d in res_ce["not_relevant_docs"]] == ["v3"]
    assert len(res_ce["records"]) == 2
    assert "Mục tiêu bài học" in res_ce["records"][0]["text"]
    assert "Ví dụ điển hình" in res_ce["records"][0]["text"]
    # Grounding invariants preserved verbatim on sliced records.
    enums = sentence_unit_enums(
        [
            {"id": f"S{i}", "text": r["text"], "record": r}
            for i, r in enumerate(res_ce["records"], 1)
        ]
    )
    assert "S1" in enums and "S2" in enums
    assert res_ce["records"][0]["page"] == 12

    # Lexical+dense fallback when reranker is unavailable.
    res_lex = select_multidoc_evidence(
        "Tổng hợp liên kết ion và liên kết cộng hóa trị",
        per_doc,
        score_sentences_fn=None,
    )
    assert res_lex["scoring_mode"] == "lexical_dense"
    assert [d["source_id"] for d in res_lex["not_relevant_docs"]] == ["v3"]

    # Hard cap at 12 docs for a 15-doc class with honest coverage note.
    docs_15 = [
        {
            "source_id": f"d{i}",
            "document_name": f"Tài liệu {i}",
            "records": [_record(f"d{i}", f"Ghi nhớ {i}: Nội dung trọng tâm hóa học phần {i}.", page=i)],
        }
        for i in range(1, 16)
    ]
    res_15 = select_multidoc_evidence(
        "Tổng hợp kiến thức trọng tâm hóa học từ các tài liệu",
        docs_15,
        total_documents=15,
        max_docs=12,
    )
    assert res_15["coverage"]["total_documents"] == 15
    assert res_15["coverage"]["considered_documents"] == 12
    assert res_15["coverage"]["truncated"] is True
    assert "12/15" in (res_15["coverage"]["summary_note"] or "")


def test_synthesize_contract_conflicts_registry_and_revocation_masking():
    assert ("qa.synthesize", VERSION) in {(e["name"], e["version"]) for e in catalog()}

    ev = [
        {
            "id": "S1",
            "title": "Tài liệu A",
            "text": "Nhiệt độ sôi chuẩn theo quy ước cũ là 100 độ.",
            "record": _record("docA", "Nhiệt độ sôi chuẩn theo quy ước cũ là 100 độ.", page=4, doc_name="Tài liệu A"),
        },
        {
            "id": "S2",
            "title": "Tài liệu B",
            "text": "Theo chuẩn mới IUPAC, nhiệt độ sôi chuẩn là 99.6 độ.",
            "record": _record("docB", "Theo chuẩn mới IUPAC, nhiệt độ sôi chuẩn là 99.6 độ.", page=9, doc_name="Tài liệu B"),
        },
    ]
    task_in = {
        "question": "Tổng hợp các tài liệu về nhiệt độ sôi chuẩn",
        "config": {"allow_general_knowledge": False},
        "coverage": {
            "total_documents": 15,
            "considered_documents": 12,
            "not_relevant_documents": 2,
            "truncated": True,
        },
    }
    schema = SYNTHESIZE.build_schema(task_in, ev)
    assert "conflicts" in str(schema) and "S1.1" in str(schema) and "S2.1" in str(schema)

    validated = SYNTHESIZE.validate(
        {
            "status": "answered",
            "claims": [
                {
                    "text": "Hai tài liệu nêu mốc 100 độ và 99.6 độ theo quy ước cũ và IUPAC.",
                    "basis": "source",
                    "cite": ["S1.1", "S2.1"],
                }
            ],
            "conflicts": [
                {"a": "S1.1", "b": "S1.1", "note": "Tự mâu thuẫn không hợp lệ phải bị loại"},
                {"a": "S1.1", "b": "S2.1", "note": "Tài liệu A ghi 100 độ còn Tài liệu B ghi 99.6 độ"},
            ],
            "missing_parts": [],
        },
        task_in,
        ev,
    )
    assert len(validated["conflicts"]) == 1
    assert validated["conflicts"][0]["a"]["source_id"] == "docA"
    assert validated["conflicts"][0]["b"]["source_id"] == "docB"
    assert validated["coverage"]["used_documents"] == 2
    assert "12/15" in validated["coverage"]["summary_note"]

    rendered = render_answer(
        validated,
        lambda sid, spans: {"document_name": sid, "page": spans[0]["page"]},
    )
    assert "12/15" in (rendered["notice"] or "")
    assert len(rendered["conflicts"]) == 1

    # Revoking docA must mask conflict side A and redact the conflict note (fail closed).
    masked = mask_revoked(rendered, {"docB"})
    assert masked["claims"][0]["citations"][0]["masked"] is True
    assert masked["claims"][0]["citations"][1]["source_id"] == "docB"
    assert masked["conflicts"][0]["a"]["masked"] is True
    assert masked["conflicts"][0]["b"]["source_id"] == "docB"
    assert "100" not in masked["conflicts"][0]["note"]
    assert "thu hồi" in masked["conflicts"][0]["note"]


def test_synthesize_coverage_guard_retries_once_and_recovers():
    import json

    ev = [
        {
            "id": f"S{i}",
            "title": f"Chuyên đề {i}",
            "text": f"Kiến thức trọng tâm số {i}.",
            "record": _record(f"doc{i}", f"Kiến thức trọng tâm số {i}.", page=i, doc_name=f"Chuyên đề {i}"),
        }
        for i in range(1, 5)
    ]
    seen_hints: list[dict | None] = []

    class _Pipeline:
        def run(self, spec, task_in, evidence, **_kw):
            msgs = spec.build_messages(task_in, evidence)
            user_payload = json.loads(msgs[1]["content"])
            seen_hints.append(user_payload.get("coverage_hint"))
            if len(seen_hints) == 1:
                raw = {
                    "status": "answered",
                    "claims": [{"text": "Ý 1.", "basis": "source", "cite": ["S1.1"]}],
                    "conflicts": [],
                    "missing_parts": [],
                }
            else:
                raw = {
                    "status": "answered",
                    "claims": [
                        {"text": "Ý 1.", "basis": "source", "cite": ["S1.1", "S2.1", "S3.1"]},
                    ],
                    "conflicts": [],
                    "missing_parts": [],
                }
            return TaskResult(spec.name, spec.version, ok=True, value=spec.validate(raw, task_in, evidence))

    res = synthesize_multidoc(
        _Pipeline(),
        question="Tổng hợp kiến thức từ 4 chuyên đề",
        evidence=ev,
        coverage={"total_documents": 4, "considered_documents": 4, "not_relevant_documents": 0, "truncated": False},
        config={"allow_general_knowledge": False},
        min_required_docs=3,
    )
    assert len(seen_hints) == 2
    assert set(seen_hints[1]["uncovered_documents"]) == {"Chuyên đề 2", "Chuyên đề 3", "Chuyên đề 4"}
    assert seen_hints[1]["min_required_documents"] == 3
    assert res["status"] == "answered"
    assert res["coverage"]["partial"] is False
    assert res["coverage"]["used_documents"] == 3


def test_synthesize_coverage_guard_fails_closed_when_still_partial():
    ev = [
        {
            "id": f"S{i}",
            "title": f"Tài liệu {i}",
            "text": f"Định nghĩa chuẩn {i}.",
            "record": _record(f"doc{i}", f"Định nghĩa chuẩn {i}.", page=i, doc_name=f"Tài liệu {i}"),
        }
        for i in range(1, 5)
    ]
    calls = {"n": 0}

    class _UnderCoveringPipeline:
        def run(self, spec, task_in, evidence, **_kw):
            calls["n"] += 1
            raw = {
                "status": "answered",
                "claims": [{"text": "Chỉ từ tài liệu 1.", "basis": "source", "cite": ["S1.1"]}],
                "conflicts": [],
                "missing_parts": [],
            }
            return TaskResult(spec.name, spec.version, ok=True, value=spec.validate(raw, task_in, evidence))

    res = synthesize_multidoc(
        _UnderCoveringPipeline(),
        question="Tổng hợp 4 tài liệu",
        evidence=ev,
        coverage={"total_documents": 4, "considered_documents": 4, "not_relevant_documents": 0, "truncated": False},
        config={"allow_general_knowledge": False},
        min_required_docs=3,
    )
    assert calls["n"] == 2
    assert res["status"] == "partially_answered"
    assert res["coverage"]["partial"] is True
    assert len(res["claims"]) == 1
    assert "coverage_partial" in res["flags"]
    assert any("Tài liệu 2" in part for part in res["missing_parts"])

