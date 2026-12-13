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


def test_multiturn_always_passes_recent_turns_and_focus_without_regex_and_fails_closed_on_revoke():
    """Implicit follow-ups with ZERO pronouns/keywords still receive bounded recent_turns
    in the LLM messages array and soft focus_source_ids, while revoking a prior source
    fail-closed wipes all history from messages and focus_source_ids."""
    from services.rag.pipeline import RagPipeline
    from services.rag.retrieval.conversation_state import ConversationStateManager
    from services.rag.search.retrieval_plan import SearchRequest

    captured_messages = []
    captured_requests = []

    class _CapturingRetriever(_FakeGlobalRetriever):
        def __init__(self, ctx):
            super().__init__(ctx)
            self.current_ctx = ctx
            self.children = {
                "c1": {"id": "c1", "source_id": "s1", "retrieval_eligible": True},
                "c2": {"id": "c2", "source_id": "s2", "retrieval_eligible": True},
            }

        def retrieve(self, request, *, authorize):
            captured_requests.append(request)
            authorize()
            return {"context": self.current_ctx, "trace": {}}

    class _CapturingEduGen:
        def __init__(self):
            self.counter = _CharCounter()
            self.identity = {"version": "cap-edu-1"}
            self.context_tokens = 8192
            self.max_new_tokens = 256

        def count_messages(self, messages):
            return self.counter.count_messages(messages)

        def generate(self, messages, schema=None):
            captured_messages.append(messages)
            return {
                "finish_reason": "stop",
                "text": json.dumps({
                    "status": "answered",
                    "correction_note": "",
                    "claims": [{"text": "Chính sách nghỉ phép áp dụng 12 ngày.", "evidence": [{"id": "S1"}]}],
                    "general_knowledge_note": "",
                    "clarification_question": "",
                    "media_refs": [],
                }),
            }

    ctx = {
        "version": "t-ctx-1", "mode": "direct",
        "context": "[c1]\nChính sách nghỉ phép năm 2024 và 2025 áp dụng 12 ngày.",
        "items": [{
            "id": "c1", "source_id": "s1", "section_id": "sec1", "section_path": ["Quy định"],
            "text": "Chính sách nghỉ phép năm 2024 và 2025 áp dụng 12 ngày.", "child_ids": ["c1"],
            "source_spans": [{"source_start": 0, "source_end": 55}],
        }],
        "budget_count": 48, "budget_unit": "tokens", "seed_child_ids": ["c1"],
        "skipped_budget_child_ids": [], "added_context_child_ids": [], "grants_authorization": False,
    }
    state = ConversationStateManager()
    pipe = RagPipeline(_CapturingRetriever(ctx), generator=_CapturingEduGen(), answer_policy="edu_tutor")

    # Turn 1: single-turn (empty state -> no conversation_history in JSON payload)
    res1 = pipe.answer(
        SearchRequest("Chính sách nghỉ phép năm 2024 quy định bao nhiêu ngày?"),
        authorize=lambda: {"c1", "c2"},
        conversation_state=state,
    )
    assert res1["status"] == "answered"
    assert len(captured_messages[-1]) == 2
    payload1 = json.loads(captured_messages[-1][-1]["content"])
    assert "conversation_history" not in payload1
    assert captured_requests[-1].focus_source_ids == frozenset()

    # Turn 2: implicit follow-up with ZERO pronouns or continuation keywords
    res2 = pipe.answer(
        SearchRequest("Năm 2025 áp dụng mức nào?"),
        authorize=lambda: {"c1", "c2"},
        conversation_state=state,
    )
    assert res2["status"] == "answered"
    msgs2 = captured_messages[-1]
    assert len(msgs2) == 2  # stays clean [system, user(JSON)] with no plain-text assistant clash
    payload2 = json.loads(msgs2[-1]["content"])
    assert len(payload2["conversation_history"]) == 1
    assert "2024" in payload2["conversation_history"][0]["user"]
    assert "12 ngày" in payload2["conversation_history"][0]["assistant"]
    assert captured_requests[-1].focus_source_ids == frozenset({"s1"})

    # Turn 3: revoke s1 -> fail-closed wipes recent_turns and focus_source_ids!
    ctx_s2 = {
        "version": "t-ctx-1", "mode": "direct",
        "context": "[c2]\nTài liệu khác.",
        "items": [{
            "id": "c2", "source_id": "s2", "section_id": "sec2", "section_path": ["Khác"],
            "text": "Tài liệu khác.", "child_ids": ["c2"],
            "source_spans": [{"source_start": 0, "source_end": 14}],
        }],
        "budget_count": 20, "budget_unit": "tokens", "seed_child_ids": ["c2"],
        "skipped_budget_child_ids": [], "added_context_child_ids": [], "grants_authorization": False,
    }
    pipe.retriever.current_ctx = ctx_s2
    res3 = pipe.answer(
        SearchRequest("Nội dung tài liệu khác là gì?"),
        authorize=lambda: {"c2"},
        conversation_state=state,
    )
    assert res3["status"] == "answered"
    msgs3 = captured_messages[-1]
    assert len(msgs3) == 2
    payload3 = json.loads(msgs3[-1]["content"])
    assert "conversation_history" not in payload3  # revoked s1 history MUST NOT leak
    assert captured_requests[-1].focus_source_ids == frozenset()
    assert res3["trace"]["conversation_state"]["invalidated_previous_state"] is True


