import pytest

from services.rag.generation.vi_mrc_reader import (
    ViMrcReader,
    _complete_parenthesized_list,
    _prefer_concise_source_phrase,
    _definition_candidate_is_source_supported,
    _expand_source_candidate,
    _proposition_candidate_is_source_supported,
    _prefer_proposition_span,
    _list_candidate_is_source_supported,
    _lexical_source_candidate,
    _lexical_source_candidate_is_supported,
    _prefer_event_outcome_span,
    _prefer_identifier_source_span,
    _prefer_abbreviation_definition_span,
    _prefer_compact_source_span,
    _prefer_complete_identity_span,
    _prefer_complete_fact_span,
    _prefer_complete_action_span,
    _prefer_complete_definition_span,
    _prefer_complete_multiclause_span,
    _prefer_complete_qualifier_span,
    _prefer_topic_clause_span,
    _prefer_topic_summary_source_span,
    _prefer_language_equivalent_span,
    _prefer_relation_source_span,
    _prefer_temporal_source_span,
    _function_candidate_is_source_supported,
    _require_manifest,
    _topic_candidate_is_source_supported,
    _retry_evidence,
    answer_from_result,
)
from services.rag.pipeline import (
    VI_MRC_RAG_VERSION,
    RagPipeline,
    _authorized_mrc_tail,
    _mrc_tail_answer_is_confident,
    vi_mrc_config,
)
from services.rag.search.retrieval_plan import SearchRequest


def _evidence():
    text = "Lý Định Quốc phát động phản công năm 1648."
    return [{
        "id": "S1",
        "text": text,
        "record": {
            "source_id": "history:v1",
            "text": text,
            "source_spans": [{"start": 0, "end": len(text),
                              "source_start": 200, "source_end": 200 + len(text)}],
        },
    }]


def test_vi_mrc_result_is_source_bound_without_rewriting_span():
    evidence = _evidence()
    answer = "Lý Định Quốc"
    result = answer_from_result({
        "status": "answered",
        "candidate": {"source": "S1", "answer": answer,
                       "start": 0, "end": len(answer), "null_margin": 4.2},
    }, evidence)

    assert result["version"] == "idp-vi-mrc-large-answer-1"
    assert result["answer"] == "Lý Định Quốc [S1]"
    assert result["claims"][0]["evidence"][0]["quote"] == answer
    assert result["claims"][0]["evidence"][0]["source_spans"] == [{
        "source_id": "history:v1", "start": 200, "end": 200 + len(answer)
    }]


def test_vi_mrc_result_maps_reader_whitespace_offset_without_widening_source():
    text = "Một câu trả lời nguồn."
    evidence = [{
        "id": "S1", "text": text,
        "record": {
            "source_id": "history:v1", "text": text,
            "source_spans": [{"start": 0, "end": len(text),
                              "source_start": 200, "source_end": 200 + len(text)}],
        },
    }]
    answer = "câu trả lời nguồn"
    result = answer_from_result({
        "status": "answered",
        "candidate": {"source": "S1", "answer": answer,
                       "start": 3, "end": 21, "null_margin": 4.2},
    }, evidence)

    assert result["answer"] == "câu trả lời nguồn [S1]"
    assert result["claims"][0]["evidence"][0]["source_spans"] == [{
        "source_id": "history:v1", "start": 204, "end": 204 + len(answer)
    }]


def test_vi_mrc_result_canonicalizes_boundary_whitespace_from_list_completion():
    text = "Các món gồm phở chua, cháo nhộng ong ."
    answer = " phở chua, cháo nhộng ong"
    evidence = [{
        "id": "S1", "text": text,
        "record": {
            "source_id": "food:v1", "text": text,
            "source_spans": [{"start": 0, "end": len(text),
                              "source_start": 500, "source_end": 500 + len(text)}],
        },
    }]
    start = text.index("phở chua")
    end = start + len(answer.strip()) + 1
    result = answer_from_result({
        "status": "answered",
        "candidate": {"source": "S1", "answer": answer,
                       "start": start - 1, "end": end, "null_margin": -8.0},
    }, evidence)
    assert result["answer"] == "phở chua, cháo nhộng ong [S1]"
    assert result["claims"][0]["evidence"][0]["quote"] == "phở chua, cháo nhộng ong"


def test_vi_mrc_refusal_has_no_claims():
    result = answer_from_result({"status": "insufficient_evidence"}, _evidence())
    assert result["status"] == "insufficient_evidence"
    assert result["claims"] == []


def test_vi_mrc_production_manifest_fails_closed_without_attestation():
    with pytest.raises(ValueError, match="manifest is required"):
        _require_manifest(None, True)
    _require_manifest("attested", True)


def test_vi_mrc_adaptive_reader_retries_low_margin_with_more_passages():
    reader = object.__new__(ViMrcReader)
    reader.fast_top_passages = 1
    reader.top_passages = 3
    reader.retry_margin_threshold = 5.0
    reader.retry_passages = 3
    calls = []

    def fake_answer(question, evidence, _candidate_cache=None):
        calls.append(len(evidence))
        answer = "one" if len(evidence) == 1 else "two"
        return {
            "status": "answered",
            "answer": answer,
            "candidate": {"answer": answer, "null_margin": 3.0 if len(evidence) == 1 else 9.0},
        }

    reader.answer = fake_answer
    result = reader.answer_adaptive("question", [{"id": "S1"}, {"id": "S2"}])

    assert calls == [1, 2]
    assert result["answer"] == "two"
    assert result["adaptive"] == {
        "passage_limit": 2,
        "passes": 2,
        "retried": True,
        "first_status": "answered",
        "first_margin": 3.0,
        "candidate_pool": 2,
        "selected_passage_ids": ["S1", "S2"],
    }


def test_vi_mrc_adaptive_retry_does_not_erase_an_accepted_answer():
    reader = object.__new__(ViMrcReader)
    reader.fast_top_passages = 1
    reader.top_passages = 3
    reader.retry_margin_threshold = 5.0
    reader.retry_passages = 3
    reader.deep_retry_passages = 0
    calls = []

    def fake_answer(question, evidence, _candidate_cache=None):
        calls.append([item["id"] for item in evidence])
        if len(evidence) == 1:
            return {
                "status": "answered", "answer": "source-backed first answer",
                "acceptance_reason": "topic_overlap",
                "candidate": {"answer": "source-backed first answer", "null_margin": 2.0},
            }
        return {"status": "insufficient_evidence", "answer": "", "candidate": None}

    reader.answer = fake_answer
    result = reader.answer_adaptive("question", [{"id": "S1"}, {"id": "S2"}, {"id": "S3"}])

    assert calls == [["S1"], ["S1", "S2", "S3"]]
    assert result["status"] == "answered"
    assert result["answer"] == "source-backed first answer"
    assert result["adaptive"]["preserved_first_answer"] is True
    assert result["adaptive"]["first_status"] == "answered"
    assert "deep_retried" not in result["adaptive"]


def test_vi_mrc_adaptive_reuses_candidates_only_within_one_request():
    reader = object.__new__(ViMrcReader)
    reader.fast_top_passages = 1
    reader.top_passages = 2
    reader.retry_margin_threshold = 5.0
    reader.retry_passages = 2
    reader.deep_retry_passages = 0
    reader.null_margin_threshold = 5.0
    reader.top_spans_per_window = 8
    reader.identity = {"reader": "test"}
    calls = []

    def fake_candidates(question, evidence):
        calls.append([item["id"] for item in evidence])
        candidates = []
        for item in evidence:
            short = "answer-S1" if item["id"] == "S1" else "answer-S2"
            candidates.extend([
                {
                    "answer": short, "source": item["id"], "start": 0,
                    "end": len(short), "null_margin": 3.0 if item["id"] == "S1" else 9.0,
                    "passage_rank": 1, "window_index": 0,
                },
                {
                    "answer": item["text"], "source": item["id"], "start": 0,
                    "end": len(item["text"]), "null_margin": 4.0 if item["id"] == "S1" else 10.0,
                    "passage_rank": 1, "window_index": 0,
                },
            ])
        return candidates

    reader.candidates = fake_candidates
    evidence = [{"id": "S1", "text": "answer-S1 long"}, {"id": "S2", "text": "answer-S2 long"}]

    first = reader.answer_adaptive("question", evidence)
    second = reader.answer_adaptive("question", evidence)

    assert first["answer"] == "answer-S2 long"
    assert second["answer"] == "answer-S2 long"
    assert len(first["candidates"]) == 4
    assert len(second["candidates"]) == 4
    assert calls == [["S1"], ["S2"], ["S1"], ["S2"]]


def test_vi_mrc_supported_lexical_recovery_does_not_retry_on_synthetic_margin():
    reader = object.__new__(ViMrcReader)
    reader.fast_top_passages = 1
    reader.top_passages = 2
    reader.retry_margin_threshold = 5.0
    reader.retry_passages = 2
    reader.deep_retry_passages = 0
    calls = []

    def fake_answer(question, evidence, _candidate_cache=None):
        calls.append(len(evidence))
        return {
            "status": "answered", "answer": "Xem danh sách đầy đủ tại nguồn.",
            "candidate": {"answer": "Xem danh sách đầy đủ tại nguồn.", "null_margin": 1.5},
            "acceptance_reason": "lexical_source",
        }

    reader.answer = fake_answer
    result = reader.answer_adaptive("Danh sach o dau?", [{"id": "S1"}, {"id": "S2"}])

    assert result["status"] == "answered"
    assert result["answer"] == "Xem danh sách đầy đủ tại nguồn."
    assert result["adaptive"]["retried"] is False
    assert calls == [1]


