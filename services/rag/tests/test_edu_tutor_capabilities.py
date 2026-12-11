"""Unit tests for Phase 1 Educational Document QA capabilities:
1. Misconception correction & Rule C1 general-knowledge separation + clarification (`edu_tutor`)
2. Global / chapter-level section summary retrieval & `educational_structured_config`
3. Rolling 3-turn conversation history (`recent_turns`) & context-correction cues
"""
from __future__ import annotations

import json

import pytest

from services.rag.generation.rag_answer import (
    EDU_TUTOR_ANSWER_VERSION,
    answer_schema,
    messages_for,
    validate_answer,
)
from services.rag.pipeline import (
    EDU_TUTOR_RAG_VERSION,
    RagPipeline,
    educational_structured_config,
)
from services.rag.retrieval.conversation_state import (
    ConversationState,
    ConversationStateManager,
    ConversationStateQueryWriter,
)
from services.rag.retrieval.global_summary import (
    GLOBAL_SUMMARY_VERSION,
    build_global_section_context,
    is_global_summary_query,
)
from services.rag.search.retrieval_plan import SearchRequest, should_use_context_hint


class _CharCounter:
    identity = {"version": "test-char-counter-1", "unit": "chars"}

    def count(self, text: str) -> int:
        return len(text)

    def count_messages(self, messages) -> int:
        return sum(len(m.get("content", "")) for m in messages)


class _DummyEmbedder:
    identity = {"version": "test-embedder-1", "dim": 4}

    def encode_documents(self, texts):
        return [[1.0, 0.0, 0.0, 0.0] for _ in texts]

    def encode_queries(self, texts):
        return [[1.0, 0.0, 0.0, 0.0] for _ in texts]


class _StaticGenerator:
    def __init__(self, payload: dict):
        self.payload = payload
        self.counter = _CharCounter()
        self.identity = {"version": "test-gen-1", "model": "fake-edu"}
        self.context_tokens = 8192
        self.max_new_tokens = 512

    def count_messages(self, messages) -> int:
        return self.counter.count_messages(messages)

    def generate(self, messages, schema):
        return {
            "text": json.dumps(self.payload, ensure_ascii=False),
            "finish_reason": "stop",
            "usage": {"prompt_tokens": 50, "completion_tokens": 40},
        }


def _sample_evidence():
    return [
        {
            "id": "S1",
            "text": "Trong chân không, mọi vật rơi tự do với cùng gia tốc g không phụ thuộc khối lượng.",
            "record": {
                "id": "c1",
                "source_id": "src-phys-1",
                "source_spans": [{"source_start": 0, "source_end": 84}],
            },
        },
        {
            "id": "S2",
            "text": "Định luật II Newton phát biểu: F = m * a.",
            "record": {
                "id": "c2",
                "source_id": "src-phys-1",
                "source_spans": [{"source_start": 85, "source_end": 125}],
            },
        },
    ]


def test_edu_tutor_misconception_corrected_validation_and_rendering():
    evidence = _sample_evidence()
    payload = {
        "status": "misconception_corrected",
        "correction_note": "Vật nặng không rơi nhanh hơn vật nhẹ trong chân không.",
        "claims": [
            {
                "text": "Trong chân không, mọi vật rơi tự do với cùng gia tốc g không phụ thuộc khối lượng.",
                "evidence": [{"id": "S1"}],
            }
        ],
        "general_knowledge_note": "",
        "clarification_question": "",
        "media_refs": [],
    }
    validated = validate_answer(
        {"finish_reason": "stop", "text": json.dumps(payload, ensure_ascii=False)},
        evidence,
        policy="edu_tutor",
    )
    assert validated["version"] == EDU_TUTOR_ANSWER_VERSION
    assert validated["status"] == "misconception_corrected"
    assert validated["correction_note"] == payload["correction_note"]
    assert validated["has_general_knowledge"] is False
    assert "[Đính chính hiểu lầm]:" in validated["answer"]
    assert "[S1]" in validated["answer"]