def test_model_conversation_rewriter_composes_with_planner_and_keeps_edu_tutor_for_multipart_followup():
    """ModelConversationQueryRewriter receives recent_turns, composes with ConversationAwareMultiHopPlanner,
    and single-hop conversational multi-part questions (? ... ?) stay on edu_tutor."""
    from services.rag.pipeline import RagPipeline
    from services.rag.retrieval.conversation_state import (
        ConversationAwareMultiHopPlanner,
        ConversationState,
        ConversationStateManager,
        ModelConversationQueryRewriter,
    )
    from services.rag.retrieval.multihop import MultiHopDecision
    from services.rag.search.retrieval_plan import SearchRequest

    rewrite_payloads = []
    answer_policies_seen = []

    class _RewriterAndEduGen:
        def __init__(self):
            self.counter = _CharCounter()
            self.identity = {"version": "rw-edu-1"}
            self.context_tokens = 8192
            self.max_new_tokens = 256

        def count_messages(self, messages):
            return self.counter.count_messages(messages)

        def generate(self, messages, schema=None):
            props = (schema or {}).get("properties", {})
            if "standalone_query" in props:
                rewrite_payloads.append(json.loads(messages[-1]["content"]))
                return {
                    "finish_reason": "stop",
                    "text": json.dumps({
                        "rewrite_required": True,
                        "standalone_query": "Ai là mục tiêu bán hàng và giá các sản phẩm công nghệ nano là bao nhiêu?",
                    }),
                }
            answer_policies_seen.append("reasoned_synthesis" if "facts" in props else "edu_tutor")
            return {
                "finish_reason": "stop",
                "text": json.dumps({
                    "status": "answered",
                    "correction_note": "",
                    "claims": [{"text": "Mục tiêu là bệnh viện, giá 10 USD.", "evidence": [{"id": "S1"}]}],
                    "general_knowledge_note": "",
                    "clarification_question": "",
                    "media_refs": [],
                }),
            }

    class _NoopPlanner:
        identity = {"version": "noop-planner-1"}

        def plan(self, _req):
            return MultiHopDecision()

    ctx = {
        "version": "t-ctx-1", "mode": "direct",
        "context": "[c1]\nSản phẩm công nghệ nano hướng tới bệnh viện với giá 10 USD.",
        "items": [{
            "id": "c1", "source_id": "s1", "section_id": "sec1", "section_path": ["Nano"],
            "text": "Sản phẩm công nghệ nano hướng tới bệnh viện với giá 10 USD.", "child_ids": ["c1"],
            "source_spans": [{"source_start": 0, "source_end": 58}],
        }],
        "budget_count": 48, "budget_unit": "tokens", "seed_child_ids": ["c1"],
        "skipped_budget_child_ids": [], "added_context_child_ids": [], "grants_authorization": False,
    }
    gen = _RewriterAndEduGen()
    rewriter = ModelConversationQueryRewriter(gen)
    state = ConversationStateManager(
        state=ConversationState(
            summary="Công nghệ nano ứng dụng trong y tế.",
            last_query="Công nghệ nano ứng dụng ở đâu?",
            retrieved_source_ids=("s1",),
            recent_turns=(("Công nghệ nano ứng dụng ở đâu?", "Ứng dụng trong y tế."),),
            turn_count=1,
        )
    )
    # Direct composition with ConversationAwareMultiHopPlanner must succeed
    composed = ConversationAwareMultiHopPlanner(rewriter(state), _NoopPlanner())
    assert composed.state_writer is not None

    class _Ret(_FakeGlobalRetriever):
        def __init__(self, c):
            super().__init__(c)
            self.children = {"c1": {"id": "c1", "source_id": "s1", "retrieval_eligible": True}}

        def retrieve(self, _req, *, authorize):
            authorize()
            return {"context": ctx, "trace": {}}

    pipe = RagPipeline(
        _Ret(ctx),
        generator=gen,
        answer_policy="edu_tutor",
        multihop_planner=_NoopPlanner(),
        conversation_query_rewriter=rewriter,
    )
    res = pipe.answer(
        SearchRequest("Ai là mục tiêu bán hàng? Và những sản phẩm này có giá bao nhiêu?"),
        authorize=lambda: {"c1"},
        conversation_state=state,
    )
    assert res["status"] == "answered"
    assert len(rewrite_payloads) == 1
    assert len(rewrite_payloads[0]["conversation"]["recent_turns"]) == 1
    assert answer_policies_seen == ["edu_tutor"]