def test_vi_mrc_event_outcome_links_setup_and_result_in_same_article():
    evidence = [
        {
            "id": "S1",
            "text": (
                "Một tập đoàn trong thị trường tự do có thể được thành lập và bán "
                "cho các nhà đầu tư tư nhân. // Tư nhân hóa // Dịch vụ công // vi-PublicServices"
            ),
        },
        {
            "id": "S2",
            "text": (
                "Do đó, nó trở thành một dịch vụ tư nhân (không công khai). "
                "// Tư nhân hóa // Quốc hữu hóa và tư nhân hóa // Dịch vụ công // vi-PublicServices"
            ),
        },
        {
            "id": "S3",
            "text": "Do đó, một kết luận khác được nêu ra. // Dịch vụ khác // vi-Other",
        },
    ]
    candidate = _prefer_event_outcome_span(
        "Điều gì đã xảy ra khi một công ty trên thị trường tự do được bán cho các nhà đầu tư tư nhân?",
        evidence,
    )
    assert candidate is not None
    assert candidate["source"] == "S2"
    assert candidate["answer"] == "Do đó, nó trở thành một dịch vụ tư nhân (không công khai)."
    assert candidate["event_outcome_source"] is True


def test_vi_mrc_event_outcome_rejects_unrelated_transition_in_same_article():
    evidence = [
        {
            "id": "S1",
            "text": (
                "Một tập đoàn trong thị trường tự do có thể được thành lập và bán "
                "cho các nhà đầu tư tư nhân. // Tư nhân hóa // Dịch vụ công // vi-PublicServices"
            ),
        },
        {
            "id": "S2",
            "text": (
                "Cuối cùng, chính phủ có thể mua dịch vụ trên thị trường tự do. "
                "// Tư nhân hóa // Dịch vụ công // vi-PublicServices"
            ),
        },
    ]
    assert _prefer_event_outcome_span(
        "Điều gì đã xảy ra khi một công ty trên thị trường tự do được bán cho các nhà đầu tư tư nhân?",
        evidence,
    ) is None


def test_vi_mrc_event_outcome_does_not_route_generic_after_questions():
    evidence = [{
        "id": "S1",
        "text": (
            "Sau khi lên ngôi, nhà vua phát động chiến dịch. "
            "// Lịch sử // Vương quốc // vi-History"
        ),
    }]
    assert _prefer_event_outcome_span(
        "Sau khi lên ngôi vua, Bruce đã có những động thái gì?", evidence,
    ) is None


def test_vi_mrc_adaptive_reader_full_retries_event_outcome_queries():
    reader = object.__new__(ViMrcReader)
    reader.fast_top_passages = 1
    reader.top_passages = 4
    reader.retry_margin_threshold = 5.0
    reader.retry_passages = 2
    reader.deep_retry_passages = 0
    calls = []

    def fake_answer(question, evidence, _candidate_cache=None):
        calls.append(len(evidence))
        answer = "wide" if len(evidence) == 4 else "setup"
        return {
            "status": "answered",
            "answer": answer,
            "candidate": {"answer": answer, "null_margin": 12.0},
        }

    reader.answer = fake_answer
    result = reader.answer_adaptive(
        "Điều gì đã xảy ra khi một công ty được bán cho nhà đầu tư?",
        [{"id": f"S{i}"} for i in range(1, 5)],
    )

    assert calls == [1, 4]
    assert result["answer"] == "wide"
    assert result["adaptive"]["retry_reason"] == "outcome_query"


def test_vi_mrc_adaptive_reader_deep_retries_only_after_retry_abstains():
    reader = object.__new__(ViMrcReader)
    reader.fast_top_passages = 1
    reader.top_passages = 4
    reader.retry_margin_threshold = 5.0
    reader.retry_passages = 2
    reader.deep_retry_passages = 4
    calls = []

    def fake_answer(question, evidence, _candidate_cache=None):
        calls.append(len(evidence))
        if len(evidence) < 4:
            return {"status": "insufficient_evidence", "candidate": None}
        return {"status": "answered", "answer": "four",
                "candidate": {"answer": "four", "null_margin": 9.0}}

    reader.answer = fake_answer
    result = reader.answer_adaptive("question", [
        {"id": "S1"}, {"id": "S2"}, {"id": "S3"}, {"id": "S4"},
    ])

    assert calls == [1, 2, 4]
    assert result["answer"] == "four"
    assert result["adaptive"]["passes"] == 3
    assert result["adaptive"]["deep_retried"] is True


def test_vi_mrc_span_completion_stays_inside_source_text():
    evidence = [{"id": "S1", "text": "năm 1292"}]
    result = _expand_source_candidate(
        "Quyết định vào năm nào?",
        {"source": "S1", "answer": "129", "start": 4, "end": 7},
        evidence,
    )

    assert result["answer"] == "1292"
    assert result["start"] == 4
    assert result["end"] == 8
    assert result["expanded"] is True


def test_vi_mrc_span_completion_keeps_trimmed_offsets_source_exact():
    text = "Một câu trả lời nguồn."
    result = _expand_source_candidate(
        "Câu trả lời?",
        {"source": "S1", "answer": "câu trả lời nguồn", "start": 3, "end": 21},
        [{"id": "S1", "text": text}],
    )

    assert result["answer"] == "câu trả lời nguồn"
    assert text[result["start"]:result["end"]] == result["answer"]


def test_vi_mrc_contextual_span_keeps_contiguous_multiline_source_facts():
    text = (
        "Giáo dục cho học sinh để tăng cường sức khỏe của nó\n"
        "giúp các bậc cha mẹ sử dụng các nguồn lực y tế, thông tin\n"
        "Dạy học sinh hiểu được các bệnh cụ thể và kiến thức y tế cơ bản\n"
        "giúp thanh thiếu niên xử lý các vấn đề như kinh nguyệt."
        " // Giáo dục sức khỏe – Wikipedia tiếng Việt"
    )
    start = text.index("giúp các bậc cha mẹ")
    answer = "giúp các bậc cha mẹ sử dụng các nguồn lực y tế, thông tin"
    result = _expand_source_candidate(
        "Giáo dục cho học sinh để tăng cường sức khỏe có tác dụng gì?",
        {"source": "S1", "answer": answer, "start": start,
         "end": start + len(answer)},
        [{"id": "S1", "text": text}],
    )

    assert result["answer"] == text.split(" //", 1)[0].strip()
    assert text[result["start"]:result["end"]] == result["answer"]
    assert result["expanded"] is True


def test_vi_mrc_complete_action_prefers_longer_overlapping_source_span():
    text = (
        "Các đồ điện gia dụng có thể tự chúng tương tác với nhau và hoạt động "
        "mà không cần phải vào Internet, trừ khi chúng ta cần điều khiển nó từ xa."
    )
    selected = {
        "source": "S1", "start": 40, "end": 58,
        "answer": "tương tác với nhau", "null_margin": 14.0,
    }
    candidates = [
        selected,
        {"source": "S1", "start": 24, "end": 102,
         "answer": text[24:102], "null_margin": 13.2},
    ]
    result = _prefer_complete_action_span(
        "các đồ điện gia dụng có thể tự làm gì?", candidates, selected,
        [{"id": "S1", "text": text}],
    )
    assert result["answer"] == text[24:102]
    assert result["complete_action"] is True


def test_vi_mrc_topic_summary_trims_existing_source_edit_marker():
    text = "Triết lý Trí tuệ nhân tạo[sửa | sửa mã nguồn] // Trí tuệ nhân tạo"
    candidate = {
        "source": "S1", "start": 0, "end": 38, "answer": text[:38],
        "null_margin": -15.7,
    }
    result = _prefer_topic_summary_source_span(
        "Bài viết chính về cái gì?", [candidate], [{"id": "S1", "text": text}],
    )
    assert result["answer"] == "Triết lý Trí tuệ nhân tạo"
    assert result["topic_summary"] is True


def test_vi_mrc_complete_definition_keeps_source_sentence_without_metadata():
    text = (
        'Pháp luật định nghĩa nó là "thu nhận kiến thức về thực phẩm và dinh dưỡng, '
        'cũng như khả năng thực hiện các quyết định thích hợp". // Nhật Bản'
    )
    selected = {
        "source": "S1", "start": 28, "end": 73,
        "answer": "thu nhận kiến thức về thực phẩm và dinh dưỡng", "null_margin": 8.2,
    }
    candidates = [
        selected,
        {"source": "S1", "start": 28, "end": 116,
         "answer": text[28:116], "null_margin": 4.1},
    ]
    result = _prefer_complete_definition_span(
        "Pháp luật định nghĩa Shokuiku là gì?", candidates, selected,
        [{"id": "S1", "text": text}],
    )
    assert result["answer"] == text[28:116]
    assert result["complete_definition"] is True


def test_vi_mrc_complete_definition_does_not_relax_generic_negative_question():
    text = "Sự lệch lạc có tác dụng tiêu cực đối với xã hội."
    selected = {
        "source": "S1", "start": 14, "end": 31,
        "answer": "có tác dụng tiêu cực", "null_margin": -13.0,
    }
    assert _prefer_complete_definition_span(
        "Đa số chúng ta có cảm giác chung về người khác là gì?", [selected],
        selected, [{"id": "S1", "text": text}],
    ) is None


def test_vi_mrc_identity_completion_requires_near_equal_margin_and_bounded_role():
    selected = {"source": "S1", "answer": "Nhà sử học", "null_margin": 24.82}
    complete = {
        "source": "S3", "answer": "một nhà sử học chuyên về lịch sử Trung Cổ",
        "null_margin": 24.79,
    }
    result = _prefer_complete_identity_span(
        "Jean Flori là ai?", [selected, complete], selected, 5.0,
    )

    assert result is not None
    assert result["answer"] == complete["answer"]
    assert result["complete_identity"] is True
    assert _prefer_complete_identity_span(
        "Jean Flori là ai?",
        [selected, {**complete, "null_margin": 22.0}], selected, 5.0,
    ) is None
    assert _prefer_complete_identity_span(
        "Jean Flori là ai?",
        [selected, {**complete, "answer": "một nhà sử học. Ông đã viết nhiều sách."}],
        selected, 5.0,
    ) is None