def test_edu_tutor_rule_c1_general_knowledge_separation_and_no_fake_citation():
    evidence = _sample_evidence()
    valid_payload = {
        "status": "answered",
        "correction_note": "",
        "claims": [
            {
                "text": "Định luật II Newton có công thức F = m * a.",
                "evidence": [{"id": "S2"}],
            }
        ],
        "general_knowledge_note": "Ví dụ đời sống: đẩy một chiếc xe đẩy nhẹ cần lực nhỏ hơn đẩy xe chở đầy hàng.",
        "clarification_question": "",
        "media_refs": [],
    }
    validated = validate_answer(
        {"finish_reason": "stop", "text": json.dumps(valid_payload, ensure_ascii=False)},
        evidence,
        policy="edu_tutor",
    )
    assert validated["status"] == "answered"
    assert validated["has_general_knowledge"] is True
    assert "[Kiến thức chung bổ sung - không trích từ tài liệu lớp]:" in validated["answer"]

    fake_citation_payload = {
        **valid_payload,
        "general_knowledge_note": "Ví dụ đời sống được nêu ở [S2].",
    }
    with pytest.raises(ValueError, match="general_knowledge_note_cannot_cite_sources"):
        validate_answer(
            {"finish_reason": "stop", "text": json.dumps(fake_citation_payload, ensure_ascii=False)},
            evidence,
            policy="edu_tutor",
        )


def test_edu_tutor_needs_clarification_and_prompt_schema():
    evidence = _sample_evidence()
    messages = messages_for(
        "Giải thích định luật này đi",
        evidence,
        policy="edu_tutor",
    )
    schema = answer_schema(evidence, policy="edu_tutor")
    assert len(messages) == 2
    assert "misconception_corrected" in schema["properties"]["status"]["enum"]
    assert "needs_clarification" in schema["properties"]["status"]["enum"]

    clar_payload = {
        "status": "needs_clarification",
        "correction_note": "",
        "claims": [],
        "general_knowledge_note": "",
        "clarification_question": "Em muốn hỏi về định luật rơi tự do hay định luật II Newton?",
        "media_refs": [],
    }
    validated = validate_answer(
        {"finish_reason": "stop", "text": json.dumps(clar_payload, ensure_ascii=False)},
        evidence,
        policy="edu_tutor",
    )
    assert validated["status"] == "needs_clarification"
    assert validated["claims"] == []
    assert validated["answer"] == clar_payload["clarification_question"]


class _FakeGlobalRetriever:
    def __init__(self, context_payload: dict):
        self.context_payload = context_payload
        self.counter = _CharCounter()
        self.identity = {"version": "fake-global-retriever-1"}
        self.children = {item["id"]: item for item in context_payload["items"]}

    def retrieve(self, request, *, authorize, **_kwargs):
        allowed = authorize()
        items = [it for it in self.context_payload["items"] if it["id"] in allowed]
        ctx = {**self.context_payload, "items": items, "sections_covered": len(items)}
        return {"context": ctx, "results": [], "trace": {"mode": ctx["mode"]}}


