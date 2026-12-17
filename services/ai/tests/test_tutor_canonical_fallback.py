from uuid import uuid4

from rag.citations.source_quotes import source_quote_enums

from app.integrations.document_client import ActiveGrant
from app.modules.tutor.canonical_fallback import (
    fit_quotable_evidence,
    parse_canonical_records,
    rank_canonical_scope,
)


def _grant(source_id: str) -> ActiveGrant:
    return ActiveGrant(document_id=uuid4(), document_version_id=uuid4(), source_id=source_id)


def _artifact(*pages: list[dict]) -> dict:
    return {
        "schema_version": "idp-canonical-1",
        "pages": [{"page_number": n, "blocks": blocks} for n, blocks in enumerate(pages, 1)],
    }


def _page_text(artifact: dict, page: int) -> str:
    del page
    from rag.indexing.canonical_text import canonical_to_markdown

    text, _ = canonical_to_markdown(artifact)
    return text


def test_source_offsets_match_page_text_after_whitespace_and_long_blocks():
    long_block = "  " + " ".join(f"câu{i} về phóng xạ hạt nhân" for i in range(120)) + "  "
    artifact = _artifact(
        [
            {"type": "Text", "text": "  Mở đầu chương.  "},
            {"type": "Text", "text": long_block},
            {"type": "Text", "text": "\nKết luận chương.\n"},
        ]
    )
    records = parse_canonical_records(_grant("s"), artifact)
    source = _page_text(artifact, 1)
    assert len(records) > 2
    for record in records:
        span = record["source_spans"][0]
        assert source[span["source_start"] : span["source_end"]] == record["text"]
        assert record["text"] == record["text"].strip()
        assert len(record["text"]) <= 900


def test_held_excluded_and_running_header_blocks_are_not_evidence():
    artifact = _artifact(
        [
            {"type": "PageHeader", "text": "Chương 1. Mệnh đề và tập hợp"},
            {"type": "Text", "text": "Nội dung đọc sai", "held": True},
            {"type": "Text", "text": "Nội dung bị loại", "excluded": True},
            {"type": "Picture", "text": "", "markdown": "![](assets/p1.png)"},
            {"type": "Text", "text": "Mệnh đề là một câu khẳng định đúng hoặc sai."},
            {"type": "PageNumber", "text": "7"},
        ]
    )
    records = parse_canonical_records(_grant("s"), artifact)
    # The held block's text never becomes evidence; a non-quotable marker says it exists (ISS-06).
    expected = (
        "⟦Phần tài liệu chưa dùng được: đoạn văn⟧\n\n"
        "Mệnh đề là một câu khẳng định đúng hoặc sai."
    )
    assert [r["text"] for r in records] == [expected]
    assert all("Nội dung đọc sai" not in r["text"] for r in records)


def test_ranking_matches_whole_terms_not_substrings():
    artifact = _artifact(
        [{"type": "Text", "text": "Bao nhiêu bao gạo được chở về kho hàng hôm nay."}],
        [{"type": "Text", "text": "Tam giác có ba cạnh bằng nhau gọi là tam giác đều."}],
    )
    records = parse_canonical_records(_grant("s"), artifact)
    ranked = rank_canonical_scope(
        [records],
        "Tam giác có ba cạnh bằng nhau gọi là gì?",
        per_source=1,
        limit=1,
    )
    assert ranked[0]["page"] == 2


def test_shared_ranking_prefers_the_relevant_document_and_rejects_unrelated_questions():
    math = parse_canonical_records(
        _grant("math"),
        _artifact(
            [
                {
                    "type": "Text",
                    "text": "Định lý côsin: a² = b² + c² − 2bc cos A trong tam giác ABC.",
                }
            ]
        ),
    )
    bio = parse_canonical_records(
        _grant("bio"),
        _artifact([{"type": "Text", "text": "Quần thể thỏ và linh miêu biến động theo chu kỳ."}]),
    )
    ranked = rank_canonical_scope(
        [bio, math], "Viết định lý côsin cho tam giác ABC", per_source=4, limit=4
    )
    assert [r["source_id"] for r in ranked] == ["math"]
    assert rank_canonical_scope([bio, math], "Thời tiết Hà Nội ngày mai thế nào?") == []