def test_http_cross_encoder_reranker_and_selective_thinking_forwarding(monkeypatch):
    """Verify HttpCrossEncoderReranker (NIM + standard format, PairBudgetError, HTTPS gate)
    and selective_thinking forwarding through ResilientGenerator only on synthesis queries."""
    import io
    import numpy as np
    from services.rag.pipeline import RagPipeline
    from services.rag.retrieval.reranker import HttpCrossEncoderReranker
    from services.rag.retrieval.retrieval import PairBudgetError
    from services.rag.search.retrieval_plan import SearchRequest
    from services.rag.serving.live_loader import build_reranker
    from services.rag.serving.resilience import ResilientGenerator

    # 1. URL validation: public HTTP rejected, localhost HTTP & HTTPS allowed
    with pytest.raises(ValueError):
        HttpCrossEncoderReranker(url="http://example.com/rerank", api_key="k")
    r_local = HttpCrossEncoderReranker(url="http://localhost:8080/rerank", api_format="standard", max_pairs=2)
    with pytest.raises(PairBudgetError):
        r_local.score("q", ["a", "b", "c"])

    # 2. NIM format parsing + out-of-order index alignment
    r_nim = HttpCrossEncoderReranker(
        url="https://ai.api.nvidia.com/v1/retrieval/baai/bge-reranker-v2-m3/reranking",
        api_key="test-key",
        api_format="nim",
    )

    class _FakeResp:
        def __init__(self, body: dict):
            self._buf = io.BytesIO(json.dumps(body).encode("utf-8"))
        def read(self):
            return self._buf.read()
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False

    monkeypatch.setattr(
        r_nim._opener,
        "open",
        lambda req, timeout=8.0: _FakeResp({"rankings": [{"index": 1, "logit": 4.2}, {"index": 0, "logit": -1.5}]}),
    )
    scores, stats = r_nim.score("q", ["doc0", "doc1"])
    assert scores.dtype == np.float32
    assert np.allclose(scores, np.array([-1.5, 4.2], dtype=np.float32))
    assert stats["pairs"] == 2

    # 3. Standard format parsing (Jina/Cohere/TEI)
    monkeypatch.setattr(
        r_local._opener,
        "open",
        lambda req, timeout=8.0: _FakeResp({"results": [{"index": 0, "relevance_score": 0.91}, {"index": 1, "relevance_score": 0.12}]}),
    )
    scores2, _ = r_local.score("q", ["doc0", "doc1"])
    assert np.allclose(scores2, np.array([0.91, 0.12], dtype=np.float32))

    # 4. build_reranker env wiring
    monkeypatch.setenv("RAG_ENABLE_RERANKER", "false")
    assert build_reranker() is None
    monkeypatch.setenv("RAG_ENABLE_RERANKER", "auto")
    monkeypatch.setenv("RAG_RERANKER_URL", "http://localhost:8080/rerank")
    monkeypatch.setenv("RAG_RERANKER_FORMAT", "standard")
    built = build_reranker()
    assert isinstance(built, HttpCrossEncoderReranker)
    assert built.api_format == "standard"

    # 5. Selective thinking: direct query does NOT pass enable_thinking=True;
    #    synthesis query DOES pass enable_thinking=True, max_tokens=4096 through ResilientGenerator!
    seen_kwargs = []

    class _ThinkingCapableGen:
        def __init__(self):
            self.counter = _CharCounter()
            self.identity = {"version": "think-gen-1"}
            self.context_tokens = 8192
            self.max_new_tokens = 512

        def count_messages(self, messages):
            return self.counter.count_messages(messages)

        def generate(self, messages, schema=None, *, enable_thinking=None, max_tokens=None):
            seen_kwargs.append({"enable_thinking": enable_thinking, "max_tokens": max_tokens})
            props = (schema or {}).get("properties", {})
            if "facts" in props:
                return {
                    "finish_reason": "stop",
                    "text": json.dumps({
                        "status": "answered",
                        "facts": [
                            {"subject": "A", "subject_type": "person", "relation": "born_in", "object": "Hà Nội", "object_type": "city", "quote": "A sinh tại Hà Nội.", "quote_source_id": "S1", "evidence": [{"id": "S1"}], "depends_on": None},
                            {"subject": "B", "subject_type": "person", "relation": "born_in", "object": "Hà Nội", "object_type": "city", "quote": "B sinh tại Hà Nội.", "quote_source_id": "S1", "evidence": [{"id": "S1"}], "depends_on": None},
                        ],
                        "answer_fact_indices": [0, 1],
                        "operation": "compare",
                        "answer": "Có, cả A và B đều sinh tại Hà Nội.",
                        "evidence": [{"id": "S1"}],
                    }, ensure_ascii=False),
                }
            return {
                "finish_reason": "stop",
                "text": json.dumps({
                    "status": "answered",
                    "correction_note": "",
                    "claims": [{"text": "A sinh tại Hà Nội.", "evidence": [{"id": "S1"}]}],
                    "general_knowledge_note": "",
                    "clarification_question": "",
                    "media_refs": [],
                }, ensure_ascii=False),
            }

    ctx = {
        "version": "t-ctx-1", "mode": "direct",
        "context": "[c1]\nA sinh tại Hà Nội. B sinh tại Hà Nội.",
        "items": [{
            "id": "c1", "source_id": "s1", "section_id": "sec1", "section_path": ["Tiểu sử"],
            "text": "A sinh tại Hà Nội. B sinh tại Hà Nội.", "child_ids": ["c1"],
            "source_spans": [{"start": 0, "end": 37, "source_start": 0, "source_end": 37}],
        }],
        "budget_count": 37, "budget_unit": "tokens", "seed_child_ids": ["c1"],
        "skipped_budget_child_ids": [], "added_context_child_ids": [], "grants_authorization": False,
    }

    class _Ret(_FakeGlobalRetriever):
        def __init__(self, c):
            super().__init__(c)
            self.children = {"c1": {"id": "c1", "source_id": "s1", "retrieval_eligible": True}}
        def retrieve(self, _req, *, authorize):
            authorize()
            return {"context": ctx, "trace": {}}

    resilient = ResilientGenerator(_ThinkingCapableGen())
    pipe = RagPipeline(
        _Ret(ctx),
        generator=resilient,
        answer_policy="edu_tutor",
        selective_thinking=True,
        thinking_max_tokens=4096,
    )

    # Direct query -> fast path (no thinking)
    r1 = pipe.answer(SearchRequest("A sinh ở đâu?"), authorize=lambda: {"c1"})
    assert r1["status"] == "answered"
    assert seen_kwargs[-1] == {"enable_thinking": None, "max_tokens": None}

    # Comparison/synthesis query -> selective thinking enabled with 4096 token cap!
    r2 = pipe.answer(SearchRequest("So sánh nơi sinh của A và B?"), authorize=lambda: {"c1"})
    assert r2["status"] == "answered"
    assert seen_kwargs[-1] == {"enable_thinking": True, "max_tokens": 4096}
    assert r2["trace"]["answer_strategy_trace"]["selective_thinking"] is True