def test_vi_mrc_abbreviation_definition_uses_explicit_source_alias():
    text = (
        'HIV có khả năng gây "hội chứng suy giảm miễn dịch mắc phải" (AIDS), '
        "một tình trạng làm hệ miễn dịch bị suy giảm."
    )
    evidence = [{"id": "S1", "text": text}]
    description = "một tình trạng làm hệ miễn dịch bị suy giảm"
    start = text.index(description)
    reader = object.__new__(ViMrcReader)
    reader.null_margin_threshold = 5.0
    reader.top_spans_per_window = 8
    reader.identity = {"reader": "test"}
    reader.candidates = lambda question, items: [{
        "answer": description, "source": "S1", "start": start,
        "end": start + len(description), "null_margin": 11.6,
        "passage_rank": 1, "window_index": 0,
    }]

    result = reader.answer("AIDS là gì", evidence)

    assert result["status"] == "answered"
    assert result["answer"] == "hội chứng suy giảm miễn dịch mắc phải"
    assert result["acceptance_reason"] == "abbreviation_definition_source"
    assert text[result["candidate"]["start"]:result["candidate"]["end"]] == result["answer"]
    accentless = reader.answer("AIDS la gi", evidence)
    assert accentless["answer"] == result["answer"]
    assert accentless["acceptance_reason"] == "abbreviation_definition_source"
    english = reader.answer("What is AIDS?", evidence)
    assert english["answer"] == result["answer"]
    assert english["acceptance_reason"] == "abbreviation_definition_source"
    lowercase = reader.answer("aids la gi", evidence)
    assert lowercase["answer"] == result["answer"]
    assert lowercase["acceptance_reason"] == "abbreviation_definition_source"
    assert _prefer_abbreviation_definition_span("What is unknown?", evidence) is None
    assert _prefer_abbreviation_definition_span(
        "AIDS được mô tả như thế nào?", evidence,
    ) is None


def test_vi_mrc_identifier_selection_preserves_query_suffix_without_lowering_margin():
    evidence = [
        {"id": "S1", "text": "Edward I ra lệnh đánh thuế các khu rừng."},
        {"id": "S2", "text": "Edward con được phong Hoàng tử xứ Wales, về sau là Edward II."},
    ]
    wrong = {"source": "S1", "answer": "đánh thuế các khu rừng", "start": 18,
             "end": 39, "null_margin": 18.0}
    correct = {"source": "S2", "answer": "Edward con được phong Hoàng tử xứ Wales", "start": 0,
               "end": 42, "null_margin": 16.0}

    selected = _prefer_identifier_source_span(
        "Năm 1301, sự kiện gì xảy ra với Edward ii?", [wrong, correct], evidence, 5.0,
    )

    assert selected["source"] == "S2"
    assert selected["identifier_source"] is True
    assert _prefer_identifier_source_span(
        "Năm 1301, sự kiện gì xảy ra với Edward ii?", [wrong, {**correct, "null_margin": 4.9}],
        evidence, 5.0,
    ) is None
    assert _prefer_identifier_source_span(
        "Sự kiện nào đã xảy ra?", [wrong, correct], evidence, 5.0,
    ) is None

    digital_evidence = [
        {"id": "S1", "text": "Apple A7 được sản xuất bởi một công ty khác."},
        {"id": "S2", "text": "Apple A8 do Apple thiết kế."},
    ]
    assert _prefer_identifier_source_span(
        "Vi xử lý a8 được thiết kế bởi ai?", [wrong, correct], digital_evidence, 5.0,
    )["source"] == "S2"


def test_vi_mrc_characteristic_answer_keeps_adjacent_restrictive_qualifier():
    answer = "có tơ khép kín"
    text = (
        f"Quá trình phân bào {answer} mà không có các trung thể, "
        "và thông thường có các ti thể."
    )
    selected = {
        "source": "S1", "answer": answer, "start": text.index(answer),
        "end": text.index(answer) + len(answer), "null_margin": 11.08,
    }
    result = _prefer_complete_qualifier_span(
        "Đặc điểm của quá trình phân bào ở nhóm tảo lục là gì?",
        selected, [{"id": "S1", "text": text}], 5.0,
    )

    assert result is not None
    assert result["answer"] == "có tơ khép kín mà không có các trung thể"
    assert result["complete_qualifier"] is True
    assert text[result["start"]:result["end"]] == result["answer"]
    assert _prefer_complete_qualifier_span(
        "Đặc điểm của quá trình phân bào là gì?",
        {**selected, "null_margin": 3.0}, [{"id": "S1", "text": text}], 5.0,
    ) is None


def test_vi_mrc_multiclause_span_keeps_same_sentence_for_two_questions():
    text = "Đại hội đồng đề cử Tổng Giám đốc, thông qua chính sách tài chính và ngân sách chương trình của WHO."
    selected = {
        "source": "S1", "start": 19, "end": 32,
        "answer": "Tổng Giám đốc", "null_margin": 18.3,
    }
    candidate = {
        "source": "S1", "start": 19, "end": len(text),
        "answer": text[19:], "null_margin": 13.2,
    }
    result = _prefer_complete_multiclause_span(
        "Đại hội đồng đề cử ai? Nó đang áp dụng cái gì?",
        [selected, candidate], selected, [{"id": "S1", "text": text}],
    )
    assert result["answer"] == text[19:]
    assert result["complete_multiclause"] is True


def test_vi_mrc_topic_clause_uses_enumerated_source_clause():
    text = (
        "Nội dung giáo dục sức khỏe rất rộng, nó bao gồm các vấn đề liên quan "
        "đến sức khỏe thể chất, sức khỏe tinh thần và sức khỏe xã hội. // Nội dung"
    )
    selected = {
        "source": "S1", "start": 0, "end": len(text.split(" //", 1)[0]),
        "answer": text.split(" //", 1)[0], "null_margin": 1.5,
    }
    clause = text.index("các vấn đề")
    candidates = [
        selected,
        {"source": "S1", "start": clause,
         "end": text.index(".", clause), "answer": text[clause:text.index(".", clause)],
         "null_margin": -8.1},
    ]
    result = _prefer_topic_clause_span(
        "Nội dung giáo dục sức khỏe là gì?", candidates, selected,
        [{"id": "S1", "text": text}],
    )
    assert result["answer"].startswith("các vấn đề liên quan")
    assert result["topic_clause"] is True


def test_vi_mrc_contextual_span_can_include_a_source_clause_for_lam_gi():
    text = (
        "Trong nhà thông minh, các đồ điện gia dụng có thể tự chúng tương tác "
        "với nhau và hoạt động mà không cần Internet. // Nội dung"
    )
    answer = "tương tác với nhau và hoạt động mà không cần Internet"
    start = text.index(answer)
    result = _expand_source_candidate(
        "Các đồ điện gia dụng có thể tự làm gì?",
        {"source": "S1", "answer": answer, "start": start,
         "end": start + len(answer)},
        [{"id": "S1", "text": text}],
    )

    assert answer in result["answer"]
    assert text[result["start"]:result["end"]] == result["answer"]


def test_vi_mrc_prefers_compact_exact_span_over_sentence_context():
    text = (
        "Lập pháp công dân trong kỷ nguyên hiện đại bắt đầu ở các thành thị "
        "của Thụy Sĩ vào thế kỷ thứ 13. Năm 1847, người Thụy Sĩ thêm đạo luật."
    )
    selected = {
        "source": "S1", "answer": text[:text.index(".")],
        "start": 0, "end": text.index("."), "null_margin": 18.4,
    }
    compact = "thế kỷ thứ 13"
    compact_start = text.index(compact)
    candidates = [
        selected,
        {"source": "S1", "answer": compact, "start": compact_start,
         "end": compact_start + len(compact), "null_margin": 10.7},
    ]
    result = _prefer_compact_source_span(
        "Các thành thị của Thụy Sĩ thiết lập lập pháp công dân khi nào?",
        candidates, selected, [{"id": "S1", "text": text}],
    )
    assert result is not None
    assert result["answer"] == compact


def test_vi_mrc_compact_route_handles_category_and_marking_questions():
    category_text = (
        "Một món chè có nguồn gốc từ Trung Hoa là chè mè đen hay xí mè phủ "
        "làm từ hạt mè đen."
    )
    category_selected = {
        "source": "S1", "answer": category_text, "start": 0,
        "end": len(category_text), "null_margin": 12.0,
    }
    category_short = {
        "source": "S1", "answer": "chè mè đen hay xí mè phủ", "start": 44,
        "end": 68, "null_margin": 10.0,
    }
    result = _prefer_compact_source_span(
        "Loại chè có nguồn gốc từ Trung Quốc là?",
        [category_selected, category_short], category_selected,
        [{"id": "S1", "text": category_text}],
    )
    assert result is not None
    assert result["answer"] == category_short["answer"]

    marking_text = "Trong tiếng Tây Ban Nha, sự hạn định được đánh dấu thống nhất."
    marking_selected = {
        "source": "S1", "answer": marking_text, "start": 0,
        "end": len(marking_text), "null_margin": 12.0,
    }
    marking_start = marking_text.index("được đánh dấu thống nhất")
    marking_short = {
        "source": "S1", "answer": "được đánh dấu thống nhất", "start": marking_start,
        "end": marking_start + len("được đánh dấu thống nhất"), "null_margin": 8.0,
    }
    result = _prefer_compact_source_span(
        "Trong tiếng Tây Ban Nha, sự hạn định được đánh dấu như thế nào?",
        [marking_selected, marking_short], marking_selected,
        [{"id": "S1", "text": marking_text}],
    )
    assert result is not None
    assert result["answer"] == marking_short["answer"]