def test_fused_lists_rank_the_relevant_document_first_instead_of_alternating():
    from app.modules.tutor.canonical_fallback import fuse_ranked_lists

    def records(source, texts):
        return parse_canonical_records(
            _grant(source), _artifact(*[[{"type": "Text", "text": t}] for t in texts])
        )

    bio = records("bio", ["Quần thể thỏ và linh miêu.", "Mô hình con mồi và thú săn."])
    math = records(
        "math",
        ["Định lý côsin: a² = b² + c² − 2bc cos A.", "Định lý côsin dùng để tính cạnh tam giác."],
    )
    fused = fuse_ranked_lists([bio, math], "Phát biểu định lý côsin trong tam giác", limit=3)
    assert [r["source_id"] for r in fused[:2]] == ["math", "math"]
    assert fuse_ranked_lists([bio, math], "Giá vàng hôm nay bao nhiêu?") == []


def test_typed_subscripts_match_flattened_latex_formulas():
    from app.modules.tutor.canonical_fallback import _search_terms

    source = _search_terms(r"Nghiệm N(t) = N_{0}e^{-kt}, với x^{2} \geq 0 trên \mathbb{R}")[0]
    question = _search_terms("Viết N(t) theo N₀ và k, x² trên ℝ")[0]
    assert {"n0", "x2", "r"} <= set(source) & set(question)
    assert "kt" in source  # "e^{-kt}" no longer hides its parts


def test_requested_page_is_offered_first():
    artifact = _artifact(
        [{"type": "Text", "text": "Phương trình vi phân cấp hai và nghiệm tổng quát."}],
        [{"type": "Text", "text": "Bài tập cuối chương."}],
    )
    records = parse_canonical_records(_grant("s"), artifact)
    ranked = rank_canonical_scope(
        [records],
        "Giải thích giúp mình trang 2 về phương trình vi phân",
        per_source=2,
        limit=2,
    )
    assert ranked[0]["page"] == 2


def test_one_oversized_record_does_not_drop_later_records():
    grant = _grant("s")
    huge = {
        "source_id": "s",
        "page": 1,
        "section_path": ["doc", "Trang 1"],
        "text": "; ".join(f"Mệnh đề {i} về phóng xạ hạt nhân nguyên tử" for i in range(2000)),
        "source_spans": [],
    }
    huge["source_spans"] = [
        {
            "start": 0,
            "end": len(huge["text"]),
            "source_start": 0,
            "source_end": len(huge["text"]),
            "page": 1,
        }
    ]
    small = parse_canonical_records(
        grant,
        _artifact(
            [],
            [{"type": "Text", "text": "Chu kỳ bán rã là thời gian để một nửa lượng chất phân rã."}],
        ),
    )
    later = parse_canonical_records(
        grant,
        _artifact([], [], [{"type": "Text", "text": "Carbon-14 dùng để định tuổi mẫu vật cổ."}]),
    )
    fitted = fit_quotable_evidence([*small, huge, *later])
    pages = [item["record"]["page"] for item in fitted]
    assert 2 in pages and 3 in pages
    assert set(source_quote_enums(fitted)) == {item["id"] for item in fitted}


def test_document_preamble_and_conversational_rephrasing_still_retrieve():
    sgk = parse_canonical_records(
        _grant("sgk"),
        _artifact(
            [{"type": "Text", "text": "Bài 14. Các số đặc trưng đo độ phân tán."}],
            [
                {
                    "type": "Text",
                    "text": (
                        "Khoảng biến thiên, kí hiệu là R, là hiệu số giữa giá trị lớn nhất "
                        "và giá trị nhỏ nhất trong mẫu số liệu. Khoảng biến thiên dùng để đo "
                        "độ phân tán của mẫu số liệu; rất dễ bị ảnh hưởng bởi giá trị bất thường."
                    ),
                }
            ],
        ),
        document_name="SGK Toán 10 trích 5 trang (VL test)",
    )
    other = parse_canonical_records(
        _grant("other"),
        _artifact([{"type": "Text", "text": "Phương trình vi phân tuyến tính cấp một."}]),
        document_name="phương trình vi phân",
    )
    prompts = [
        "Mình đang đọc SGK Toán 10 trích 5 trang (VL test), phiên bản 1 theo sách thì khoảng biến thiên là gì",
        "Giải thích giúp em khái niệm khoảng biến thiên ngắn gọn dễ hiểu nhé",
        "Nhược điểm và hạn chế của khoảng biến thiên là gì?",
        "Hiệu giữa giá trị lớn nhất và nhỏ nhất gọi là gì?",
    ]
    for prompt in prompts:
        ranked = rank_canonical_scope([other, sgk], prompt, per_source=4, limit=4)
        assert ranked, f"expected hits for: {prompt}"
        assert ranked[0]["source_id"] == "sgk"
        assert ranked[0]["page"] == 2
    assert rank_canonical_scope([other, sgk], "Thời tiết Hà Nội ngày mai thế nào?") == []