def test_global_summary_prioritizes_topic_matched_chunks_within_class():
    """When a student asks to summarize a specific topic inside a multi-lesson class,
    build_global_section_context prioritizes chunks matching that topic instead of diluting across all lessons."""
    children = {}
    row_ids = []
    for i in range(1, 11):
        cid = f"lesson_{i}_c1"
        text = (
            "Đô thị hóa ở Việt Nam diễn ra nhanh, tỉ lệ dân thành thị tăng mạnh ở Đông Nam Bộ."
            if i == 7
            else f"Nội dung tổng quát của bài học số {i} về địa hình và sông ngòi."
        )
        children[cid] = {
            "id": cid,
            "source_id": f"dia_bai_{i:02d}",
            "section_id": f"sec_{i}",
            "section_path": [f"Địa lí 12", f"Bài {i}"],
            "text": text,
            "source_spans": [{"start": 0, "end": len(text), "source_start": 0, "source_end": len(text)}],
        }
        row_ids.append(cid)

    ctx = build_global_section_context(
        children,
        row_ids,
        set(row_ids),
        query="Tóm tắt nội dung chính về đô thị hóa ở Việt Nam",
        counter=_CharCounter(),
        max_tokens=200,
    )
    assert ctx["topic_filtered"] is True
    assert ctx["items"][0]["id"] == "lesson_7_c1"

    # Anchor inside leading chunk text / source_id (e.g. "Bài 6" not in section_path) is still matched
    children_anchor = {
        "c_a": {
            "id": "c_a", "source_id": "van_bai_06", "section_id": "s1",
            "section_path": ["Soạn văn"],
            "text": "Bài 6: Nguyễn Trãi - Dành còn để trợ dân này gồm Bình Ngô đại cáo.",
            "source_spans": [{"start": 0, "end": 66, "source_start": 0, "source_end": 66}],
        },
        "c_b": {
            "id": "c_b", "source_id": "van_bai_01", "section_id": "s2",
            "section_path": ["Soạn văn"],
            "text": "Bài 1: Khả năng lớn lao của tiểu thuyết.",
            "source_spans": [{"start": 0, "end": 40, "source_start": 0, "source_end": 40}],
        },
    }
    ctx_anchor = build_global_section_context(
        children_anchor, ["c_b", "c_a"], {"c_a", "c_b"},
        query="Tóm tắt nội dung chính của Bài 6", counter=_CharCounter(), max_tokens=200,
    )
    assert ctx_anchor["chapter_filtered"] is True
    assert [it["id"] for it in ctx_anchor["items"]] == ["c_a"]

    # Vietnamese student shorthand expansion adds an extra retrieval arm without mutating original query
    from services.rag.search.retrieval_plan import expand_vietnamese_shorthand, is_simple_conversation_query, make_plan
    assert "công thức" in expand_vietnamese_shorthand("ct tinh nong do mol ntn")
    assert "như thế nào" in expand_vietnamese_shorthand("ct tinh nong do mol ntn")
    plan = make_plan(SearchRequest("ct tinh nong do mol ntn"))
    assert len(plan["queries"]) == 2
    assert plan["queries"][0] == "ct tinh nong do mol ntn"
    assert "công thức" in plan["queries"][1]
    assert is_simple_conversation_query("Tạm biệt nhé!") is True