def test_vi_mrc_compact_span_does_not_override_explicit_topic_query():
    text = "Nội dung giáo dục gồm sức khỏe thể chất, tinh thần và xã hội."
    selected = {"source": "S1", "answer": text, "start": 0,
                "end": len(text), "null_margin": 12.0}
    assert _prefer_compact_source_span(
        "Nội dung giáo dục là gì?",
        [selected], selected, [{"id": "S1", "text": text}],
    ) is None


def test_vi_mrc_relation_reranker_can_choose_answering_passage():
    selected = {
        "source": "S3", "answer": "Một câu rất dài cùng chủ đề nhưng không trả lời trực tiếp cho câu hỏi này.",
        "start": 0, "end": 72, "null_margin": 20.0,
    }
    exact = {
        "source": "S1", "answer": "cho cái mà sau này gọi là vụ kiện Quo warranto",
        "start": 10, "end": 56, "null_margin": 18.5,
    }
    result = _prefer_relation_source_span(
        "Cơ sở pháp lý được áp dụng cho cái gì?", [selected, exact], selected,
    )
    assert result is not None
    assert result["answer"] == exact["answer"]


def test_vi_mrc_relation_reranker_accepts_causal_result_phrase_from_source():
    text = "Nhiều thửa đất được sát nhập để xây dựng các cao ốc khiến cảnh quan bị phá vỡ."
    answer = "cảnh quan bị phá vỡ"
    candidate = {
        "source": "S1", "answer": answer, "start": text.index(answer),
        "end": text.index(answer) + len(answer), "null_margin": 1.2,
    }
    selected = {**candidate, "answer": "Một câu mô tả dài hơn nhưng không phải hậu quả trực tiếp."}
    result = _prefer_relation_source_span(
        "Hậu quả khi các khu đất được gộp lại là gì?", [selected, candidate], selected,
        [{"id": "S1", "text": text}],
    )
    assert result is not None
    assert result["answer"] == answer


def test_vi_mrc_relation_reranker_trims_followup_sentence():
    text = (
        "Nhiều thửa đất được sát nhập để xây dựng các cao ốc khiến cảnh quan bị phá vỡ. "
        "Những hàng rào thấp cũng bị thay đổi."
    )
    answer = "cảnh quan bị phá vỡ. Những hàng rào thấp cũng bị thay đổi."
    candidate = {
        "source": "S1", "answer": answer, "start": text.index("cảnh quan"),
        "end": text.index(answer) + len(answer), "null_margin": 2.0,
    }
    selected = {
        "source": "S2", "answer": "Một mô tả rất dài hơn nhiều nhưng không phải hậu quả trực tiếp "
        "và còn chứa các chi tiết tiếp theo không liên quan.",
        "start": 0, "end": 100, "null_margin": 3.0,
    }
    result = _prefer_relation_source_span(
        "Hậu quả khi các khu đất được gộp lại là gì?", [selected, candidate], selected,
        [{"id": "S1", "text": text}],
    )
    assert result is not None
    assert result["answer"] == "cảnh quan bị phá vỡ."
    assert text[result["start"]:result["end"]] == result["answer"]


def test_vi_mrc_temporal_recovery_is_exact_and_source_bound():
    text = "Putin nổi tiếng với thân hình của mình vào đầu tháng 8 năm 2009."
    result = _prefer_temporal_source_span(
        "Khi nào thì Putin nổi tiếng với thân hình của mình?", [],
        [{"id": "S1", "text": text}],
    )
    assert result is not None
    assert result["answer"] == "đầu tháng 8 năm 2009"
    assert text[result["start"]:result["end"]] == result["answer"]


def test_vi_mrc_temporal_recovery_prefers_event_cue_over_unrelated_date():
    evidence = [
        {"id": "S1", "text": "Putin được bổ nhiệm vào tháng 8 năm 1999."},
        {"id": "S2", "text": (
            "Putin có sở thích cởi trần. Vào đầu tháng 8 năm 2009, ông gây chú ý "
            "khi cởi trần khoe ngực."
        )},
    ]
    result = _prefer_temporal_source_span(
        "Khi nào thì Putin nổi tiếng với thân hình của mình?", [], evidence,
    )
    assert result is not None
    assert result["answer"] == "đầu tháng 8 năm 2009"
    assert result["source"] == "S2"


def test_vi_mrc_retry_routes_temporal_query_to_event_date_passage():
    evidence = [
        {"id": "S1", "text": "Putin được bổ nhiệm vào tháng 8 năm 1999."},
        {"id": "S2", "text": "Putin có sở thích cởi trần khi đi dã ngoại."},
        {"id": "S3", "text": "Một tiểu sử khác về Putin."},
        {"id": "S4", "text": "Putin có sở thích cởi trần. Đầu tháng 8 năm 2009 ông gây chú ý."},
    ]
    selected = _retry_evidence(
        "Khi nào thì Putin nổi tiếng với thân hình của mình?", evidence, 2,
    )
    assert [item["id"] for item in selected] == ["S1", "S4"]


def test_vi_mrc_retry_routes_where_query_to_explicit_location_clause():
    evidence = [
        {"id": "S1", "text": "Một đoạn lịch sử liên quan đến nhân vật."},
        {"id": "S2", "text": "Họ đã tái lập các phái bộ ở Bắc Mỹ hoặc ở Madagascar."},
        {"id": "S3", "text": "Họ đã tổ chức các cuộc đột kích ở biên giới nước Anh."},
    ]
    selected = _retry_evidence(
        "S.J. đã bắt đầu tái khởi ở nơi nào?", evidence, 2,
    )
    assert [item["id"] for item in selected] == ["S1", "S2"]


def test_vi_mrc_language_recovery_selects_target_expression():
    text = ('Trong tiếng Anh sử dụng "to be hungry" nhưng tiếng Pháp sử dụng '
            '"avoir faim".')
    result = _prefer_language_equivalent_span(
        "Danh từ hunger của tiếng Pháp là tính từ gì của tiếng Anh?",
        [{"id": "S1", "text": text}],
    )
    assert result is not None
    assert result["answer"] == "to be hungry"
    assert text[result["start"]:result["end"]] == result["answer"]


def test_vi_mrc_definition_escape_hatch_requires_topic_at_span_start():
    assert _definition_candidate_is_source_supported(
        "Bảo hiểm cá cược là gì?",
        {"answer": "Bảo hiểm Cá cược: đây là các chiến lược bảo hiểm trên thị trường cá cược.",
         "null_margin": -5.8},
    )
    assert not _definition_candidate_is_source_supported(
        "Bảo hiểm cá cược là gì?",
        {"answer": "Một đoạn dài nói về bảo hiểm rồi nhắc tới cá cược ở cuối.",
         "null_margin": -5.8},
    )
    assert not _definition_candidate_is_source_supported(
        "Bảo hiểm cá cược là gì?",
        {"answer": "Bảo hiểm Cá cược: đây là một định nghĩa.", "null_margin": -9.0},
    )


def test_vi_mrc_proposition_escape_hatch_prefers_relation_sentence_in_source():
    text = "Đó chính là tiền đề khách quan cho sự ra đời của các loại quỹ dự trữ bảo hiểm."
    evidence = [{"id": "S1", "text": text}]
    candidate = {
        "source": "S1", "answer": "ra đời của các loại quỹ dự trữ bảo hiểm",
        "start": text.index("ra đời"),
        "end": text.index("ra đời") + len("ra đời của các loại quỹ dự trữ bảo hiểm"),
        "null_margin": 1.3,
    }
    assert _proposition_candidate_is_source_supported(
        "Đây là tiền đề khách quan nào?", candidate, evidence,
    )
    assert _prefer_proposition_span(
        "Đây là tiền đề khách quan nào?", [candidate], evidence,
    ) == candidate


def test_vi_mrc_proposition_gate_tolerates_accent_variants_without_rewriting_source():
    text = "Đó chính là tiền đề khách quan cho sự ra đời của các loại quỹ dự trữ bảo hiểm."
    evidence = [{"id": "S1", "text": text}]
    candidate = {
        "source": "S1", "answer": "ra đời của các loại quỹ dự trữ bảo hiểm",
        "start": text.index("ra đời"),
        "end": text.index("ra đời") + len("ra đời của các loại quỹ dự trữ bảo hiểm"),
        "null_margin": 2.5,
    }

    for question in ("Tiền để khách quan để làm gì?", "Tien de khach quan de lam gi?"):
        assert _proposition_candidate_is_source_supported(question, candidate, evidence)
        assert _prefer_proposition_span(question, [candidate], evidence) == candidate
    assert not _proposition_candidate_is_source_supported(
        "Cần bao nhiêu tiền để mua sách?", candidate, evidence,
    )


def test_vi_mrc_clips_metadata_and_accepts_source_bound_benefit_list():
    text = (
        "Bảo hiểm xã hội bắt buộc bao gồm các chế độ: ốm đau; thai sản; "
        "tai nạn lao động, bệnh nghề nghiệp; hưu trí; tử tuất. // Các chế độ"
    )
    evidence = [{"id": "S1", "text": text}]
    start = text.index("ốm đau")
    end = text.index(" //") + len(" // Các chế độ")
    candidate = {
        "source": "S1", "answer": text[start:end], "start": start, "end": end,
        "null_margin": -13.9,
    }
    assert _list_candidate_is_source_supported(
        "Quyền lợi khi tham gia bảo hiểm xã hội bắt buộc là gì?",
        {**candidate, "answer": text[start:text.index(" //")],
         "end": text.index(" //")},
        evidence,
    )