def test_generate_turn_expands_synonym_paraphrases_when_lexical_misses(sqlite_db, monkeypatch):
    from threading import Event
    from types import SimpleNamespace

    from rag.generation.pipeline import TaskResult
    from rag.generation.policy.config import TutorConfig

    from app.config import Settings
    from app.integrations.document_client import GrantSnapshot
    from app.modules.tutor import generation
    from app.modules.tutor.models import TutorMode
    from app.runtime.rag_runtime import RagRuntime

    grant = _grant("sgk")
    quote = (
        "Khoảng biến thiên, kí hiệu là R, là hiệu số giữa giá trị lớn nhất "
        "và giá trị nhỏ nhất trong mẫu số liệu."
    )
    records = parse_canonical_records(
        grant,
        _artifact(
            [{"type": "Text", "text": "Mở đầu chương về bảng thống kê và tần số."}],
            [{"type": "Text", "text": quote}],
        ),
        document_name="SGK Toán 10 trích 5 trang (VL test)",
    )
    runtime = RagRuntime(
        Settings(core_service_key="k", document_mode="disabled", learning_mode="disabled")
    )
    runtime.store_canonical_records(grant.document_version_id, records)
    scope = GrantSnapshot(class_id=uuid4(), school_id=uuid4(), grants=(grant,))

    calls: list[str] = []

    def fake_run(spec, task_input, evidence, **_kwargs):
        calls.append(spec.name)
        if spec.name == "qa.expand_query":
            assert "SGK Toán 10 trích 5 trang (VL test)" in task_input["documents"]
            return TaskResult(
                spec.name,
                spec.version,
                ok=True,
                value={"queries": ["khoảng biến thiên R hiệu số giá trị lớn nhất nhỏ nhất"]},
            )
        assert spec.name == "qa.quick"
        assert any("Khoảng biến thiên" in item["text"] for item in evidence)
        chosen = next(item for item in evidence if "Khoảng biến thiên" in item["text"])
        return TaskResult(
            spec.name,
            spec.version,
            ok=True,
            value={
                "status": "answered",
                "claims": [
                    {
                        "text": "Đại lượng đó là khoảng biến thiên (kí hiệu R).",
                        "basis": "source",
                        "evidence": [
                            {
                                "id": chosen["id"],
                                "source_id": chosen["record"]["source_id"],
                                "quote": quote,
                                "source_spans": [{"start": 0, "end": len(quote), "page": 2}],
                            }
                        ],
                    }
                ],
                "missing_parts": [],
            },
        )

    monkeypatch.setattr(runtime, "pipeline", lambda: SimpleNamespace(run=fake_run))
    monkeypatch.setattr(generation, "active_corpora", lambda *_args: iter(()))

    # Pure synonym paraphrase with zero lexical overlap on page 2 -> triggers qa.expand_query!
    res = generation.generate_turn(
        "Độ chênh lệch giữa cực đại và cực tiểu gọi là gì?",
        TutorMode.QUICK_QA,
        None,
        scope,
        Event(),
        runtime=runtime,
        database=sqlite_db,
        config=TutorConfig(),
        grade=10,
        operation="ASK",
    )
    assert calls == ["qa.expand_query", "qa.quick"]
    assert res.rendered["status"] == "answered"
    assert "khoảng biến thiên" in res.rendered["claims"][0]["text"].lower()