def test_mixed_accent_noisy_query_triggers_accent_fallback_and_planner_normalizes() -> None:
    from services.rag.retrieval.multihop import MULTIHOP_SYSTEM
    from services.rag.retrieval.retrieval import RetrievalConfig, TextRetriever
    from services.rag.search.retrieval_lexical import FieldedBM25
    from services.rag.search.retrieval_plan import SearchRequest, make_plan

    assert "misspellings" in MULTIHOP_SYSTEM
    assert "diacritics" in MULTIHOP_SYSTEM

    children = {
        "c1": {
            "id": "c1",
            "source_id": "s1",
            "section_id": "sec1",
            "section_path": ["Định luật bảo toàn động lượng"],
            "text": "Định luật bảo toàn động lượng phát biểu rằng tổng động lượng của hệ kín không đổi.",
            "search_text": "Định luật bảo toàn động lượng phát biểu rằng tổng động lượng của hệ kín không đổi.",
            "retrieval_eligible": True,
        }
    }
    retriever = TextRetriever.__new__(TextRetriever)
    retriever.config = RetrievalConfig(arms=("lexical",), accent_fallback=True, seed_limit=1, rerank_limit=1, fusion_limit=5)
    retriever.children = children
    retriever.row_ids = ["c1"]
    retriever.position = {"c1": 0}
    retriever.dense_backend = None
    retriever.np = None
    retriever._child_anchors = {"c1": frozenset()}
    retriever._child_section_topics = {"c1": frozenset()}
    lexical = FieldedBM25([children["c1"]], fold_accents=False)
    folded = FieldedBM25([children["c1"]], fold_accents=True)

    # Mixed-accent noisy query: "định" has accent, "luat bao toan dong luong" missing accents
    mixed_req = SearchRequest("định luat bao toan dong luong")
    selected, trace = retriever._collect(
        make_plan(mixed_req, decompose_comparisons=False),
        {"c1"},
        lexical,
        mixed_req,
        5,
        {},
        folded=folded,
    )
    assert selected and selected[0]["id"] == "c1"
    assert trace["accent_fallback"] and trace["accent_fallback"][0]["applied"] is True
    assert trace["arms"][0]["arm"] == "lexical_accent_fallback"

    # Clean accented query: should NOT trigger accent_fallback
    clean_req = SearchRequest("Định luật bảo toàn động lượng")
    selected_clean, trace_clean = retriever._collect(
        make_plan(clean_req, decompose_comparisons=False),
        {"c1"},
        lexical,
        clean_req,
        5,
        {},
        folded=folded,
    )
    assert selected_clean and selected_clean[0]["id"] == "c1"
    assert trace_clean["accent_fallback"] == []
    assert trace_clean["arms"][0]["arm"] == "lexical"