def test_global_summary_retrieval_and_authorization_isolation():
    assert is_global_summary_query("Tóm tắt kiến thức chương 3") is True
    assert is_global_summary_query("Kiến thức trọng tâm của tài liệu là gì?") is True
    assert is_global_summary_query("Định luật II Newton là gì?") is False

    cfg = educational_structured_config()
    assert cfg.enable_global_summary is True
    assert "structure" in cfg.arms
    assert "section" in cfg.arms

    children = {
        "c3_1a": {
            "id": "c3_1a",
            "source_id": "phys-ch3",
            "section_id": "s3.1",
            "section_path": ["Chương 3: Động lực học", "3.1 Định luật I Newton"],
            "text": "Định luật I Newton về quán tính: vật giữ nguyên trạng thái khi hợp lực bằng 0.",
            "source_spans": [{"source_start": 0, "source_end": 78}],
        },
        "c3_1b": {
            "id": "c3_1b",
            "source_id": "phys-ch3",
            "section_id": "s3.1",
            "section_path": ["Chương 3: Động lực học", "3.1 Định luật I Newton"],
            "text": "Đoạn thứ 2 của mục 3.1 không nên thay thế mục 3.2 và 3.3.",
            "source_spans": [{"source_start": 79, "source_end": 135}],
        },
        "c3_2": {
            "id": "c3_2",
            "source_id": "phys-ch3",
            "section_id": "s3.2",
            "section_path": ["Chương 3: Động lực học", "3.2 Định luật II Newton"],
            "text": "Định luật II Newton: gia tốc tỉ lệ thuận với lực tác dụng (F = m * a).",
            "source_spans": [{"source_start": 136, "source_end": 206}],
        },
        "c3_3": {
            "id": "c3_3",
            "source_id": "phys-ch3",
            "section_id": "s3.3",
            "section_path": ["Chương 3: Động lực học", "3.3 Định luật III Newton"],
            "text": "Định luật III Newton: lực và phản lực cùng độ lớn, ngược chiều.",
            "source_spans": [{"source_start": 207, "source_end": 270}],
        },
        "c4_1": {
            "id": "c4_1",
            "source_id": "phys-ch4",
            "section_id": "s4.1",
            "section_path": ["Chương 4: Công và năng lượng", "4.1 Động năng"],
            "text": "Động năng của vật có khối lượng m chuyển động với vận tốc v là Wd = 1/2 m v^2.",
            "source_spans": [{"source_start": 0, "source_end": 78}],
        },
        "c3_secret": {
            "id": "c3_secret",
            "source_id": "secret-teacher-exam",
            "section_id": "s3-secret",
            "section_path": ["Chương 3: Đề thi mật"],
            "text": "Đáp án mật đề thi cuối kỳ chương 3 chỉ dành cho giáo viên.",
            "source_spans": [{"source_start": 0, "source_end": 58}],
        },
    }
    row_ids = list(children.keys())
    # Authorize only phys-ch3 and phys-ch4 (c3_secret is NOT authorized).
    eligible_ids = {"c3_1a", "c3_1b", "c3_2", "c3_3", "c4_1"}

    ctx = build_global_section_context(
        children,
        row_ids,
        eligible_ids,
        query="Tóm tắt chương 3",
        counter=_CharCounter(),
        max_tokens=4096,
    )
    assert ctx["version"] == GLOBAL_SUMMARY_VERSION
    assert ctx["mode"] == "global_section_overview"
    assert ctx["chapter_filtered"] is True
    # One lead chunk per distinct section in Chapter 3 (s3.1, s3.2, s3.3).
    assert ctx["sections_covered"] == 3
    assert [it["id"] for it in ctx["items"]] == ["c3_1a", "c3_2", "c3_3"]
    assert "Đáp án mật" not in ctx["context"]

    # Without chapter anchor, covers all authorized sections across chapters (3 + 1 = 4).
    all_ctx = build_global_section_context(
        children,
        row_ids,
        eligible_ids,
        query="Kiến thức trọng tâm của tài liệu là gì?",
        counter=_CharCounter(),
        max_tokens=4096,
    )
    assert all_ctx["chapter_filtered"] is False
    assert all_ctx["sections_covered"] == 4
    assert "c3_secret" not in [it["id"] for it in all_ctx["items"]]

    # Pipeline integration with edu_tutor policy.
    gen = _StaticGenerator({
        "status": "answered",
        "correction_note": "",
        "claims": [
            {"text": "Chương 3 gồm 3 định luật Newton về quán tính, F = ma và lực-phản lực.", "evidence": [{"id": "S1"}]}
        ],
        "general_knowledge_note": "",
        "clarification_question": "",
        "media_refs": [],
    })
    retriever = _FakeGlobalRetriever(ctx)
    pipe = RagPipeline(retriever, generator=gen, answer_policy="edu_tutor")
    assert pipe.identity["version"] == EDU_TUTOR_RAG_VERSION
    req = SearchRequest(query="Tóm tắt chương 3")
    out = pipe.answer(req, authorize=lambda: {"c3_1a", "c3_2", "c3_3"})
    assert out["status"] == "answered"
    assert out["retrieval"]["context"]["mode"] == "global_section_overview"