def test_generate_turn_rescues_insufficient_evidence_via_query_expansion(sqlite_db, monkeypatch):
    from threading import Event
    from types import SimpleNamespace

    from rag.generation.pipeline import TaskResult
    from rag.generation.policy.config import TutorConfig

    from app.config import Settings
    from app.integrations.document_client import GrantSnapshot
    from app.modules.tutor import generation
    from app.modules.tutor.models import TutorMode
    from app.runtime.rag_runtime import RagRuntime

    grant = _grant("sgk")
    page1 = (
        "Ví dụ về bảng điểm kiểm tra giữa kỳ môn Toán của học sinh lớp 10A trong học kỳ một "
        "với các số liệu được thu thập đầy đủ theo từng tổ, giúp tính điểm trung bình cộng "
        "của lớp và theo dõi kết quả học tập chung trong năm học mới của toàn trường hiện nay."
    )
    page2 = "Nội dung ôn tập chung của chương về đại số và bảng tần số cơ bản."
    page4 = "Khoảng biến thiên rất dễ bị ảnh hưởng bởi giá trị bất thường."
    records = parse_canonical_records(
        grant,
        _artifact(
            [{"type": "Text", "text": page1}],
            [{"type": "Text", "text": page2}],
            [{"type": "Text", "text": "Mục đọc thêm về lịch sử thống kê."}],
            [{"type": "Text", "text": page4}],
        ),
        document_name="SGK Toán 10",
    )
    runtime = RagRuntime(
        Settings(core_service_key="k", document_mode="disabled", learning_mode="disabled")
    )
    runtime.store_canonical_records(grant.document_version_id, records)
    scope = GrantSnapshot(class_id=uuid4(), school_id=uuid4(), grants=(grant,))

    calls: list[str] = []

    def fake_run(spec, task_input, evidence, **_kwargs):
        calls.append(spec.name)
        if spec.name == "qa.expand_query":
            return TaskResult(
                spec.name,
                spec.version,
                ok=True,
                value={"queries": ["khoảng biến thiên ảnh hưởng giá trị bất thường"]},
            )
        assert spec.name == "qa.quick"
        match = next((item for item in evidence if "bất thường" in item["text"]), None)
        if match is None:
            return TaskResult(
                spec.name,
                spec.version,
                ok=True,
                value={"status": "insufficient_evidence", "claims": [], "missing_parts": []},
            )
        return TaskResult(
            spec.name,
            spec.version,
            ok=True,
            value={
                "status": "answered",
                "claims": [
                    {
                        "text": "Khoảng biến thiên rất dễ bị ảnh hưởng bởi giá trị bất thường.",
                        "basis": "source",
                        "evidence": [
                            {
                                "id": match["id"],
                                "source_id": match["record"]["source_id"],
                                "quote": page4,
                                "source_spans": [{"start": 0, "end": len(page4), "page": 4}],
                            }
                        ],
                    }
                ],
                "missing_parts": [],
            },
        )

    monkeypatch.setattr(runtime, "pipeline", lambda: SimpleNamespace(run=fake_run))
    monkeypatch.setattr(generation, "active_corpora", lambda *_args: iter(()))

    # Matches page 1 ("điểm", "lớp 10A") initially -> qa.quick returns insufficient_evidence -> expands -> finds page 4!
    res = generation.generate_turn(
        "Tại sao khi tính trên bảng điểm lớp 10A lại sai lệch khi xuất hiện số ngoại lai?",
        TutorMode.QUICK_QA,
        None,
        scope,
        Event(),
        runtime=runtime,
        database=sqlite_db,
        config=TutorConfig(),
        grade=10,
        operation="ASK",
    )
    assert calls == ["qa.quick", "qa.expand_query", "qa.quick"]
    assert res.rendered["status"] == "answered"
    assert "bất thường" in res.rendered["claims"][0]["text"]


def test_toc_demotion_and_neighbor_window_expansion():
    toc = {
        "type": "Text",
        "text": "MỤC LỤC\n2.4 Phương trình vi phân đẳng cấp ............ 26\n3.3 Phương trình tuyến tính thuần nhất ...... 49",
    }
    doc = parse_canonical_records(
        _grant("diff"),
        _artifact(
            [toc],
            [],
            [
                {
                    "type": "Text",
                    "text": "3.3 Phương trình tuyến tính cấp hai thuần nhất y'' + p(x)y' + q(x)y = 0.",
                }
            ],
            [
                {
                    "type": "Text",
                    "text": "Bài tập áp dụng 3.3: Giải phương trình y'' - 3y' + 2y = 0.",
                }
            ],
        ),
        document_name="phương trình vi phân",
    )
    # 1) Query without TOC words ranks real content pages above page 1 TOC.
    ranked_concept = rank_canonical_scope(
        [doc], "giải thích phương trình vi phân đẳng cấp và tuyến tính thuần nhất", limit=2
    )
    assert ranked_concept[0]["page"] == 3
    # 2) Query asking for exercises pulls in adjacent neighbor page 4.
    ranked_ex = rank_canonical_scope(
        [doc], "1 số bài tập về phương trình tuyến tính thuần nhất", limit=3
    )
    pages = [r["page"] for r in ranked_ex]
    assert 3 in pages and 4 in pages