def test_vi_mrc_low_margin_list_requires_explicit_cue_and_topic_overlap():
    text = (
        "Bảo hiểm xã hội bắt buộc bao gồm các chế độ: ốm đau; thai sản ; "
        "tai nạn lao động, bệnh nghề nghiệp; hưu trí; tử tuất."
    )
    evidence = [{"id": "S1", "text": text}]
    candidate = {
        "source": "S1", "answer": text, "start": 0, "end": len(text),
        "null_margin": -25.8,
    }
    question = "Quyền lợi khi tham gia bảo hiểm xã hội bắt buộc là gì?"
    assert _list_candidate_is_source_supported(question, candidate, evidence)
    unrelated_text = "Bảo hiểm du lịch bao gồm: trợ cứu; hành lý; tử vong; thương tật."
    evidence.append({"id": "S2", "text": unrelated_text})
    unrelated = {
        **candidate, "source": "S2", "answer": unrelated_text,
        "end": len(unrelated_text),
    }
    assert not _list_candidate_is_source_supported(question, unrelated, evidence)


def test_vi_mrc_topic_fallback_requires_source_overlap_and_margin():
    text = "Ngoài ra, bảo hiểm xe còn cung cấp khả năng bảo vệ tài chính."
    evidence = [{"id": "S1", "text": text}]
    candidate = {
        "source": "S1", "answer": text, "start": 0, "end": len(text),
        "null_margin": 2.4,
    }
    assert _topic_candidate_is_source_supported(
        "Chức năng của bảo hiểm xe là gì?", candidate, evidence,
    )
    assert not _topic_candidate_is_source_supported(
        "Chức năng của bảo hiểm xe là gì?",
        {**candidate, "null_margin": 0.4}, evidence,
    )


def test_vi_mrc_essence_question_uses_exact_noun_phrase_not_whole_sentence():
    text = (
        "Nếu quy hoạch giao thông công cộng là cốt lõi của quy hoạch đô thị, "
        "các thành phố phải được xây dựng nhỏ gọn. // Sử dụng đất"
    )
    candidates = [{
        "source": "S1", "answer": text.split(" //", 1)[0],
        "start": 0, "end": len(text.split(" //", 1)[0]), "null_margin": 11.0,
    }]
    result = _prefer_concise_source_phrase(
        "Bản chất của quy hoạch đô thị là gì?", candidates, [{"id": "S1", "text": text}],
    )
    assert result is not None
    assert result["answer"] == "quy hoạch giao thông công cộng"
    assert text[result["start"]:result["end"]] == result["answer"]


def test_vi_mrc_lexical_source_recovery_prefers_answer_cue_sentence():
    evidence = [
        {"id": "S1", "text": "Dưới đây là danh sách các cuốn sách quan trọng trong ngành."},
        {"id": "S2", "text": "Xem danh sách đầy đủ hơn tại Các ấn phẩm Trí tuệ nhân tạo quan trọng."},
        {"id": "S3", "text": "Các phần lớn nhất của thư viện là Lịch sử, Cổ vật và Địa lý."},
    ]
    question = "Danh sách đầy đủ các cuốn sách quan trọng trong ngành ở đâu?"
    candidate = _lexical_source_candidate(question, evidence)

    assert candidate is not None
    assert candidate["source"] == "S2"
    assert candidate["answer"] == evidence[1]["text"]
    assert _lexical_source_candidate_is_supported(question, candidate, evidence)


def test_vi_mrc_list_location_recovery_replaces_confident_wrong_answer_type():
    evidence = [
        {"id": "S1", "text": "Dưới đây là danh sách các cuốn sách quan trọng trong ngành."},
        {"id": "S2", "text": "Xem danh sách đầy đủ hơn tại Các ấn phẩm Trí tuệ nhân tạo quan trọng."},
    ]
    answer = "Trí tuệ nhân tạo"
    start = evidence[1]["text"].index(answer)
    reader = object.__new__(ViMrcReader)
    reader.null_margin_threshold = 5.0
    reader.top_spans_per_window = 8
    reader.identity = {"reader": "test"}
    reader.candidates = lambda question, items: [{
        "answer": answer, "source": "S2", "start": start,
        "end": start + len(answer), "null_margin": 12.5,
        "passage_rank": 2, "window_index": 1,
    }]

    result = reader.answer(
        "Danh sách đầy đủ các cuốn sách quan trọng trong ngành ở đâu?", evidence,
    )

    assert result["status"] == "answered"
    assert result["answer"] == evidence[1]["text"]
    assert result["acceptance_reason"] == "lexical_source"


def test_vi_mrc_list_location_recovery_handles_unaccented_query():
    evidence = [
        {"id": "S1", "text": "Dưới đây là danh sách các cuốn sách quan trọng trong ngành."},
        {"id": "S2", "text": "Xem danh sách đầy đủ hơn tại Các ấn phẩm Trí tuệ nhân tạo quan trọng."},
    ]
    answer = "Các ấn phẩm Trí tuệ nhân tạo"
    start = evidence[1]["text"].index(answer)
    reader = object.__new__(ViMrcReader)
    reader.null_margin_threshold = 5.0
    reader.top_spans_per_window = 8
    reader.identity = {"reader": "test"}
    reader.candidates = lambda question, items: [{
        "answer": answer, "source": "S2", "start": start,
        "end": start + len(answer), "null_margin": 12.5,
        "passage_rank": 2, "window_index": 1,
    }]

    result = reader.answer(
        "Danh sach day du cac cuon sach quan trong trong nganh o dau?", evidence,
    )

    assert result["status"] == "answered"
    assert result["answer"] == evidence[1]["text"]
    assert result["acceptance_reason"] == "lexical_source"


def test_vi_mrc_lexical_source_recovery_prefers_topic_sentence():
    evidence = [
        {"id": "S1", "text": "Giáo dục sức khỏe có nhiều hình thức khác nhau."},
        {"id": "S2", "text": (
            "Như vậy nội dung của giáo dục sức khỏe rất rộng, nó bao gồm các vấn đề "
            "liên quan đến sức khỏe thể chất, sức khỏe tinh thần và sức khỏe xã hội."
        )},
        {"id": "S3", "text": "Giáo dục sức khỏe nhằm nâng cao sức khỏe."},
    ]
    question = "Nội dung giáo dục sức khỏe là gì?"
    candidate = _lexical_source_candidate(question, evidence)

    assert candidate is not None
    assert candidate["source"] == "S2"
    assert _lexical_source_candidate_is_supported(question, candidate, evidence)


def test_vi_mrc_lexical_source_recovery_handles_causal_question():
    evidence = [
        {"id": "S1", "text": (
            "Ở các vùng của châu Âu, quy hoạch trung tâm đã được thực hiện "
            "với niềm tin rằng nó sẽ giúp sản xuất hiệu quả hơn."
        )},
        {"id": "S2", "text": (
            "Ở những nước khác, có một nỗ lực phối hợp giữa các chính phủ để "
            "cung cấp dịch vụ theo kế hoạch."
        )},
    ]
    question = "Tại sao kế hoạch tập trung được thực hiện ở một số vùng của châu Âu?"
    candidate = _lexical_source_candidate(question, evidence)

    assert candidate is not None
    assert candidate["source"] == "S1"
    assert candidate["answer"] == evidence[0]["text"]
    assert candidate["lexical_cue_score"] >= 1
    assert _lexical_source_candidate_is_supported(question, candidate, evidence)


def test_vi_mrc_answer_uses_lexical_source_recovery_only_for_supported_topic_query():
    evidence = [
        {"id": "S1", "text": "Giáo dục sức khỏe có nhiều hình thức khác nhau."},
        {"id": "S2", "text": (
            "Như vậy nội dung của giáo dục sức khỏe rất rộng, nó bao gồm các vấn đề "
            "liên quan đến sức khỏe thể chất, sức khỏe tinh thần và sức khỏe xã hội."
        )},
        {"id": "S3", "text": "Giáo dục sức khỏe nhằm nâng cao sức khỏe."},
    ]
    reader = object.__new__(ViMrcReader)
    reader.null_margin_threshold = 5.0
    reader.top_spans_per_window = 8
    reader.identity = {"reader": "test"}
    reader.candidates = lambda question, items: [{
        "answer": items[0]["text"], "source": items[0]["id"],
        "start": 0, "end": len(items[0]["text"]), "null_margin": 11.0,
        "passage_rank": 1, "window_index": 0,
    }]

    result = reader.answer("Nội dung giáo dục sức khỏe là gì?", evidence)

    assert result["status"] == "answered"
    assert result["candidate"]["source"] == "S2"
    assert result["acceptance_reason"] in {"lexical_source", "topic_overlap"}


def test_vi_mrc_location_lexical_recovery_does_not_replace_confident_span():
    evidence = [
        {"id": "S1", "text": "Schrödinger giới thiệu cơ học sóng."},
        {"id": "S2", "text": (
            "Schrödinger chữa bệnh tại Arosa. Cũng chính tại đây, ông đã thiết lập "
            "phương trình sóng nổi tiếng trong cơ học lượng tử."
        )},
    ]
    reader = object.__new__(ViMrcReader)
    reader.null_margin_threshold = 5.0
    reader.top_spans_per_window = 8
    reader.identity = {"reader": "test"}
    start = evidence[1]["text"].index("Arosa")
    reader.candidates = lambda question, items: [{
        "answer": "Arosa", "source": "S2", "start": start, "end": start + 5,
        "null_margin": 18.5, "passage_rank": 2, "window_index": 1,
    }]

    result = reader.answer("Erwin Schrödinger đã nghiên cứu ra phương trình sóng lúc ở đâu?", evidence)

    assert result["answer"] == "Arosa"
    assert result["candidate"]["source"] == "S2"
    assert result["acceptance_reason"] != "lexical_source"