def test_conversation_state_rolling_turns_context_correction_and_revocation():
    manager = ConversationStateManager()
    writer = ConversationStateQueryWriter(manager)

    for idx in range(1, 5):
        req = SearchRequest(query=f"Câu hỏi số {idx} về Động lượng")
        res = {
            "claims": [{"text": f"Bước {idx} giải bài tập động lượng", "evidence": [{"id": "S1"}]}],
            "evidence": [
                {
                    "id": "S1",
                    "record": {
                        "source_id": "src-momentum",
                        "title": "Động lượng",
                        "text": f"Nội dung bước {idx} về bảo toàn động lượng.",
                    },
                }
            ],
        }
        manager.record_result(req, res)

    snap = manager.snapshot()
    assert snap.turn_count == 4
    # Bounded to the latest 3 turns.
    assert len(snap.recent_turns) == 3
    assert snap.recent_turns[0][0] == "Câu hỏi số 2 về Động lượng"
    assert snap.recent_turns[-1][0] == "Câu hỏi số 4 về Động lượng"

    hint = snap.context_hint(include_snippets=False)
    assert "Lịch sử gần đây:" in hint
    assert "Bước 4 giải bài tập động lượng" in hint

    # Follow-up step reference & context-correction cues activate context hint & rewrite.
    step_req = SearchRequest(query="Giải thích kỹ hơn bước 2")
    assert should_use_context_hint(step_req.query, hint) is True
    assert "Động lượng" in writer.rewrite(step_req)

    correction_req = SearchRequest(query="Ý em là bài 3, không phải bài 2")
    assert should_use_context_hint(correction_req.query, hint) is True
    assert "Động lượng" in writer.rewrite(correction_req)

    # Revoking src-momentum must wipe recent_turns fail-closed.
    assert manager.restrict_sources(frozenset({"other-source"})) is False
    wiped = manager.snapshot()
    assert wiped.recent_turns == ()
    assert wiped.summary == ""
    assert wiped.entities == ()
    assert isinstance(wiped, ConversationState)


def test_cross_document_round_robin_global_synthesis_over_12_docs():
    # 12 documents, doc-0 has 10 sections, docs 1..11 have 2 sections each.
    # Round-robin MUST cover all 12 documents within max_sections=16!
    children = {}
    row_ids = []
    for d in range(12):
        n_sec = 10 if d == 0 else 2
        for s in range(n_sec):
            cid = f"d{d}_s{s}"
            row_ids.append(cid)
            children[cid] = {
                "id": cid,
                "source_id": f"doc-{d}",
                "section_id": f"sec-{s}",
                "section_path": [f"Tài liệu {d}", f"Mục {s}"],
                "text": f"Nội dung trọng tâm của tài liệu {d}, mục {s}.",
                "source_spans": [{"source_start": 0, "source_end": 40}],
            }

    assert is_global_summary_query("Tổng hợp kiến thức toàn khóa học across all documents") is True
    ctx = build_global_section_context(
        children,
        row_ids,
        set(row_ids),
        query="Tổng hợp toàn bộ tài liệu các chương",
        counter=_CharCounter(),
        max_tokens=8192,
        max_sections=16,
    )
    assert ctx["documents_total"] == 12
    assert ctx["documents_covered"] == 12
    assert ctx["sections_covered"] == 16