def test_generate_turn_rescues_partially_answered_with_missing_parts(sqlite_db, monkeypatch):
    from threading import Event
    from types import SimpleNamespace

    from rag.generation.pipeline import TaskResult
    from rag.generation.policy.config import TutorConfig

    from app.config import Settings
    from app.integrations.document_client import GrantSnapshot
    from app.modules.tutor import generation
    from app.modules.tutor.models import TutorMode
    from app.runtime.rag_runtime import RagRuntime

    grant = _grant("diff")
    page1 = (
        "Phương trình tuyến tính cấp hai thuần nhất có dạng y'' + p(x)y' + q(x)y = 0, "
        "trong đó p(x) và q(x) là các hàm số liên tục trên khoảng xác định đang xét của bài toán "
        "vi phân cổ điển và thường gặp trong chương trình giải tích đại học."
    )
    page4 = "Bài toán minh họa: Giải y'' - 3y' + 2y = 0 thu được nghiệm y = C1 e^x + C2 e^(2x)."
    records = parse_canonical_records(
        grant,
        _artifact(
            [{"type": "Text", "text": page1}],
            [{"type": "Text", "text": "Nhận xét lý thuyết về không gian nghiệm."}],
            [{"type": "Text", "text": "Ghi chú thêm về hệ số hằng."}],
            [{"type": "Text", "text": page4}],
        ),
        document_name="phương trình vi phân",
    )
    runtime = RagRuntime(
        Settings(core_service_key="k", document_mode="disabled", learning_mode="disabled")
    )
    runtime.store_canonical_records(grant.document_version_id, records)
    scope = GrantSnapshot(class_id=uuid4(), school_id=uuid4(), grants=(grant,))

    calls: list[str] = []

    def fake_run(spec, task_input, evidence, **_kwargs):
        calls.append(spec.name)
        if spec.name == "qa.expand_query":
            return TaskResult(
                spec.name,
                spec.version,
                ok=True,
                value={"queries": ["bài toán minh họa giải y'' - 3y' + 2y = 0 nghiệm"]},
            )
        assert spec.name == "qa.quick"
        match_ex = next((item for item in evidence if "Bài toán minh họa" in item["text"]), None)
        if match_ex is None:
            return TaskResult(
                spec.name,
                spec.version,
                ok=True,
                value={
                    "status": "partially_answered",
                    "claims": [
                        {
                            "text": "Dạng tổng quát là y'' + p(x)y' + q(x)y = 0.",
                            "basis": "source",
                            "evidence": [
                                {
                                    "id": evidence[0]["id"],
                                    "source_id": evidence[0]["record"]["source_id"],
                                    "quote": page1,
                                    "source_spans": [{"start": 0, "end": len(page1), "page": 1}],
                                }
                            ],
                        }
                    ],
                    "missing_parts": ["Ví dụ bài tập cụ thể"],
                },
            )
        return TaskResult(
            spec.name,
            spec.version,
            ok=True,
            value={
                "status": "answered",
                "claims": [
                    {
                        "text": "Ví dụ bài tập: giải y'' - 3y' + 2y = 0 cho nghiệm y = C1 e^x + C2 e^(2x).",
                        "basis": "source",
                        "evidence": [
                            {
                                "id": match_ex["id"],
                                "source_id": match_ex["record"]["source_id"],
                                "quote": page4,
                                "source_spans": [{"start": 0, "end": len(page4), "page": 4}],
                            }
                        ],
                    }
                ],
                "missing_parts": [],
            },
        )

    monkeypatch.setattr(runtime, "pipeline", lambda: SimpleNamespace(run=fake_run))
    monkeypatch.setattr(generation, "active_corpora", lambda *_args: iter(()))

    res = generation.generate_turn(
        "Cho ví dụ mẫu phương trình tuyến tính thuần nhất",
        TutorMode.QUICK_QA,
        None,
        scope,
        Event(),
        runtime=runtime,
        database=sqlite_db,
        config=TutorConfig(),
        grade=12,
        operation="ASK",
    )
    assert calls == ["qa.quick", "qa.expand_query", "qa.quick"]
    assert res.rendered["status"] == "answered"
    assert "Ví dụ bài tập" in res.rendered["claims"][0]["text"]