def test_vi_mrc_list_membership_location_keeps_confident_place_answer():
    evidence = [{"id": "S1", "text": (
        "Evason Hideaway là khu nghỉ dưỡng tại Khánh Hòa. "
        "Xem danh sách đầy đủ hơn tại các resort Khánh Hòa năm 2005."
    )}]
    answer = "Evason Hideaway"
    start = evidence[0]["text"].index(answer)
    reader = object.__new__(ViMrcReader)
    reader.null_margin_threshold = 5.0
    reader.top_spans_per_window = 8
    reader.identity = {"reader": "test"}
    reader.candidates = lambda question, items: [{
        "answer": answer, "source": "S1", "start": start,
        "end": start + len(answer), "null_margin": 17.6,
        "passage_rank": 1, "window_index": 0,
    }]

    result = reader.answer(
        "Tại Khánh Hòa thì nơi nào đã được xếp vào danh sách 20 resort tốt nhất thế giới vào năm 2005?",
        evidence,
    )

    assert result["answer"] == answer
    assert result["acceptance_reason"] != "lexical_source"


def test_vi_mrc_language_recovery_does_not_replace_confident_answer():
    evidence = [
        {"id": "S1", "text": "Đó là động từ, danh từ, tính từ, trạng từ, giới từ và liên từ."},
        {"id": "S2", "text": 'Trong tiếng Anh sử dụng "to be hungry" như một cụm ví dụ.'},
    ]
    reader = object.__new__(ViMrcReader)
    reader.null_margin_threshold = 5.0
    reader.top_spans_per_window = 8
    reader.identity = {"reader": "test"}
    answer = "động từ, danh từ, tính từ, trạng từ, giới từ và liên từ"
    start = evidence[0]["text"].index(answer)
    reader.candidates = lambda question, items: [{
        "answer": answer, "source": "S1", "start": start, "end": start + len(answer),
        "null_margin": 23.2, "passage_rank": 1, "window_index": 0,
    }]

    result = reader.answer("Tiếng Anh có những từ loại nào?", evidence)

    assert answer in result["answer"]
    assert result["candidate"]["source"] == "S1"
    assert result["acceptance_reason"] != "language_source"


@pytest.mark.parametrize(("question", "text", "answer"), [
    (
        "Pyrit thường gắn với các chất nào khi được tìm thấy?",
        "Pyrit thường được tìm thấy cùng các sulfua hay ôxít khác trong các mạch thạch anh.",
        "các sulfua hay ôxít khác",
    ),
    (
        "Trong tiếng Hoa, từ hồng y được viết như thế nào?",
        'Từ hồng y vốn phát xuất từ Hồng y chủ giáo (紅衣主教) trong tiếng Hoa.',
        "紅衣主教",
    ),
])
def test_vi_mrc_keeps_confident_pre_expansion_candidate(question, text, answer):
    reader = object.__new__(ViMrcReader)
    reader.null_margin_threshold = 5.0
    reader.top_spans_per_window = 8
    reader.identity = {"reader": "test"}
    start = text.index(answer)
    reader.candidates = lambda query, items: [{
        "answer": answer, "source": "S1", "start": start,
        "end": start + len(answer), "null_margin": 21.0,
        "passage_rank": 1, "window_index": 0,
    }]

    result = reader.answer(question, [{"id": "S1", "text": text}])

    assert result["status"] == "answered"
    assert result["answer"] == answer
    assert result["candidate"]["start"] == start
    assert result["candidate"]["end"] == start + len(answer)


def test_vi_mrc_pre_expansion_compaction_rejects_unrelated_single_token():
    text = "Ở phía Tây, tiếng Latinh có vai trò quan trọng trong hành chính và sau đó biến mất."
    answer = "tiếng Latinh có vai trò quan trọng trong hành chính"
    start = text.index(answer)
    reader = object.__new__(ViMrcReader)
    reader.null_margin_threshold = 5.0
    reader.top_spans_per_window = 8
    reader.identity = {"reader": "test"}
    reader.candidates = lambda query, items: [
        {
            "answer": answer, "source": "S1", "start": start,
            "end": start + len(answer), "null_margin": 21.0,
            "passage_rank": 1, "window_index": 0,
        },
        {
            "answer": "tiếng", "source": "S1", "start": start,
            "end": start + len("tiếng"), "null_margin": 20.9,
            "passage_rank": 1, "window_index": 0,
        },
    ]

    result = reader.answer(
        "Tiếng Latin đóng vai trò như thế nào ở phía Tây La Mã?",
        [{"id": "S1", "text": text}],
    )

    assert result["answer"] == answer


def test_vi_mrc_pre_expansion_compaction_preserves_completed_list():
    text = "Các loại gồm alpha, beta, gamma, delta."
    answer = "alpha, beta"
    reader = object.__new__(ViMrcReader)
    reader.null_margin_threshold = 5.0
    reader.top_spans_per_window = 8
    reader.identity = {"reader": "test"}
    start = text.index(answer)
    reader.candidates = lambda query, items: [{
        "answer": answer, "source": "S1", "start": start,
        "end": start + len(answer), "null_margin": 18.0,
        "passage_rank": 1, "window_index": 0,
    }]

    result = reader.answer("Nêu tên các loại được liệt kê?", [{"id": "S1", "text": text}])

    assert result["answer"] == "alpha, beta, gamma, delta"


@pytest.mark.parametrize(("text", "short_answer"), [
    ("A, B, C và D.", "A, B"),
    ("Thời kỳ Hoàng kim (Gilded Age) của phát triển.", "Thời kỳ Hoàng kim"),
    ("Một người giữ tên (nomen) trong suốt cuộc đời.", "Một người giữ tên ("),
    ("Một người giữ tên (nomen) trong suốt cuộc đời.", "Một người giữ tên (nomen)"),
])
def test_vi_mrc_pre_expansion_compaction_preserves_complete_syntax(text, short_answer):
    selected = {
        "answer": text, "source": "S1", "start": 0, "end": len(text),
        "null_margin": 20.0, "expanded": True,
    }
    short = {
        "answer": short_answer, "source": "S1", "start": 0,
        "end": len(short_answer), "null_margin": 20.0,
    }

    result = _prefer_compact_source_span(
        "Câu trả lời trực tiếp nào?", [selected, short], selected,
        [{"id": "S1", "text": text}],
    )

    assert result is None


def test_vi_mrc_pre_expansion_compaction_does_not_bypass_null_threshold():
    text = "Một câu dài chứa cụm trả lời ngắn và thêm bối cảnh không cần thiết."
    answer = "cụm trả lời ngắn"
    start = text.index(answer)
    selected = {
        "answer": text, "source": "S1", "start": 0, "end": len(text),
        "null_margin": 1.0, "expanded": True,
    }
    short = {
        "answer": answer, "source": "S1", "start": start,
        "end": start + len(answer), "null_margin": 1.0,
    }

    result = _prefer_compact_source_span(
        "Câu trả lời trực tiếp nào?", [selected, short], selected,
        [{"id": "S1", "text": text}], null_margin_threshold=5.0,
    )

    assert result is None


def test_vi_mrc_compact_span_preserves_boolean_comparison():
    text = "Những người không có bảo hiểm có nhiều khả năng mắc bệnh ung thư giai đoạn cuối hơn."
    answer = "có nhiều khả năng"
    start = text.index(answer)
    selected = {
        "answer": text, "source": "S1", "start": 0, "end": len(text),
        "null_margin": 20.0, "expanded": True,
    }
    short = {
        "answer": answer, "source": "S1", "start": start,
        "end": start + len(answer), "null_margin": 20.0,
    }

    result = _prefer_compact_source_span(
        "Có phải những người không có bảo hiểm dễ mắc bệnh ung thư giai đoạn cuối?",
        [selected, short], selected, [{"id": "S1", "text": text}],
    )

    assert result is None


def test_vi_mrc_definition_completion_uses_original_candidate_margin():
    text = "Bảo hiểm Cá cược: đây là các chiến lược bảo hiểm trên thị trường cá cược."
    short_answer = "các chiến lược bảo hiểm trên thị trường cá cược"
    long_answer = "đây là các chiến lược bảo hiểm trên thị trường cá cược"
    reader = object.__new__(ViMrcReader)
    reader.null_margin_threshold = 5.0
    reader.top_spans_per_window = 8
    reader.identity = {"reader": "test"}
    reader.candidates = lambda query, items: [
        {
            "answer": short_answer, "source": "S1", "start": text.index(short_answer),
            "end": text.index(short_answer) + len(short_answer), "null_margin": -5.86,
            "passage_rank": 1, "window_index": 0,
        },
        {
            "answer": long_answer, "source": "S1", "start": text.index(long_answer),
            "end": text.index(long_answer) + len(long_answer), "null_margin": -10.91,
            "passage_rank": 1, "window_index": 0,
        },
    ]

    result = reader.answer("Bảo hiểm cá cược là gì?", [{"id": "S1", "text": text}])

    assert result["status"] == "answered"
    assert result["answer"] == long_answer
    assert result["candidate"]["completion_base_margin"] == -5.86


def test_vi_mrc_function_recovery_rejects_negative_margin():
    text = "Công dụng chính của nó là bảo vệ tài chính. // Bảo hiểm xe"
    candidate = {
        "answer": "Công dụng chính của nó là bảo vệ tài chính.",
        "source": "S1", "start": 0, "end": len("Công dụng chính của nó là bảo vệ tài chính."), "null_margin": -6.4,
    }
    assert not _function_candidate_is_source_supported(
        "Chức năng của bảo hiểm vật chất xe là gì?", candidate,
        [{"id": "S1", "text": text}],
    )
    assert _function_candidate_is_source_supported(
        "Chức năng của bảo hiểm vật chất xe là gì?",
        {**candidate, "null_margin": 2.0}, [{"id": "S1", "text": text}],
    )