def test_verifier_guided_misconception_recovery_and_fail_closed_guard() -> None:
    from services.rag.pipeline import RagPipeline
    from services.rag.search.retrieval_plan import SearchRequest

    class _SeqGen:
        def __init__(self, responses):
            self.responses = list(responses)
            self.calls = 0
            self.counter = _CharCounter()
            self.identity = {"version": "seq-gen-1"}
            self.context_tokens = 8192
            self.max_new_tokens = 256

        def count_messages(self, messages):
            return self.counter.count_messages(messages)

        def generate(self, messages, schema=None):
            idx = min(self.calls, len(self.responses) - 1)
            self.calls += 1
            return {"finish_reason": "stop", "text": json.dumps(self.responses[idx], ensure_ascii=False)}

    class _StubVerifier:
        def __init__(self, evidence_triple: str):
            self.evidence_triple = evidence_triple
            self.identity = {"version": "stub-v3"}

        def verify(self, question, answer, evidence):
            return {
                "state": "completed",
                "decisions": [{
                    "claim_id": "C1",
                    "question_triple": "Hội nghị I-an-ta -> năm -> 1950",
                    "evidence_triple": self.evidence_triple,
                    "rationale": "Tài liệu ghi tháng 2/1945, trái với năm 1950.",
                    "subject_match": True,
                    "relation_direction_match": True,
                    "premise_and_scope_match": False,
                    "answerable": False,
                }],
                "claims": [],
                "answer": "",
                "all_filtered": True,
            }

    ctx = {
        "version": "t-ctx-1", "mode": "direct",
        "context": "[c1]\nHội nghị I-an-ta họp từ ngày 4 đến 12/2/1945.",
        "items": [{
            "id": "c1", "source_id": "s1", "section_id": "sec1", "section_path": ["Lịch sử"],
            "text": "Hội nghị I-an-ta họp từ ngày 4 đến 12/2/1945.", "child_ids": ["c1"],
            "source_spans": [{"source_start": 0, "source_end": 46}],
        }],
        "budget_count": 40, "budget_unit": "tokens", "seed_child_ids": ["c1"],
        "skipped_budget_child_ids": [], "added_context_child_ids": [], "grants_authorization": False,
    }
    ret = _FakeGlobalRetriever(ctx)
    ret.children = {"c1": {"id": "c1", "source_id": "s1", "retrieval_eligible": True}}

    # 1. Non-ABSENT contradiction -> recovers cleanly to grounded misconception_corrected
    gen_ok = _SeqGen([
        {
            "status": "answered", "correction_note": "", "general_knowledge_note": "",
            "clarification_question": "", "media_refs": [],
            "claims": [{"text": "Hội nghị I-an-ta họp năm 1945.", "evidence": [{"id": "S1"}]}],
        },
        {
            "status": "misconception_corrected",
            "correction_note": "Hội nghị I-an-ta không họp năm 1950 mà họp tháng 2/1945.",
            "general_knowledge_note": "", "clarification_question": "", "media_refs": [],
            "claims": [{"text": "Hội nghị I-an-ta họp từ ngày 4 đến 12/2/1945.", "evidence": [{"id": "S1"}]}],
        },
    ])
    pipe_ok = RagPipeline(ret, generator=gen_ok, answer_policy="edu_tutor", verifier=_StubVerifier("Hội nghị I-an-ta -> năm -> 2/1945"))
    res_ok = pipe_ok.answer(SearchRequest("Vì sao Hội nghị I-an-ta họp năm 1950?"), authorize=lambda: {"c1"})
    assert res_ok["status"] == "misconception_corrected"
    assert "1945" in res_ok["correction_note"]
    assert res_ok["trace"]["claim_verification"]["misconception_recovered"] is True

    # 2. ABSENT evidence -> does NOT run recovery, stays insufficient_evidence
    gen_abs = _SeqGen([{
        "status": "answered", "correction_note": "", "general_knowledge_note": "",
        "clarification_question": "", "media_refs": [],
        "claims": [{"text": "Hội nghị I-an-ta họp năm 1945.", "evidence": [{"id": "S1"}]}],
    }])
    pipe_abs = RagPipeline(ret, generator=gen_abs, answer_policy="edu_tutor", verifier=_StubVerifier("ABSENT"))
    res_abs = pipe_abs.answer(SearchRequest("Vì sao Hội nghị I-an-ta họp năm 1950?"), authorize=lambda: {"c1"})
    assert res_abs["status"] == "insufficient_evidence"
    assert gen_abs.calls == 1

    # 3. Fail-closed: if recovery tries to return status='answered', reject and stay insufficient_evidence
    gen_fc = _SeqGen([
        {
            "status": "answered", "correction_note": "", "general_knowledge_note": "",
            "clarification_question": "", "media_refs": [],
            "claims": [{"text": "Hội nghị I-an-ta họp năm 1945.", "evidence": [{"id": "S1"}]}],
        },
        {
            "status": "answered", "correction_note": "", "general_knowledge_note": "",
            "clarification_question": "", "media_refs": [],
            "claims": [{"text": "Hội nghị I-an-ta họp năm 1950.", "evidence": [{"id": "S1"}]}],
        },
    ])
    pipe_fc = RagPipeline(ret, generator=gen_fc, answer_policy="edu_tutor", verifier=_StubVerifier("Hội nghị I-an-ta -> năm -> 2/1945"))
    res_fc = pipe_fc.answer(SearchRequest("Vì sao Hội nghị I-an-ta họp năm 1950?"), authorize=lambda: {"c1"})
    assert res_fc["status"] == "insufficient_evidence"