def test_spaced_dot_toc_demotion_and_neighbor_cap_with_full_per_source():
    spaced_toc = {
        "type": "Text",
        "text": (
            "3.1 Khái niệm về phương trình vi phân cấp hai . . . . . . . . . . . . 43\n"
            "3.3 Phương trình tuyến tính thuần nhất . . . . . . . . . . . . . . . . 49"
        ),
    }
    doc = parse_canonical_records(
        _grant("diff"),
        _artifact(
            [spaced_toc],
            [
                {
                    "type": "Text",
                    "text": "Bài tập phương trình tuyến tính thuần nhất dạng tổng quát.",
                }
            ],
            [
                {
                    "type": "Text",
                    "text": "Ví dụ 3.3.1: Giải y'' - 5y' + 6y = 0 cho nghiệm C1 e^{2x} + C2 e^{3x}.",
                }
            ],
            [
                {
                    "type": "Text",
                    "text": "Phương trình tuyến tính thuần nhất với hệ số liên tục trên khoảng xác định.",
                }
            ],
            [
                {
                    "type": "Text",
                    "text": "Phương trình tuyến tính thuần nhất trong vật lý dao động điều hòa cổ điển.",
                }
            ],
            [
                {
                    "type": "Text",
                    "text": "Phương trình tuyến tính thuần nhất và không gian nghiệm hai chiều tuyến tính.",
                }
            ],
            [
                {
                    "type": "Text",
                    "text": "Phương trình tuyến tính thuần nhất bậc hai có hai nghiệm độc lập tuyến tính.",
                }
            ],
            [
                {
                    "type": "Text",
                    "text": "Phương trình tuyến tính thuần nhất với định thức Wronski khác không trên miền.",
                }
            ],
        ),
        document_name="phương trình vi phân",
    )
    ranked = rank_canonical_scope(
        [doc],
        "1 số bài tập về phương trình tuyến tính thuần nhất",
        per_source=6,
        limit=10,
    )
    pages = [r["page"] for r in ranked]
    assert pages[0] == 2  # Spaced-dot TOC page 1 is demoted; page 2 leads.
    assert 1 not in pages[:6]
    # Page 3 scores 0 on the query keywords and doc already fills per_source=6 across
    # pages 2,4,5,6,7,8; neighbor expansion must still pull adjacent page 3 right after kept[:2].
    assert 3 in pages and 1 <= pages.index(3) <= 3


def test_headings_and_chapter_intro_demoted_below_teaching_content():
    doc = parse_canonical_records(
        _grant("ode"),
        _artifact(
            [],
            [],
            [{"type": "Text", "text": "Chương 1. Phương trình vi phân cấp cao"}],
            [],
            [],
            [
                {
                    "type": "Text",
                    "text": "Chương 1 giới thiệu tổng quan về phương trình vi phân cấp cao.",
                }
            ],
            *([[] for _ in range(14)]),
            [
                {
                    "type": "Text",
                    "text": (
                        "Định nghĩa: Phương trình vi phân cấp cao là phương trình có dạng "
                        "F(x, y, y', ..., y^{(n)}) = 0."
                    ),
                }
            ],
            *([[] for _ in range(68)]),
            [
                {
                    "type": "Text",
                    "text": (
                        "Cấp của phương trình vi phân được xác định là bậc cao nhất của đạo hàm "
                        "có mặt trong phương trình đó. Ví dụ: y'' + 2y' + y = 0 là phương trình "
                        "vi phân cấp 2."
                    ),
                }
            ],
        ),
        document_name="Phương trình vi phân",
    )
    ranked = rank_canonical_scope(
        doc_sets := [doc], "giúp t học về Phương trình vi phân cấp cao", limit=4
    )
    assert len(doc_sets[0]) == 4
    pages = [r["page"] for r in ranked]
    assert set(pages[:2]) == {21, 90}
    assert pages.index(3) >= 2 and pages.index(6) >= 2


def test_fuse_ranked_lists_preserves_indexed_dense_hits_on_low_lexical_overlap():
    from app.modules.tutor.canonical_fallback import fuse_ranked_lists

    indexed = parse_canonical_records(
        _grant("idx-1"),
        _artifact([{"type": "Text", "text": "Khoảng biến thiên đo độ phân tán dữ liệu."}]),
    )
    unindexed = parse_canonical_records(
        _grant("raw-2"),
        _artifact([{"type": "Text", "text": "Phương trình bậc hai một ẩn."}]),
    )
    fused = fuse_ranked_lists(
        [indexed, unindexed],
        "công thức tính mức độ trải rộng mẫu số liệu",
        indexed_sources={"idx-1"},
    )
    assert [r["source_id"] for r in fused] == ["idx-1"]
    assert (
        fuse_ranked_lists(
            [indexed, unindexed],
            "công thức tính mức độ trải rộng mẫu số liệu",
        )
        == []
    )