def test_vi_mrc_confident_outcome_prefetches_source_span_without_second_model_pass():
    reader = object.__new__(ViMrcReader)
    reader.fast_top_passages = 1
    reader.top_passages = 14
    reader.retry_margin_threshold = 5.0
    reader.retry_passages = 3
    reader.deep_retry_passages = 0
    calls = []
    evidence = [
        {
            "id": "S1",
            "text": "Một tập đoàn trong thị trường tự do có thể được thành lập và bán cho các nhà đầu tư tư nhân. // Tư nhân hóa // Dịch vụ công // vi-PublicServices",
        },
        {
            "id": "S2",
            "text": "Do đó, nó trở thành một dịch vụ tư nhân (không công khai). // Tư nhân hóa // Quốc hữu hóa và tư nhân hóa // Dịch vụ công // vi-PublicServices",
        },
        *[{"id": f"S{index}", "text": "Một đoạn khác."} for index in range(3, 15)],
    ]

    def fake_answer(question, items, _candidate_cache=None):
        calls.append(len(items))
        return {
            "status": "answered", "answer": "setup",
            "candidate": {"answer": "setup", "null_margin": 12.0},
        }

    reader.answer = fake_answer
    result = reader.answer_adaptive(
        "Điều gì đã xảy ra khi một công ty trên thị trường tự do được bán cho các nhà đầu tư tư nhân?", evidence,
    )

    assert calls == [1]
    assert result["answer"] == "Do đó, nó trở thành một dịch vụ tư nhân (không công khai)."
    assert result["adaptive"]["outcome_prefetched"] is True
    assert result["adaptive"]["passes"] == 1


def test_vi_mrc_uncertain_outcome_retry_keeps_full_pool():
    reader = object.__new__(ViMrcReader)
    reader.fast_top_passages = 1
    reader.top_passages = 14
    reader.retry_margin_threshold = 5.0
    reader.retry_passages = 3
    reader.deep_retry_passages = 0
    calls = []

    def fake_answer(question, evidence, _candidate_cache=None):
        calls.append(len(evidence))
        answer = "wide" if len(evidence) == 14 else "setup"
        return {
            "status": "answered", "answer": answer,
            "candidate": {"answer": answer, "null_margin": 3.0 if len(evidence) == 1 else 12.0},
        }

    reader.answer = fake_answer
    result = reader.answer_adaptive(
        "Điều gì đã xảy ra khi công ty được bán?",
        [{"id": f"S{index}"} for index in range(14)],
    )

    assert calls == [1, 14]
    assert result["answer"] == "wide"


def test_vi_mrc_complete_fact_restores_full_date():
    selected = {"answer": "1912", "source": "S1", "null_margin": 14.54}
    full = {"answer": "22 tháng 9 năm 1912", "source": "S1", "null_margin": 8.38}

    result = _prefer_complete_fact_span(
        "Hàn Mạc Tử sinh năm mấy", selected, [selected, full], 5.0,
    )

    assert result["answer"] == "22 tháng 9 năm 1912"


def test_vi_mrc_complete_fact_restores_location_hierarchy():
    selected = {"answer": "Quảng Bình", "source": "S1", "null_margin": 9.68}
    full = {
        "answer": "thôn Phước Long, xã Chương Tín, huyện Phong Lộc, tỉnh Quảng Bình",
        "source": "S1", "null_margin": 5.75,
    }
    shorter = {
        "answer": "Phong Lộc, tỉnh Quảng Bình",
        "source": "S1", "null_margin": 6.55,
    }

    result = _prefer_complete_fact_span(
        "Nguyễn Hữu Cảnh là người ở địa phương nào", selected, [selected, shorter, full], 5.0,
    )

    assert result["answer"] == full["answer"]


def test_vi_mrc_complete_fact_keeps_related_second_year():
    selected = {"answer": "năm 1969", "source": "S1", "null_margin": 19.57}
    full = {"answer": "năm 1969 và khánh thành vào năm 1974", "source": "S1", "null_margin": 12.13}
    longer = {
        "answer": "năm 1969 và khánh thành vào năm 1974 bằng tiền quyên góp của đồng bào phật tử .",
        "source": "S1", "null_margin": 14.97,
    }

    result = _prefer_complete_fact_span(
        "Niết Bàn Tịnh Xá được xây dựng năm nào", selected, [selected, full, longer], 5.0,
    )

    assert result["answer"] == full["answer"]


def test_vi_mrc_complete_fact_does_not_expand_already_complete_date():
    selected = {"answer": "Ngày 6 tháng 11 năm 2003", "source": "S1", "null_margin": 14.54}
    longer = {
        "answer": "Ngày 6 tháng 11 năm 2003, Chính phủ ra Nghị định 132/2003/NĐ-CP",
        "source": "S1", "null_margin": 12.13,
    }

    assert _prefer_complete_fact_span(
        "Chính phủ ra Nghị định khi nào?", selected, [selected, longer], 5.0,
    ) is None


def test_vi_mrc_complete_fact_does_not_expand_unrelated_second_year():
    selected = {"answer": "năm 1891", "source": "S1", "null_margin": 14.54}
    unrelated = {
        "answer": "năm 1891, nghiên cứu về vệ sinh dịch tễ và Sở Ngư nghiệp Đông Dương năm 1922",
        "source": "S1", "null_margin": 12.13,
    }

    assert _prefer_complete_fact_span(
        "Sở Y tế được thành lập năm nào?", selected, [selected, unrelated], 5.0,
    ) is None


def test_vi_mrc_complete_fact_does_not_expand_low_margin_candidate():
    selected = {"answer": "1912", "source": "S1", "null_margin": 14.54}
    full = {"answer": "22 tháng 9 năm 1912", "source": "S1", "null_margin": 4.99}

    assert _prefer_complete_fact_span(
        "Hàn Mạc Tử sinh năm mấy", selected, [selected, full], 5.0,
    ) is None


def test_vi_mrc_temporal_recovery_does_not_replace_confident_answer():
    evidence = [
        {"id": "S1", "text": "Putin ly dị vào ngày 20 tháng 8 năm 1991."},
        {"id": "S2", "text": "Putin ly dị vào Ngày 02.04.2014."},
    ]
    reader = object.__new__(ViMrcReader)
    reader.null_margin_threshold = 5.0
    reader.top_spans_per_window = 8
    reader.identity = {"reader": "test"}
    answer = "Ngày 02.04.2014"
    start = evidence[1]["text"].index(answer)
    reader.candidates = lambda query, items: [{
        "answer": answer, "source": "S2", "start": start,
        "end": start + len(answer), "null_margin": 19.0,
        "passage_rank": 2, "window_index": 1,
    }]

    result = reader.answer("Khi nào Putin ly dị?", evidence)

    assert result["answer"] == answer
    assert result["candidate"]["source"] == "S2"
    assert result["acceptance_reason"] != "temporal_source"


def test_vi_mrc_temporal_recovery_requires_more_than_shared_entity():
    result = _prefer_temporal_source_span(
        "Khi nào Putin chính thức công bố ly dị?", [],
        [{"id": "S1", "text": "Putin được bổ nhiệm vào tháng 8 năm 1999."}],
    )

    assert result is None


@pytest.mark.parametrize("completion_flag", ["source_list_completed", "complete_definition"])
def test_vi_mrc_completion_does_not_accept_very_negative_candidate(completion_flag):
    text = "Một câu trả lời không đủ tin cậy."
    reader = object.__new__(ViMrcReader)
    reader.null_margin_threshold = 5.0
    reader.top_spans_per_window = 8
    reader.identity = {"reader": "test"}
    reader.candidates = lambda query, items: [{
        "answer": text, "source": "S1", "start": 0, "end": len(text),
        "null_margin": -16.0, completion_flag: True,
        "passage_rank": 1, "window_index": 0,
    }]

    result = reader.answer("Câu trả lời trực tiếp?", [{"id": "S1", "text": text}])

    assert result["status"] == "insufficient_evidence"
    assert result["candidate"] is None


def test_mrc_tail_uses_only_ranked_authorized_children():
    class Retriever:
        children = {
            "c1": {"id": "c1", "text": "first", "section_path": [],
                   "retrieval_eligible": True},
            "c2": {"id": "c2", "text": "second", "section_path": [],
                   "retrieval_eligible": True},
            "c3": {"id": "c3", "text": "not granted", "section_path": [],
                   "retrieval_eligible": True},
        }

    evidence = [{"id": "S1", "text": "first", "record": {"id": "c1"}}]
    result = _authorized_mrc_tail(
        evidence, {"ranked_child_ids": ["c1", "c3", "c2"]}, Retriever(),
        {"c1", "c2"}, limit=3,
    )

    assert [item["id"] for item in result] == ["S1", "S2"]
    assert [item["record"]["id"] for item in result] == ["c1", "c2"]


def test_vi_mrc_parenthesized_list_completion_is_source_bound():
    evidence = [{
        "id": "S1",
        "text": "Nhiều món ăn đã trở thành đặc sản, như phở chua, cháo nhộng ong, thịt chua Thanh Sơn (Phú Thọ).",
    }]
    start = evidence[0]["text"].index("thịt chua Thanh Sơn")
    result = _complete_parenthesized_list(
        "Các món ăn đặc sản tới từ Phú Thọ là gì?",
        [{
            "source": "S1", "answer": "thịt chua Thanh Sơn", "start": start,
            "end": start + len("thịt chua Thanh Sơn"), "null_margin": -8.0,
        }],
        evidence,
    )

    assert result["answer"] == "phở chua, cháo nhộng ong, thịt chua Thanh Sơn"
    assert evidence[0]["text"][result["start"]:result["end"]] == result["answer"]