def test_premise_verifier_handles_edu_tutor_statuses_and_shadow_preprocess_and_vlm_fallback(tmp_path):
    import cv2
    import numpy as np
    from services.rag.citations.answerability import PremiseAwareAnswerabilityVerifier
    from services.rag.idp.documents.preprocess import (
        analyze_page,
        detect_coarse_orientation,
        preprocess_image,
    )
    from services.rag.idp.vlm_enricher import enrich_canonical_figures_vlm

    # 1. PremiseAwareAnswerabilityVerifier returns not_needed on misconception_corrected & needs_clarification
    verifier = PremiseAwareAnswerabilityVerifier(_StaticGenerator({"decisions": []}))
    r_misc = verifier.verify("q?", {"status": "misconception_corrected", "claims": [{"text": "x"}]}, [])
    assert r_misc["state"] == "not_needed"
    r_clar = verifier.verify("q?", {"status": "needs_clarification", "claims": []}, [])
    assert r_clar["state"] == "not_needed"

    # 2. Shadowed phone-photo scan triggers uneven_illumination and normalizes cleanly
    img = np.full((240, 240, 3), 240, dtype=np.uint8)
    # Dark shadow on right half -> spread > 45
    img[:, 120:] = 140
    cv2.putText(img, "F = ma", (20, 120), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (20, 20, 20), 2)
    src_img = tmp_path / "shadow.png"
    out_img = tmp_path / "shadow_clean.png"
    cv2.imwrite(str(src_img), img)
    analysis = analyze_page(src_img)
    assert analysis["uneven_illumination"] is True
    preprocess_image(src_img, out_img, analysis)
    assert out_img.is_file()
    assert detect_coarse_orientation(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)) in {0, 90}

    # 3. VLM enricher uses fallback_generator on primary 503, and tags needs_vlm_retry when both fail
    crop = tmp_path / "fig1.png"
    cv2.imwrite(str(crop), img)
    canon = {
        "pages": [{
            "page_number": 1,
            "blocks": [{"block_id": "b1", "type": "Chart", "block_crop_path": str(crop)}],
        }]
    }

    class _FailGen:
        def generate(self, *_a, **_kw):
            raise RuntimeError("HTTP 503 Service Unavailable")

    class _OkVlmGen:
        def generate(self, *_a, **_kw):
            return {
                "finish_reason": "stop",
                "text": json.dumps({
                    "figure_kind": "informative",
                    "label": "Hình 1",
                    "description": "Biểu đồ định luật II Newton.",
                    "key_facts": ["F = ma"],
                }, ensure_ascii=False),
            }

    enriched, stats = enrich_canonical_figures_vlm(
        canon, base_dir=tmp_path, generator=_FailGen(), fallback_generator=_OkVlmGen()
    )
    assert stats["fallback_used"] == 1
    assert stats["informative"] == 1
    assert enriched["pages"][0]["blocks"][0].get("needs_vlm_retry") is None

    failed_canon, fstats = enrich_canonical_figures_vlm(
        canon, base_dir=tmp_path, generator=_FailGen(), fallback_generator=None
    )
    assert fstats["failed"] == 1
    assert failed_canon["pages"][0]["blocks"][0]["needs_vlm_retry"] is True