def test_fit_quotable_evidence_prefers_query_centered_slice_on_long_chunk():
    long_prefix = " ".join(f"Phần mở đầu không liên quan số {i}." for i in range(95))
    target_tail = " Quy tắc xác định cấp phương trình vi phân dựa vào bậc đạo hàm cao nhất."
    long_record = parse_canonical_records(
        _grant("ode"),
        _artifact([{"type": "Text", "text": long_prefix + target_tail}]),
    )
    # Build one synthetic single oversized chunk to verify query-focused slicing.
    text = long_prefix + target_tail
    single_long = [
        {
            "source_id": "ode",
            "page": 90,
            "section_path": ["ode", "Trang 90"],
            "text": text,
            "source_spans": [
                {
                    "start": 0,
                    "end": len(text),
                    "source_start": 0,
                    "source_end": len(text),
                    "page": 90,
                }
            ],
        }
    ]
    assert len(long_record) >= 2
    fitted = fit_quotable_evidence(
        single_long, question="cách xác định cấp phương trình vi phân bậc đạo hàm"
    )
    assert len(fitted) == 1
    assert "bậc đạo hàm cao nhất" in fitted[0]["text"]


def test_fit_quotable_evidence_incremental_matches_full_schema_validation():
    pages = [
        [
            {
                "type": "Text",
                "text": f"Mục {i}. Định nghĩa số {i} về hàm số liên tục và đạo hàm bậc nhất trên đoạn [a, b]. "
                + ("Chi tiết bổ sung về tính chất đơn điệu của hàm số. " * 12),
            }
        ]
        for i in range(1, 7)
    ]
    records = parse_canonical_records(_grant("doc"), _artifact(*pages))
    fitted = fit_quotable_evidence(records, question="tính chất đơn điệu hàm số")
    assert len(fitted) == len(records)
    enums = source_quote_enums(fitted)
    assert set(enums) == {item["id"] for item in fitted}


def test_record_term_stats_cache_hit_matches_uncached_ranking():
    from app.modules.tutor.canonical_fallback import _record_term_stats

    doc_math = parse_canonical_records(
        _grant("math"),
        _artifact(
            [
                {
                    "type": "Text",
                    "text": "Phương trình vi phân tuyến tính cấp hai có dạng y'' + p(x)y' + q(x)y = 0.",
                }
            ],
            [{"type": "Text", "text": "Nghiệm tổng quát phụ thuộc vào hai hằng số C1 và C2."}],
        ),
    )
    doc_bio = parse_canonical_records(
        _grant("bio"),
        _artifact(
            [
                {
                    "type": "Text",
                    "text": "Quá trình quang hợp diễn ra trong lục lạp của tế bào thực vật.",
                }
            ]
        ),
    )
    _record_term_stats.cache_clear()
    first = rank_canonical_scope(
        [doc_math, doc_bio], "phương trình vi phân tuyến tính cấp hai", limit=3
    )
    misses_after_first = _record_term_stats.cache_info().misses
    assert misses_after_first >= 3

    second = rank_canonical_scope(
        [doc_math, doc_bio], "phương trình vi phân tuyến tính cấp hai", limit=3
    )
    info = _record_term_stats.cache_info()
    assert info.hits >= 3
    assert info.misses == misses_after_first
    assert [r["text"] for r in second] == [r["text"] for r in first]


def test_fallback_citations_match_document_locate_across_pages():
    from rag.generation.contracts.citations import quote_enums, resolve
    from rag.generation.contracts.evidence import evidence_items
    from rag.indexing.canonical_text import canonical_to_markdown, locate_spans_in_canonical

    target = "Hiện tượng khúc xạ ánh sáng xảy ra tại mặt phân cách."
    artifact = _artifact(
        [
            {"type": "SectionHeader", "text": "Cơ học"},
            {
                "type": "Text",
                "text": "Chuyển động cơ học là sự thay đổi vị trí của vật theo thời gian.",
            },
        ],
        [
            {"type": "SectionHeader", "text": "Quang học"},
            {"type": "Text", "text": target},
        ],
    )
    records = parse_canonical_records(_grant("phy"), artifact, document_name="Vật lí 11")
    full_text, _ = canonical_to_markdown(artifact)
    p2_rec = next(r for r in records if r["page"] == 2)
    span0 = p2_rec["source_spans"][0]
    assert full_text[span0["source_start"] : span0["source_end"]] == p2_rec["text"]

    ev = evidence_items([p2_rec])
    enums = quote_enums(ev)
    quote = next(q for q in enums["S1"] if target in q)
    resolved = resolve([{"id": "S1", "quote": quote}], ev, enums)
    spans = [(s["start"], s["end"]) for s in resolved[0]["source_spans"]]
    assert locate_spans_in_canonical(artifact, spans) == {
        "page": 2,
        "section": "Quang học",
    }