def test_vi_mrc_retry_pool_keeps_top_hit_and_finds_lexical_match():
    evidence = [
        {"id": "S1", "text": "một đoạn tổng quát"},
        {"id": "S2", "text": "Riccadi cho Edward vay tiền"},
        {"id": "S3", "text": "một đoạn khác"},
    ]

    selected = _retry_evidence("Vai trò của Riccadi đối với Edward là gì?", evidence, 2)

    assert [item["id"] for item in selected] == ["S1", "S2"]


def test_vi_mrc_policy_routes_to_reader_and_preserves_pipeline_contract():
    text = _evidence()[0]["text"]

    class Counter:
        identity = {"unit": "tokens", "name": "fake"}

    class Retriever:
        counter = Counter()
        identity = {"retrieval": "fake"}
        children = {"child-1": {"id": "child-1"}}

        def retrieve(self, request, *, authorize):
            authorize()
            return {"context": {"items": [{
                "id": "child-1", "source_id": "history:v1", "section_path": [],
                "text": text, "source_spans": [{"start": 0, "end": len(text),
                                                    "source_start": 200, "source_end": 200 + len(text)}],
            }]}, "trace": {}}

    class Generator:
        counter = Counter()
        identity = {"generator": "fake"}
        context_tokens = 4096
        max_new_tokens = 128

        def count_messages(self, messages):
            return sum(len(item["content"]) for item in messages)

        def generate(self, messages, schema):
            raise AssertionError("vi_mrc must not call the text generator")

    class Reader:
        top_passages = 3
        identity = {"reader": "fake-vi-mrc"}

        def answer_adaptive(self, question, evidence):
            value = "Lý Định Quốc"
            return {"status": "answered", "candidate": {
                "source": evidence[0]["id"], "answer": value, "start": 0,
                "end": len(value), "null_margin": 4.2,
            }}

    pipeline = RagPipeline(Retriever(), generator=Generator(), answer_policy="vi_mrc",
                           mrc_reader=Reader())
    result = pipeline.answer(SearchRequest("Ai phản công năm 1648?"),
                             authorize=lambda: {"child-1"})

    assert result["version"] == VI_MRC_RAG_VERSION
    assert result["answer"] == "Lý Định Quốc [S1]"
    assert result["trace"]["answer_policy"] == "vi_mrc"
    assert result["trace"]["mrc_reader"]["primary"]["status"] == "answered"


def test_vi_mrc_multiclause_source_span_skips_hosted_synthesis():
    text = "Đại hội đồng đề cử Tổng Giám đốc, thông qua chính sách tài chính của WHO."

    class Counter:
        identity = {"unit": "tokens", "name": "fake-multiclause"}

    class Retriever:
        counter = Counter()
        identity = {"retrieval": "fake-multiclause"}
        children = {"child-1": {"id": "child-1"}}

        def retrieve(self, request, *, authorize):
            authorize()
            return {"context": {"items": [{
                "id": "child-1", "source_id": "history:v1", "section_path": [],
                "text": text, "source_spans": [{"start": 0, "end": len(text),
                                                    "source_start": 200, "source_end": 200 + len(text)}],
            }]}, "trace": {}}

    class Generator:
        counter = Counter()
        identity = {"generator": "fake-multiclause"}
        context_tokens = 4096
        max_new_tokens = 128

        def count_messages(self, messages):
            return sum(len(item["content"]) for item in messages)

        def generate(self, messages, schema):
            raise AssertionError("same-source multiclause should stay source-bound")

    class Reader:
        top_passages = 3
        identity = {"reader": "fake-multiclause"}

        def answer_adaptive(self, question, evidence):
            answer = "Tổng Giám đốc, thông qua chính sách tài chính của WHO."
            return {"status": "answered", "answer": answer, "candidate": {
                "source": evidence[0]["id"], "answer": answer, "start": 19,
                "end": 19 + len(answer), "null_margin": 8.0,
                "complete_multiclause": True,
            }}

    result = RagPipeline(
        Retriever(), generator=Generator(), answer_policy="vi_mrc",
        mrc_reader=Reader(), mrc_recovery=False,
    ).answer(
        SearchRequest("Đại hội đồng đề cử ai? Nó đang áp dụng cái gì?"),
        authorize=lambda: {"child-1"},
    )
    assert result["status"] == "answered"
    assert result["answer"] == "Đại hội đồng đề cử Tổng Giám đốc, thông qua chính sách tài chính của WHO. [S1]"
    assert result["trace"]["answer_strategy"] == "reasoning:source_bound_multipart"


def test_vi_mrc_abstention_gets_one_validated_generator_fallback():
    text = _evidence()[0]["text"]

    class Counter:
        identity = {"unit": "tokens", "name": "fake-fallback"}

    class Retriever:
        counter = Counter()
        identity = {"retrieval": "fake-fallback"}
        children = {"child-1": {"id": "child-1"}}

        def retrieve(self, request, *, authorize):
            authorize()
            return {"context": {"items": [{
                "id": "child-1", "source_id": "history:v1", "section_path": [],
                "text": text, "source_spans": [{
                    "start": 0, "end": len(text), "source_start": 200,
                    "source_end": 200 + len(text),
                }],
            }]}, "trace": {}}

    class Generator:
        counter = Counter()
        identity = {"generator": "fake-fallback"}
        context_tokens = 4096
        max_new_tokens = 128

        def __init__(self):
            self.calls = 0

        def count_messages(self, messages):
            return sum(len(item["content"]) for item in messages)

        def generate(self, messages, schema):
            self.calls += 1
            return {
                "finish_reason": "stop",
                "text": '{"status":"answered","claims":[{"text":"Lý Định Quốc","evidence":[{"id":"S1"}]}]}',
            }

    class Reader:
        top_passages = 1
        identity = {"reader": "fake-abstaining-reader"}

        def answer(self, question, evidence):
            return {"status": "insufficient_evidence", "candidate": None, "candidates": []}

    generator = Generator()
    pipeline = RagPipeline(
        Retriever(), generator=generator, answer_policy="vi_mrc",
        mrc_reader=Reader(), mrc_recovery=False, mrc_generator_fallback=True,
    )
    result = pipeline.answer(
        SearchRequest("Ai phản công năm 1648?"), authorize=lambda: {"child-1"}
    )

    assert generator.calls == 1
    assert result["status"] == "answered"
    assert result["answer"] == "Lý Định Quốc [S1]"
    assert result["trace"]["answer_strategy"] == "generator:mrc_abstention_fallback"
    assert result["trace"]["answer_fallback"] == "mrc_reader_abstention"
    assert result["trace"]["mrc_reader"]["generator_fallback"]["status"] == "answered"


def test_vi_mrc_abstention_uses_authorized_lexical_recovery():
    class Counter:
        identity = {"unit": "tokens", "name": "fake"}

    class Retriever:
        counter = Counter()
        identity = {"retrieval": "fake-recovery"}
        children = {
            "child-1": {"id": "child-1", "source_id": "source:seen", "retrieval_eligible": True},
            "child-2": {"id": "child-2", "source_id": "source:recovered", "retrieval_eligible": True},
        }
        sources = {
            "source:seen": "Một đoạn không chứa đáp án.",
            "source:recovered": "Đáp án là màu xanh.",
        }

        def retrieve(self, request, *, authorize):
            authorize()
            text = self.sources["source:seen"]
            return {"context": {"items": [{
                "id": "child-1", "source_id": "source:seen", "section_path": [],
                "text": text, "source_spans": [{"start": 0, "end": len(text),
                                                    "source_start": 0, "source_end": len(text)}],
            }]}, "trace": {}}

    class Generator:
        counter = Counter()
        identity = {"generator": "fake"}
        context_tokens = 4096
        max_new_tokens = 128

        def count_messages(self, messages):
            return sum(len(item["content"]) for item in messages)

        def generate(self, messages, schema):
            raise AssertionError("vi_mrc must not call the text generator")

    class Reader:
        top_passages = 3
        identity = {"reader": "fake-recovery"}

        def answer(self, question, evidence):
            if evidence[0]["id"] == "S1":
                return {"status": "insufficient_evidence", "candidates": []}
            value = "Đáp án là màu xanh"
            return {"status": "answered", "candidate": {
                "source": evidence[0]["id"], "answer": value, "start": 0,
                "end": len(value), "null_margin": 1.0,
            }}

    pipeline = RagPipeline(Retriever(), generator=Generator(), answer_policy="vi_mrc",
                           mrc_reader=Reader())
    result = pipeline.answer(SearchRequest("đáp án là gì?"),
                             authorize=lambda: {"child-1", "child-2"})

    assert result["status"] == "answered"
    assert result["answer"] == "Đáp án là màu xanh [R1]"
    assert result["trace"]["answer_fallback"] == "mrc_lexical_date_recovery"
    assert result["trace"]["mrc_reader"]["recovery"]["source_ids"] == ["source:recovered"]


def test_vi_mrc_seed_limit_is_explicit_and_validated():
    assert vi_mrc_config().seed_limit == 12
    assert vi_mrc_config(seed_limit=16).seed_limit == 16
    with pytest.raises(ValueError, match="seed_limit"):
        vi_mrc_config(seed_limit=21)


def test_mrc_tail_answer_requires_retry_margin():
    class Reader:
        retry_margin_threshold = 5.0

    answered = {"status": "answered"}
    assert _mrc_tail_answer_is_confident(
        {"candidate": {"null_margin": 13.7}}, answered, Reader(),
    )
    assert not _mrc_tail_answer_is_confident(
        {"candidate": {"null_margin": 3.1}}, answered, Reader(),
    )
    assert not _mrc_tail_answer_is_confident(
        {"candidate": None}, answered, Reader(),
    )
    assert not _mrc_tail_answer_is_confident(
        {"candidate": {"null_margin": 20.0}}, {"status": "insufficient_evidence"}, Reader(),
    )