def test_edu_tutor_schema_retry_and_cove_premise_verifier_and_multiturn_fast_followup():
    from services.rag.citations.answerability import PremiseAwareAnswerabilityVerifier
    from services.rag.retrieval.conversation_state import (
        ConversationAwareMultiHopPlanner,
        ConversationState,
        ConversationStateManager,
        ConversationStateQueryWriter,
    )
    from services.rag.retrieval.multihop import MultiHopDecision

    # 1. edu_tutor 1-shot corrective retry recovers from answer_status_claims_conflict
    calls = {"n": 0}

    class _FlakyEduGen:
        def __init__(self):
            self.counter = _CharCounter()
            self.identity = {"version": "flaky-edu-1"}
            self.context_tokens = 8192
            self.max_new_tokens = 256

        def count_messages(self, messages):
            return self.counter.count_messages(messages)

        def generate(self, messages, schema):
            calls["n"] += 1
            if calls["n"] == 1:
                # Invalid: answered with empty claims
                return {
                    "finish_reason": "stop",
                    "text": json.dumps({
                        "status": "answered", "correction_note": "", "claims": [],
                        "general_knowledge_note": "", "clarification_question": "", "media_refs": [],
                    }),
                }
            return {
                "finish_reason": "stop",
                "text": json.dumps({
                    "status": "answered", "correction_note": "",
                    "claims": [{"text": "F = m * a", "evidence": [{"id": "S1"}]}],
                    "general_knowledge_note": "", "clarification_question": "", "media_refs": [],
                }),
            }

    ctx = {
        "version": "t-ctx-1", "mode": "direct", "context": "[c1]\nĐịnh luật II Newton: F = m * a.",
        "items": [{
            "id": "c1", "source_id": "s1", "section_id": "sec1", "section_path": ["Vật lí"],
            "text": "Định luật II Newton: F = m * a.", "child_ids": ["c1"],
            "source_spans": [{"source_start": 0, "source_end": 32}],
        }],
        "budget_count": 32, "budget_unit": "tokens", "seed_child_ids": ["c1"],
        "skipped_budget_child_ids": [], "added_context_child_ids": [], "grants_authorization": False,
    }
    pipe = RagPipeline(_FakeGlobalRetriever(ctx), generator=_FlakyEduGen(), answer_policy="edu_tutor")
    res = pipe.answer(SearchRequest("F = ma?"), authorize=lambda: {"c1"})
    assert res["status"] == "answered"
    assert calls["n"] == 2
    assert "edu_tutor_schema_retry" in str(res["trace"].get("answer_fallback"))

    # 2. PremiseAwareAnswerabilityVerifier requires rationale + filters when any check is False
    cove_gen = _StaticGenerator({
        "decisions": [{
            "claim_id": "C1",
            "rationale": "Evidence says X influenced Y, but question asks if Y influenced X (reversed).",
            "subject_match": True,
            "relation_direction_match": False,
            "premise_and_scope_match": True,
            "answerable": True,
        }]
    })
    v = PremiseAwareAnswerabilityVerifier(cove_gen)
    ev = [{
        "id": "S1", "text": "X influenced Y.",
        "record": {
            "source_id": "src-1", "text": "X influenced Y.",
            "source_spans": [{"start": 0, "end": 15, "source_start": 0, "source_end": 15}],
        },
    }]
    ans = {"status": "answered", "claims": [{"text": "X influenced Y.", "evidence": [{"id": "S1"}]}]}
    vout = v.verify("How did Y influence X?", ans, ev)
    assert vout["state"] == "completed"
    assert vout["all_filtered"] is True
    assert vout["decisions"][0]["answerable"] is False

    # 3. ConversationAwareMultiHopPlanner.plan_follow_up skips slow model follow-up on simple anaphoric turn
    mgr = ConversationStateManager(
        state=ConversationState(
            summary="Động lượng là tích của khối lượng và vận tốc.",
            entities=("Động lượng",),
            turn_count=1,
        )
    )
    writer = ConversationStateQueryWriter(mgr)
    follow_up_called = {"n": 0}

    class _SlowPlanner:
        identity = {"version": "slow-1"}
        def plan(self, _req):
            return MultiHopDecision()
        def plan_follow_up(self, _req, _ev, *, prior_queries=()):
            follow_up_called["n"] += 1
            return MultiHopDecision(mode="decompose", queries=("extra",))

    composed = ConversationAwareMultiHopPlanner(writer, _SlowPlanner())
    dec = composed.plan_follow_up(SearchRequest("Nó có đơn vị gì?"), [])
    assert dec.mode == "direct"
    assert follow_up_called["n"] == 0