def test_ensure_canonical_cache_retains_all_65_grants_past_lru_eviction(sqlite_db, monkeypatch):
    import asyncio
    from threading import Event
    from types import SimpleNamespace

    from rag.generation.pipeline import TaskResult
    from rag.generation.policy.config import TutorConfig

    from app.config import Settings
    from app.integrations.document_client import GrantSnapshot
    from app.modules.tutor import generation
    from app.modules.tutor.canonical_fallback import ensure_canonical_cache
    from app.modules.tutor.models import TutorMode
    from app.runtime.rag_runtime import RagRuntime

    runtime = RagRuntime(
        Settings(core_service_key="k", document_mode="disabled", learning_mode="disabled")
    )
    grants = tuple(_grant(f"src-{i:02d}") for i in range(RagRuntime.MAX_CACHED_CANONICAL + 1))
    assert len(grants) == 65
    snapshot = GrantSnapshot(class_id=uuid4(), school_id=uuid4(), grants=grants)
    unique_answer = "Định luật bảo toàn động lượng hệ cô lập luôn được bảo toàn."

    class _Port:
        async def canonical_artifact(self, grant: ActiveGrant, _corr: str) -> dict:
            text = (
                unique_answer
                if grant.source_id == "src-00"
                else f"Tài liệu phụ trợ số {grant.source_id} về nội dung hoàn toàn khác biệt."
            )
            return _artifact([{"type": "Text", "text": text}])

        def document_name(self, version_id):
            return f"Doc {version_id}"

    async def load():
        try:
            return await ensure_canonical_cache(sqlite_db, runtime, _Port(), snapshot, "corr-65")
        finally:
            await runtime.close()

    turn_records = asyncio.run(load())
    assert len(turn_records) == 65
    # Grant #0 was evicted from runtime's 64-entry LRU cache, yet remains in turn_records!
    assert not runtime.has_canonical_records(grants[0].document_version_id)
    assert grants[0].document_version_id in turn_records

    def fake_run(spec, _task_input, evidence, **_kwargs):
        assert spec.name == "qa.quick"
        match = next(item for item in evidence if unique_answer in item["text"])
        return TaskResult(
            spec.name,
            spec.version,
            ok=True,
            value={
                "status": "answered",
                "claims": [
                    {
                        "text": unique_answer,
                        "basis": "source",
                        "evidence": [
                            {
                                "id": match["id"],
                                "source_id": match["record"]["source_id"],
                                "quote": unique_answer,
                                "source_spans": [
                                    {"start": 0, "end": len(unique_answer), "page": 1}
                                ],
                            }
                        ],
                    }
                ],
                "missing_parts": [],
            },
        )

    monkeypatch.setattr(runtime, "pipeline", lambda: SimpleNamespace(run=fake_run))
    monkeypatch.setattr(generation, "active_corpora", lambda *_args: iter(()))
    turn = generation.generate_turn(
        "Định luật bảo toàn động lượng hệ cô lập phát biểu thế nào?",
        TutorMode.QUICK_QA,
        None,
        snapshot,
        Event(),
        runtime=runtime,
        database=sqlite_db,
        config=TutorConfig(),
        grade=10,
        operation="ASK",
        canonical_records=turn_records,
    )
    assert turn.rendered["status"] == "answered"
    assert unique_answer in turn.rendered["claims"][0]["text"]


def test_records_carry_renderable_figures_of_their_page_as_references():
    grant = _grant("doc")
    text = "Hình 2 mô tả sơ đồ mạch điện gồm pin, công tắc và bóng đèn mắc nối tiếp nhau."
    artifact = _artifact(
        [
            {"block_id": "t1", "type": "Text", "text": text},
            {"block_id": "f1", "type": "Picture", "bbox": [100, 100, 400, 300], "caption": "Hình 2"},
            {"block_id": "icon", "type": "Picture", "bbox": [0, 0, 12, 12]},
            {"block_id": "gone", "type": "Diagram", "bbox": [0, 0, 300, 300], "excluded": True},
        ],
        [{"block_id": "t2", "type": "Text", "text": "Trang sau không có hình nào cả, chỉ có chữ."}],
    )
    records = parse_canonical_records(grant, artifact)
    first = next(r for r in records if "Hình 2" in r["text"])
    anchors = first["figures"][0].pop("anchors")
    assert first["figures"] == [
        {
            "document_id": str(grant.document_id),
            "document_version_id": str(grant.document_version_id),
            "block_id": "f1",
            "page": 1,
            "caption": "Hình 2",
            "description": "",
            "paged": True,
        }
    ]
    # The printed caption is projected under the figure's block: that span anchors it.
    source = first["source_spans"][0]
    assert anchors and all(source["source_start"] <= a < b <= source["source_end"] for a, b in anchors)
    assert all("figures" not in r for r in records if "Trang sau" in r["text"])
