import json

import pytest

from services.rag.pipeline import (
    RagPipeline, _compact_multihop_context, _merge_multihop_retrieval,
    vietnamese_education_config,
)
from services.rag.generation.rag_answer import (
    answer_version, is_boolean_query, reasoned_synthesis_schema, validate_reasoned_synthesis,
)
from services.rag.generation.reasoning_ops import (
    is_explicit_age_comparison,
    localize_boolean_answer,
    solve_explicit_age_comparison,
    solve_explicit_alias_list,
    solve_bilingual_award_alias,
    solve_source_bound_multifact,
)
from services.rag.retrieval.multihop import (
    CallableMultiHopPlanner,
    GeneratorMultiHopPlanner,
    MultiHopDecision,
    _clean_planner_query,
    _compound_query_segments,
    _planner_query_is_usable,
    _status_facet_probe,
    should_plan,
    should_synthesize,
)
from services.rag.retrieval.retrieval import RetrievalConfig, TextRetriever
import services.rag.retrieval.retrieval as retrieval_module
from services.rag.search.retrieval_plan import SearchRequest


class Counter:
    identity = {"unit": "tokens", "name": "test-counter", "version": "1"}

    def count(self, text):
        return len(text.split())


def _item(child_id, text):
    return {
        "id": child_id,
        "source_id": child_id,
        "section_path": ["test"],
        "text": text,
        "source_spans": [{"start": 0, "end": len(text), "source_start": 0, "source_end": len(text)}],
    }


class Retriever:
    counter = Counter()
    identity = {"version": "test-retriever"}
    children = {"child-1": {}, "child-2": {}}

    def __init__(self):
        self.queries = []

    def retrieve(self, request, *, authorize):
        authorize()
        self.queries.append(request.query)
        if request.query.startswith("Clark Gable"):
            item = _item("child-2", "Clark Gable nổi tiếng với vai Rhett Butler.")
        else:
            item = _item("child-1", "Clark Gable là chồng của Carole Lombard.")
        return {
            "status": "retrieved_unverified",
            "ranked_child_ids": [item["id"]],
            "context": {"items": [item], "skipped_budget_child_ids": [], "context": item["text"]},
            "flags": [],
            "trace": {"total_ms": 1.0, "query_embeddings_computed": 1, "passes": []},
        }


class Generator:
    counter = Counter()
    identity = {"version": "test-generator"}
    context_tokens = 4096
    max_new_tokens = 128

    def count_messages(self, messages):
        return sum(self.counter.count(message["content"]) for message in messages)
    def generate(self, messages, schema):
        payload = json.loads(messages[1]["content"])
        evidence_id = payload["evidence"][0]["id"]
        if "facts" in schema.get("properties", {}):
            quote = payload["evidence"][0]["text"][:160]
            return {"finish_reason": "stop", "text": json.dumps({
                "status": "answered",
                "facts": [{"subject": "evidence", "subject_type": "entity",
                           "relation": "supports", "object": "A supported answer",
                           "object_type": "fact", "quote": quote,
                           "quote_source_id": evidence_id, "evidence": [{"id": evidence_id}],
                           "depends_on": None}],
                "answer_fact_indices": [0],
                "operation": "extract", "answer": "A supported answer",
                "evidence": [{"id": evidence_id}],
            }, ensure_ascii=False)}
        return {"finish_reason": "stop", "text": json.dumps({
            "status": "answered",
            "claims": [{"text": "Rhett Butler", "evidence": [{"id": evidence_id}]}],
        }, ensure_ascii=False)}


class StructuredSynthesisGenerator(Generator):
    def __init__(self, *, answer="Rhett Butler", enough=True):
        self.calls = []
        self.answer = answer
        self.enough = enough

    def generate(self, messages, schema):
        payload = json.loads(messages[1]["content"])
        self.calls.append((messages, schema, payload))
        ids = [item["id"] for item in payload["evidence"]]
        if not self.enough:
            return {"finish_reason": "stop", "text": json.dumps({
                "status": "insufficient_evidence", "facts": [], "answer_fact_indices": [], "operation": "",
                "answer": "", "evidence": [],
            })}
        facts = [
            {"subject": "Carole Lombard", "subject_type": "person", "relation": "husband",
             "object": "Clark Gable", "object_type": "person",
             "quote": "Clark Gable là chồng của Carole Lombard.", "quote_source_id": ids[0],
             "evidence": [{"id": ids[0]}], "depends_on": None},
            {"subject": "Clark Gable", "subject_type": "person", "relation": "famous role",
             "object": "Rhett Butler", "object_type": "character",
             "quote": "Clark Gable nổi tiếng với vai Rhett Butler.", "quote_source_id": ids[-1],
             "evidence": [{"id": ids[-1]}], "depends_on": 0},
        ]
        return {"finish_reason": "stop", "text": json.dumps({
            "status": "answered", "facts": facts, "answer_fact_indices": [1],
            "operation": "bridge_relation",
            "answer": self.answer, "evidence": [{"id": ids[-1]}],
        }, ensure_ascii=False)}


class RepairingStructuredSynthesisGenerator(StructuredSynthesisGenerator):
    def __init__(self):
        super().__init__()
        self.attempts = 0

    def generate(self, messages, schema):
        self.attempts += 1
        if self.attempts == 1:
            self.calls.append((messages, schema, {}))
            return {"finish_reason": "stop", "text": json.dumps({"status": "answered"})}
        return super().generate(messages, schema)


class RecordingGenerator(Generator):
    def __init__(self):
        self.payloads = []

    def generate(self, messages, schema):
        self.payloads.append(json.loads(messages[1]["content"]))
        return super().generate(messages, schema)


class SchemaRecordingGenerator(Generator):
    def __init__(self):
        self.schemas = []
        self.messages = []

    def generate(self, messages, schema):
        self.schemas.append(schema)
        self.messages.append(messages)
        return super().generate(messages, schema)


class PlannerGenerator:
    identity = {"version": "test-planner-generator"}

    def __init__(self):
        self.calls = []

    def generate(self, messages, _schema):
        self.calls.append(messages)
        return {"finish_reason": "stop", "text": json.dumps({
            "queries": ["A là gì?", "B là gì?"], "continue_planning": False,
        }, ensure_ascii=False)}


class FollowUpPlannerGenerator(PlannerGenerator):
    def generate(self, messages, _schema):
        self.calls.append(messages)
        return {"finish_reason": "stop", "text": json.dumps({
            "queries": ["Clark Gable nổi tiếng với vai nào?", "q đã chạy"],
            "continue_planning": False,
        }, ensure_ascii=False)}


def test_generator_planner_is_gated_and_validates_bounded_json():
    generator = PlannerGenerator()
    planner = GeneratorMultiHopPlanner(generator)

    assert planner.plan(SearchRequest("được biết đến với vai nào?")) == MultiHopDecision()
    decision = planner.plan(SearchRequest("So sánh A và B"))

    assert decision == MultiHopDecision()
    assert len(generator.calls) == 0


def test_compound_query_segment_fallback_keeps_three_interrogative_clauses():
    segments = _compound_query_segments(
        "cpu duoc danh gia toc do bang don vi nao, ram co giu du lieu sau tat may khong, "
        "va khi nao cong hai bit phat sinh so nho?"
    )
    assert segments == (
        "cpu duoc danh gia toc do bang don vi nao",
        "ram co giu du lieu sau tat may khong",
        "khi nao cong hai bit phat sinh so nho",
    )
    assert _compound_query_segments(
        "After the Minh Mang reform, how many provinces and phu were there, "
        "and how did Tong doc and Tuan phu share responsibility?"
    ) == ()


def test_status_facet_probe_keeps_first_facet_and_entity_tail():
    assert _status_facet_probe(
        "Tình trạng phân quyền và ruộng đất đầu triều Nguyễn đặt ra những yêu cầu cấp bách nào cho cải cách?"
    ) == "phân quyền đầu triều Nguyễn như thế nào"
    assert _status_facet_probe(
        "tinh trang phan quyen va ruong dat dau trieu nguyen dat ra nhung yeu cau cap bach nao cho cai cach?"
    ) == "phan quyen dau trieu nguyen nhu the nao"
    assert _status_facet_probe(
        "Nội các và Cơ mật viện thời Minh Mạng được lập năm nào, mỗi cơ quan đảm nhận vai trò gì?"
    ) is None


def test_planner_query_sanity_removes_generation_noise_and_fragments():
    assert _clean_planner_query("• Trạng trạng phân quyền đầu triều Nguyễn?") == (
        "Trạng phân quyền đầu triều Nguyễn?"
    )
    assert not _planner_query_is_usable(
        "phu were there", ("After the Minh Mang reform, how many provinces and phu were there?",)
    )
    assert _planner_query_is_usable(
        "how many provinces", ("After the Minh Mang reform, how many provinces and phu were there?",)
    )


def test_generator_planner_accepts_complete_json_with_length_finish_reason():
    class LengthPlannerGenerator(PlannerGenerator):
        def generate(self, messages, schema):
            self.calls.append(messages)
            return {"finish_reason": "length", "text": json.dumps({
                "queries": ["Who was Carole Lombard's husband?"],
                "continue_planning": True,
            }, ensure_ascii=False) + " " * 20}

    planner = GeneratorMultiHopPlanner(LengthPlannerGenerator())
    decision = planner.plan(SearchRequest("Chồng của Carole Lombard nổi tiếng với vai nào?"))

    assert decision == MultiHopDecision(
        mode="decompose", queries=("Who was Carole Lombard's husband?",), requires_synthesis=True,
        continue_planning=True,
    )


def test_generator_planner_appends_status_facet_probe_to_model_plan():
    class StatusPlannerGenerator(PlannerGenerator):
        def generate(self, messages, schema):
            self.calls.append(messages)
            return {"finish_reason": "stop", "text": json.dumps({
                "queries": [
                    "tinh trang phan quyen va ruong dat dau trieu Nguyen nhu the nao",
                    "cai cach ruong dat dau trieu Nguyen dat ra yeu cau cap bach nao",
                ],
                "continue_planning": False,
            }, ensure_ascii=False)}

    generator = StatusPlannerGenerator()
    decision = GeneratorMultiHopPlanner(generator).plan(SearchRequest(
        "tinh trang phan quyen va ruong dat dau trieu nguyen dat ra nhung yeu cau cap bach nao cho cai cach?"
    ))
    assert decision == MultiHopDecision(
        mode="decompose",
        queries=(
            "tinh trang phan quyen va ruong dat dau trieu Nguyen nhu the nao",
            "cai cach ruong dat dau trieu Nguyen dat ra yeu cau cap bach nao",
            "phan quyen dau trieu nguyen nhu the nao",
        ),
        requires_synthesis=True,
    )
    assert len(generator.calls) == 1


def test_generator_planner_uses_first_pass_evidence_for_one_follow_up():
    generator = FollowUpPlannerGenerator()
    planner = GeneratorMultiHopPlanner(generator)
    decision = planner.plan_follow_up(
        SearchRequest("Chồng của Carole Lombard nổi tiếng với vai nào?"),
        [{"id": "S1", "text": "Clark Gable là chồng của Carole Lombard."}],
        prior_queries=("Chồng của Carole Lombard nổi tiếng với vai nào?", "q đã chạy"),
    )

    assert decision == MultiHopDecision(
        mode="decompose", queries=("Clark Gable nổi tiếng với vai nào?",),
        requires_synthesis=True,
    )
    payload = json.loads(generator.calls[0][1]["content"])
    assert payload["evidence"][0]["id"] == "S1"
    assert "q đã chạy" in payload["executed_queries"]


def test_generator_planner_drops_unanchored_subqueries():
    class UnanchoredPlannerGenerator(PlannerGenerator):
        def generate(self, messages, _schema):
            self.calls.append(messages)
            return {"finish_reason": "stop", "text": json.dumps({
                "queries": ["What role is Clark Gable best known for?"],
                "continue_planning": True,
            }, ensure_ascii=False)}

    generator = UnanchoredPlannerGenerator()
    planner = GeneratorMultiHopPlanner(generator)
    decision = planner.plan(SearchRequest(
        "Mark Hughes đã làm huấn luyện viên của câu lạc bộ nào vô địch bóng đá Anh 7 lần?"
    ))

    assert len(generator.calls) == 1
    assert decision.mode == "direct"
    assert decision.queries == ()
    assert decision.requires_synthesis is True
    assert decision.continue_planning is False


def test_generator_follow_up_drops_entities_absent_from_question_and_evidence():
    class UnanchoredFollowUpGenerator(PlannerGenerator):
        def generate(self, messages, _schema):
            self.calls.append(messages)
            return {"finish_reason": "stop", "text": json.dumps({
                "queries": ["What role is Clark Gable best known for?"],
                "continue_planning": True,
            }, ensure_ascii=False)}

    generator = UnanchoredFollowUpGenerator()
    planner = GeneratorMultiHopPlanner(generator)
    decision = planner.plan_follow_up(
        SearchRequest("Đội bóng nào Danny Drinkwater từng thi đấu còn được biết đến là The Foxes?"),
        [{"id": "S1", "text": "Danny Drinkwater thi đấu cho Leicester City, The Foxes."}],
    )

    assert len(generator.calls) == 1
    assert decision == MultiHopDecision()


def test_planner_gate_uses_follow_up_markers_even_with_context():
    assert not should_plan("Bảo hiểm ngân hàng có ưu điểm gì?", "ngân hàng")
    assert not should_plan("Where is the stored energy?")
    assert not should_synthesize("Where is the stored energy?")
    # Multi-fact questions must enter the bounded planner even when the
    # wording is accentless or mixes Vietnamese and English punctuation.
    assert should_plan(
        "Tình trạng phân quyền và ruộng đất đầu triều Nguyễn đặt ra những yêu cầu cấp bách nào cho cải cách?"
    )
    assert should_plan(
        "tinh trang phan quyen va ruong dat dau trieu nguyen dat ra nhung yeu cau cap bach nao cho cai cach?"
    )
    assert should_plan(
        "CPU được đánh giá tốc độ bằng đơn vị nào, RAM có giữ dữ liệu sau tắt máy không, và khi nào cộng hai bit phát sinh số nhớ?"
    )
    assert should_synthesize(
        "CPU được đánh giá tốc độ bằng đơn vị nào, RAM có giữ dữ liệu sau tắt máy không, và khi nào cộng hai bit phát sinh số nhớ?"
    )
    assert should_plan("Đó là loại bảo hiểm gì?", "bảo hiểm")
    assert should_plan("Còn các viện dưỡng lão thì sao?", "Trung Quốc")
    assert should_plan("Chồng của Carole Lombard nổi tiếng với vai nào?")
    assert should_plan("Người có con trai là Hugues Capet chào đời tại đâu?")
    assert should_plan("Mark Hughes đã làm huấn luyện viên của câu lạc bộ nào vô địch bóng đá Anh 7 lần?")
    assert should_plan("Thành phố nơi ban nhạc The Chicks sáng lập lớn thứ mấy tại Hoa Kỳ?")
    assert should_plan(
        "What government position was held by the woman who portrayed Corliss Archer in Kiss and Tell?"
    )
    assert not should_plan("Were Scott Derrickson and Ed Wood of the same nationality?")
    assert not should_plan("Who is older, Annie Morton or Terry Richardson?")
    assert not should_plan(
        "Who was known by his stage name Aladin and helped organizations improve their performance as a consultant?"
    )
    assert should_plan("Who wrote the book and who directed its film adaptation?")
    assert should_plan("Does the CPU store data and does RAM lose data after shutdown?")
    assert should_synthesize("Were Scott Derrickson and Ed Wood of the same nationality?")
    assert should_synthesize("Who is older, Annie Morton or Terry Richardson?")
    compound_boolean = (
        "Thành phố mà James S. Sherman đại diện từ năm 1887 thường được gọi là New York phải không?"
    )
    assert should_plan(compound_boolean)
    assert should_synthesize(compound_boolean)
    accentless_boolean = (
        "Thanh pho ma James S. Sherman dai dien tu nam 1887 thuong duoc goi la New York phai khong?"
    )
    assert should_plan(accentless_boolean)
    assert should_synthesize(accentless_boolean)
    compound_team_boolean = (
        "Đội tuyển thành công nhất European Champion Clubs' Cup cũng từng giành được "
        "bảy chức vô địch thế giới cấp đội bóng phải không?"
    )
    assert should_plan(compound_team_boolean)
    assert should_synthesize(compound_team_boolean)
    indirect_city = (
        'The director of the romantic comedy "Big Stone Gap" is based in what New York city?'
    )
    assert should_plan(indirect_city)
    assert should_synthesize(indirect_city)
    nested_entity = (
        "What is the name of the fight song of the university whose main campus is in Lawrence, "
        "Kansas and whose branch campuses are in the Kansas City metropolitan area?"
    )
    assert should_plan(nested_entity)
    assert should_synthesize(nested_entity)
    ordinal_work_question = "Album có bài hát Pennyroyal Tea là album phòng thu thứ mấy của Nirvana?"
    assert not should_plan(ordinal_work_question)
    assert should_synthesize(ordinal_work_question)
    former_names = "Hồ Hoàn Kiếm trước đây còn được gọi là gì?"
    assert not should_plan(former_names)
    assert should_synthesize(former_names)
    assert not should_plan("Tài liệu có cho phép tác giả trước đó giữ lại tên gọi không?")
    assert should_synthesize(
        "Giải thưởng nào Roger D. Kornberg nhận được có tên tiếng Anh là Eli Lilly Award?"
    )
    assert should_synthesize("Đội bóng Luke Shaw đang thi đấu có biệt danh gì?")
    assert not should_plan("Đội bóng Luke Shaw đang thi đấu có biệt danh gì?")
    assert should_synthesize("Luke Shaw chơi cho câu lạc bộ nào và câu lạc bộ đó có biệt danh gì?")
    assert should_synthesize("Tác phẩm giúp Tom Hanks giành Oscar tổng cộng nhận được bao nhiêu giải Oscar?")
    assert should_synthesize(
        "MOSFET đa cổng cho phép mở rộng quy mô dưới độ dài cổng bao nhiêu và bắt đầu với cái gì?"
    )
    assert should_synthesize("Còn các viện dưỡng lão cho các xã ở Trung Quốc năm 1965 thì sao?")
    assert should_synthesize("Đây là tiền đề khách quan nào?")
    assert not should_synthesize("Tiền đề khách quan để làm gì?")
    assert not should_plan("Tác phẩm giúp Tom Hanks giành Oscar tổng cộng nhận được bao nhiêu giải Oscar?")


def test_synthesis_router_requires_composition_not_explanatory_wording_alone():
    assert should_synthesize("Chồng của Carole Lombard nổi tiếng với vai nào?")
    assert should_synthesize("Người có con trai là Hugues Capet chào đời tại đâu?")
    assert should_synthesize("Are Scott Derrickson and Ed Wood of the same nationality?")
    assert should_synthesize("Who is older, Annie Morton or Terry Richardson?")
    assert should_synthesize(
        "Mark Hughes đã làm huấn luyện viên của câu lạc bộ nào vô địch bóng đá Anh 7 lần?"
    )

    assert not should_synthesize("Loại chè có nguồn gốc từ Trung Quốc là?")
    assert not should_synthesize("Vì sao các phần mềm hệ thống nhúng được kiểm thử cẩn thận hơn?")
    assert not should_synthesize("Sau khi lên ngôi vua, Bruce đã có những động thái gì?")
    assert not should_synthesize("Eleanor đã bị tác động như thế nào sau sự ra đi của vua Edward?")


def test_pipeline_drops_unrelated_context_from_retrieval_prompt():
    retriever = Retriever()
    class ReasoningAwareRecordingGenerator(RecordingGenerator):
        def generate(self, messages, schema):
            if "facts" in schema.get("properties", {}):
                payload = json.loads(messages[1]["content"])
                self.payloads.append(payload)
                source_id = payload["evidence"][0]["id"]
                quote = payload["evidence"][0]["text"][:160]
                return {"finish_reason": "stop", "text": json.dumps({
                    "status": "answered",
                    "facts": [{"subject": "evidence", "subject_type": "entity",
                               "relation": "supports", "object": "A supported answer",
                               "object_type": "fact", "quote": quote,
                               "quote_source_id": source_id, "evidence": [{"id": source_id}],
                               "depends_on": None}],
                    "answer_fact_indices": [0],
                    "operation": "cause", "answer": "A supported answer",
                    "evidence": [{"id": source_id}],
                })}
            return super().generate(messages, schema)

    generator = ReasoningAwareRecordingGenerator()
    pipeline = RagPipeline(retriever, generator=generator)

    result = pipeline.answer(
        SearchRequest(
            "Tại sao kế hoạch tập trung được thực hiện ở châu Âu?",
            context_hint="Một dịch vụ công do nhà trường cung cấp.",
        ),
        authorize=lambda: {"child-1", "child-2"},
    )

    assert result["status"] == "answered", (result.get("trace"), result)
    assert generator.payloads[-1]["context_hint"] == ""

    pipeline.answer(
        SearchRequest("Đó là loại bảo hiểm gì?", context_hint="hợp đồng bảo hiểm cá nhân"),
        authorize=lambda: {"child-1", "child-2"},
    )
    assert generator.payloads[-1]["context_hint"] == "hợp đồng bảo hiểm cá nhân"


def test_context_overlap_does_not_use_single_generic_term():
    from services.rag.search.retrieval_plan import should_use_context_hint

    assert should_use_context_hint("Bài viết chính về cái gì?", "nghiên cứu trí tuệ nhân tạo")
    assert should_use_context_hint("Khả năng máy móc của một sản phẩm là gì?", "thiết bị IoT")
    assert should_use_context_hint("Những con số cho thấy điều gì?", "số liệu về ung thư")
    assert not should_use_context_hint(
        "MOSFET đa cổng bắt đầu với cái gì?", "được gọi là biến dạng nóng"
    )
    assert not should_use_context_hint(
        "Gần đây, hai chip năng lượng thấp được giới thiệu là gì?",
        "Bởi vì họ không mở chuyên ngành IoT",
    )
    assert not should_use_context_hint(
        "Ngoại trừ dùng thuốc, điều trị còn bao gồm gì?",
        "Bởi vì họ không mở chuyên ngành IoT",
    )
    assert not should_use_context_hint(
        "Mỹ chính thức công bố gì vào tháng 7/2020?", "dịch vụ công do nhà trường cung cấp"
    )


def test_pipeline_runs_planner_queries_and_merges_evidence():
    retriever = Retriever()
    planner = CallableMultiHopPlanner(
        lambda _request: MultiHopDecision(
            mode="decompose", queries=("Clark Gable nổi tiếng với vai nào?",)
        ),
        identity={"version": "test-planner"},
    )
    pipeline = RagPipeline(retriever, generator=Generator(),
                           multihop_planner=planner)

    result = pipeline.answer(
        SearchRequest("Phim nào gắn với Carole Lombard?"),
        authorize=lambda: {"child-1", "child-2"},
    )

    assert retriever.queries == [
        "Phim nào gắn với Carole Lombard?",
        "Clark Gable nổi tiếng với vai nào?",
    ]
    assert result["status"] == "answered"
    assert result["trace"]["multi_hop"]["hops"] == 2
    assert {item["record"]["source_id"] for item in result["evidence"]} == {"child-1", "child-2"}


def test_multihop_merge_interleaves_independent_facet_evidence():
    def result(items):
        return {
            "status": "retrieved_unverified",
            "ranked_child_ids": [item["id"] for item in items],
            "context": {"items": items, "skipped_budget_child_ids": [], "context": ""},
            "flags": [],
            "trace": {"total_ms": 1.0, "query_embeddings_computed": 1, "passes": []},
        }

    first = [_item("a1", "first top"), _item("a2", "first second")]
    second = [_item("b1", "second top"), _item("b2", "second second")]
    merged = _merge_multihop_retrieval(
        [result(first), result(second)], counter=Counter(), decision=MultiHopDecision(
            mode="decompose", queries=("first",), requires_synthesis=True
        )
    )
    assert [item["id"] for item in merged["context"]["items"]] == ["a1", "b1", "a2", "b2"]


def test_multihop_merge_deduplicates_identical_text_across_sources():
    def result(items):
        return {
            "status": "retrieved_unverified",
            "ranked_child_ids": [item["id"] for item in items],
            "context": {"items": items, "skipped_budget_child_ids": [], "context": ""},
            "flags": [],
            "trace": {"total_ms": 1.0, "query_embeddings_computed": 1, "passes": []},
        }

    first = _item("source-a", "Same authorized evidence.")
    duplicate = _item("source-b", "Same authorized evidence.")
    final = _item("source-c", "Final answer evidence.")
    merged = _merge_multihop_retrieval(
        [result([first]), result([duplicate, final])], counter=Counter(),
        decision=MultiHopDecision(mode="decompose", queries=("final",), requires_synthesis=True),
    )
    assert [item["id"] for item in merged["context"]["items"]] == ["source-a", "source-c"]


def test_multihop_context_compaction_keeps_one_relevant_item_per_arm():
    context = {
        "items": [
            _item("original", "unrelated context"),
            _item("alpha", "alpha evidence"),
            _item("noise", "unrelated noise"),
            _item("beta", "beta evidence"),
        ],
        "context": "",
        "budget_count": 0,
    }
    compacted = _compact_multihop_context(
        context,
        counter=Counter(),
        decision=MultiHopDecision(
            mode="decompose", queries=("alpha", "beta"), requires_synthesis=True,
        ),
        max_items_per_query=1,
    )
    assert [item["id"] for item in compacted["items"]] == ["original", "alpha", "beta"]
    assert compacted["multi_hop_compaction"]["before_items"] == 4


def test_multihop_context_compaction_reserves_follow_up_evidence():
    context = {
        "items": [
            _item("original", "unrelated context"),
            _item("alpha", "alpha evidence"),
            _item("noise", "unrelated noise"),
            _item("gamma", "gamma final answer evidence"),
        ],
        "context": "",
        "budget_count": 0,
    }
    compacted = _compact_multihop_context(
        context,
        counter=Counter(),
        decision=MultiHopDecision(
            mode="decompose", queries=("alpha",), requires_synthesis=True,
        ),
        queries=("alpha", "gamma"),
        max_items_per_query=1,
    )
    assert [item["id"] for item in compacted["items"]] == ["original", "alpha", "gamma"]


def test_baseline_direct_query_keeps_the_direct_answer_contract():
    retriever = Retriever()
    generator = SchemaRecordingGenerator()
    pipeline = RagPipeline(retriever, generator=generator)

    result = pipeline.answer(
        SearchRequest("Clark Gable nổi tiếng với vai nào?"),
        authorize=lambda: {"child-1", "child-2"},
    )

    assert result["status"] == "answered"
    assert result["trace"]["answer_strategy"] == "generator:direct_answer"
    assert "facts" not in generator.schemas[0]["properties"]
    assert generator.schemas[0]["properties"]["claims"]["maxItems"] == 1
    assert "shortest complete direct answer" in generator.messages[0][0]["content"]
    assert result["trace"]["effective_answer_version"] == answer_version("direct_answer")


def test_baseline_multihop_query_still_uses_structured_synthesis():
    retriever = Retriever()
    planner = CallableMultiHopPlanner(
        lambda _request: MultiHopDecision(
            mode="decompose", queries=("Clark Gable nổi tiếng với vai nào?",),
            requires_synthesis=True,
        ),
        identity={"version": "test-baseline-synthesis-route"},
    )
    generator = StructuredSynthesisGenerator()
    pipeline = RagPipeline(retriever, generator=generator, multihop_planner=planner)

    result = pipeline.answer(
        SearchRequest("Chồng của Carole Lombard nổi tiếng với vai nào?"),
        authorize=lambda: {"child-1", "child-2"},
    )

    assert result["status"] == "answered"
    assert result["answer"] == "Rhett Butler [S2]"
    assert result["trace"]["answer_strategy"] == "generator:structured_synthesis"
    assert "facts" in generator.calls[0][1]["properties"]


def test_planner_abstention_retries_original_evidence_once():
    class OriginalEvidenceRetriever(Retriever):
        children = {
            "child-1": _item("child-1", "Clark Gable là chồng của Carole Lombard."),
            "child-2": _item("child-2", "Clark Gable nổi tiếng với vai Rhett Butler."),
            "child-3": _item("child-3", "Nội dung không liên quan."),
        }

        def retrieve(self, request, *, authorize):
            authorize()
            if request.query.startswith("Clark Gable"):
                items = [_item("child-3", "Nội dung không liên quan.")]
                ranked = [item["id"] for item in items]
            else:
                items = [_item("child-1", "Clark Gable là chồng của Carole Lombard.")]
                ranked = ["child-1", "child-2"]
            return {
                "status": "retrieved_unverified",
                "ranked_child_ids": ranked,
                "context": {"items": items, "skipped_budget_child_ids": [], "context": ""},
                "flags": [],
                "trace": {"total_ms": 1.0, "query_embeddings_computed": 1, "passes": []},
            }

    class AbstainThenAnswerGenerator(StructuredSynthesisGenerator):
        def __init__(self):
            super().__init__()
            self.attempts = 0

        def generate(self, messages, schema):
            self.attempts += 1
            if self.attempts == 1:
                return {"finish_reason": "stop", "text": json.dumps({
                    "status": "insufficient_evidence", "facts": [], "answer_fact_indices": [],
                    "operation": "", "answer": "", "evidence": [],
                })}
            return super().generate(messages, schema)

    planner = CallableMultiHopPlanner(
        lambda _request: MultiHopDecision(
            mode="decompose", queries=("Clark Gable nổi tiếng với vai nào?",),
            requires_synthesis=True,
        ),
        identity={"version": "test-original-evidence-fallback"},
    )
    generator = AbstainThenAnswerGenerator()
    pipeline = RagPipeline(
        OriginalEvidenceRetriever(), generator=generator, multihop_planner=planner,
    )
    result = pipeline.answer(
        SearchRequest("Chồng của Carole Lombard nổi tiếng với vai nào?"),
        authorize=lambda: {"child-1", "child-2", "child-3"},
    )

    assert result["status"] == "answered"
    assert result["answer"] == "Rhett Butler [S2]"
    assert generator.attempts == 2
    assert result["trace"]["answer_strategy"] == "generator:original_evidence_synthesis_fallback"
    assert {item["record"]["source_id"] for item in result["evidence"]} == {"child-1", "child-2"}
    assert result["retrieval"]["trace"]["answer_evidence_fallback"] == "original_query"

    abstaining_generator = StructuredSynthesisGenerator(enough=False)
    abstaining_pipeline = RagPipeline(
        OriginalEvidenceRetriever(), generator=abstaining_generator, multihop_planner=planner,
    )
    abstained = abstaining_pipeline.answer(
        SearchRequest("Chồng của Carole Lombard nổi tiếng với vai nào?"),
        authorize=lambda: {"child-1", "child-2", "child-3"},
    )
    assert abstained["status"] == "insufficient_evidence"
    assert abstained["claims"] == []
    assert len(abstaining_generator.calls) == 2
    assert (abstained["trace"]["answer_strategy_trace"]
            ["original_evidence_fallback_error"] == "insufficient_evidence")

    class FallbackErrorGenerator(StructuredSynthesisGenerator):
        def __init__(self):
            super().__init__()
            self.attempts = 0

        def generate(self, messages, schema):
            self.attempts += 1
            if self.attempts == 1:
                return {"finish_reason": "stop", "text": json.dumps({
                    "status": "insufficient_evidence", "facts": [], "answer_fact_indices": [],
                    "operation": "", "answer": "", "evidence": [],
                })}
            raise ValueError("provider detail must not enter the trace")

    failed_pipeline = RagPipeline(
        OriginalEvidenceRetriever(), generator=FallbackErrorGenerator(), multihop_planner=planner,
    )
    failed = failed_pipeline.answer(
        SearchRequest("Chồng của Carole Lombard nổi tiếng với vai nào?"),
        authorize=lambda: {"child-1", "child-2", "child-3"},
    )
    assert failed["status"] == "insufficient_evidence"
    assert failed["trace"]["answer_strategy_trace"]["original_evidence_fallback_error"] == "ValueError"
    assert "provider detail" not in json.dumps(failed["trace"])


def test_structured_synthesis_retries_once_after_output_validation_error():
    retriever = Retriever()
    planner = CallableMultiHopPlanner(
        lambda _request: MultiHopDecision(
            mode="decompose", queries=("Clark Gable nổi tiếng với vai nào?",),
            requires_synthesis=True,
        ),
        identity={"version": "test-synthesis-repair"},
    )
    generator = RepairingStructuredSynthesisGenerator()
    pipeline = RagPipeline(retriever, generator=generator, multihop_planner=planner)

    result = pipeline.answer(
        SearchRequest("Chồng của Carole Lombard nổi tiếng với vai nào?"),
        authorize=lambda: {"child-1", "child-2"},
    )

    assert result["status"] == "answered"
    assert result["answer"] == "Rhett Butler [S2]"
    assert generator.attempts == 2
    assert result["trace"]["answer_strategy"] == "generator:structured_synthesis_repaired"
    assert result["trace"]["answer_strategy_trace"]["repair_attempted"] is True
    assert "failed deterministic validation" in generator.calls[1][0][0]["content"]


def test_baseline_synthesis_falls_back_to_direct_contract_on_invalid_json():
    class FailingSynthesisGenerator(Generator):
        def generate(self, messages, schema):
            if "facts" in schema.get("properties", {}):
                raise ValueError("invalid_answer_json")
            return super().generate(messages, schema)

    planner = CallableMultiHopPlanner(
        lambda _request: MultiHopDecision(
            mode="decompose", queries=("Clark Gable nổi tiếng với vai nào?",),
            requires_synthesis=True,
        ),
        identity={"version": "test-baseline-synthesis-fallback"},
    )
    pipeline = RagPipeline(
        Retriever(), generator=FailingSynthesisGenerator(), multihop_planner=planner,
    )

    result = pipeline.answer(
        SearchRequest("Chồng của Carole Lombard nổi tiếng với vai nào?"),
        authorize=lambda: {"child-1", "child-2"},
    )

    assert result["status"] == "answered"
    assert result["trace"]["answer_strategy"] == "generator:direct_answer_synthesis_fallback"
    assert result["trace"]["generation_failure"] is None
    assert result["trace"]["answer_fallback"] == "structured_synthesis_fallback_to_direct"


def test_vi_mrc_falls_back_to_source_bound_reader_when_synthesis_validation_fails():
    class FailingSynthesisGenerator(Generator):
        def generate(self, messages, schema):
            if "facts" in schema.get("properties", {}):
                raise ValueError("reasoned_answer_not_bound_to_selected_fact")
            return super().generate(messages, schema)

    class Reader:
        top_passages = 3
        identity = {"reader": "test-fallback-reader"}

        def answer(self, _question, evidence):
            value = "Rhett Butler"
            start = evidence[-1]["text"].index(value)
            return {"status": "answered", "candidate": {
                "source": evidence[-1]["id"], "answer": value,
                "start": start, "end": start + len(value), "null_margin": 8.0,
            }}

    planner = CallableMultiHopPlanner(
        lambda _request: MultiHopDecision(
            mode="decompose", queries=("Clark Gable nổi tiếng với vai nào?",),
            requires_synthesis=True,
        ),
        identity={"version": "test-synthesis-fallback"},
    )
    pipeline = RagPipeline(
        Retriever(), generator=FailingSynthesisGenerator(),
        answer_policy="vi_mrc", mrc_reader=Reader(), multihop_planner=planner,
    )

    result = pipeline.answer(
        SearchRequest("Chồng của Carole Lombard nổi tiếng với vai nào?"),
        authorize=lambda: {"child-1", "child-2"},
    )
    assert result["status"] == "answered"
    assert result["answer"] == "Rhett Butler [S2]"
    assert result["trace"]["answer_strategy"] == "vi_mrc:synthesis_fallback"
    assert result["trace"]["generation_failure"] == \
        "structured_synthesis_fallback_to_mrc"


def test_pipeline_falls_back_to_direct_retrieval_when_planner_fails():
    retriever = Retriever()
    planner = CallableMultiHopPlanner(
        lambda _request: (_ for _ in ()).throw(ValueError("bad plan")),
        identity={"version": "test-planner"},
    )
    pipeline = RagPipeline(retriever, generator=Generator(),
                           multihop_planner=planner)

    result = pipeline.answer(SearchRequest("Một câu hỏi trực tiếp?"),
                             authorize=lambda: {"child-1", "child-2"})

    assert retriever.queries == ["Một câu hỏi trực tiếp?"]
    assert result["trace"]["multi_hop"]["status"] == "planner_failed"


def test_pipeline_uses_rewrite_instead_of_retrieving_the_same_question_twice():
    retriever = Retriever()
    planner = CallableMultiHopPlanner(
        lambda _request: MultiHopDecision(
            mode="rewrite", queries=("Clark Gable nổi tiếng với vai nào?",)
        ),
        identity={"version": "test-planner"},
    )
    pipeline = RagPipeline(retriever, generator=Generator(),
                           multihop_planner=planner)

    result = pipeline.answer(
        SearchRequest("vai nổi tiếng của ông ấy?", context_hint="Carole Lombard"),
        authorize=lambda: {"child-1", "child-2"},
    )

    assert retriever.queries == ["Clark Gable nổi tiếng với vai nào?"]
    assert result["trace"]["multi_hop"]["mode"] == "rewrite"
    assert result["trace"]["multi_hop"]["hops"] == 1


def test_pipeline_runs_one_evidence_follow_up_query():
    retriever = Retriever()
    planner = CallableMultiHopPlanner(
        lambda _request: MultiHopDecision(continue_planning=True),
        follow_up=lambda _request, evidence, prior_queries: MultiHopDecision(
            mode="decompose", queries=("Clark Gable nổi tiếng với vai nào?",),
            continue_planning=False,
        ) if evidence and prior_queries else MultiHopDecision(),
        identity={"version": "test-follow-up-planner"},
    )
    pipeline = RagPipeline(retriever, generator=StructuredSynthesisGenerator(),
                           multihop_planner=planner)

    result = pipeline.answer(
        SearchRequest("Chồng của Carole Lombard nổi tiếng với vai nào?"),
        authorize=lambda: {"child-1", "child-2"},
    )

    assert retriever.queries == [
        "Chồng của Carole Lombard nổi tiếng với vai nào?",
        "Clark Gable nổi tiếng với vai nào?",
    ]
    assert result["trace"]["multi_hop"]["follow_up"] == {
        "status": "complete", "mode": "iterative",
        "queries": ["Clark Gable nổi tiếng với vai nào?"], "hops": 1,
        "rounds": [{"round": 1, "mode": "decompose",
                    "queries": ["Clark Gable nổi tiếng với vai nào?"], "hops": 1,
                    "continue_planning": False}],
        "requires_synthesis": True,
        "stop_reason": "final_query_retrieved",
    }
    assert result["trace"]["multi_hop"]["hops"] == 2


def test_pipeline_runs_sequential_follow_up_rounds_for_four_hops():
    class StagedRetriever(Retriever):
        children = {f"child-{index}": {} for index in range(1, 5)}

        def retrieve(self, request, *, authorize):
            authorize()
            self.queries.append(request.query)
            step = len(self.queries)
            item = _item(f"child-{step}", f"Evidence for {request.query}.")
            return {
                "status": "retrieved_unverified", "ranked_child_ids": [item["id"]],
                "context": {"items": [item], "skipped_budget_child_ids": [],
                            "context": item["text"]},
                "flags": [], "trace": {"total_ms": 1.0,
                    "query_embeddings_computed": 1, "passes": []},
            }

    follow_up_calls = []
    planner = CallableMultiHopPlanner(
        lambda _request: MultiHopDecision(
            mode="decompose", queries=("first hop",), requires_synthesis=True,
            continue_planning=True,
        ),
        follow_up=lambda _request, evidence, prior_queries: (
            follow_up_calls.append((len(evidence), tuple(prior_queries))) or
            MultiHopDecision(
                mode="decompose",
                queries=(("second hop",) if len(follow_up_calls) == 1 else ("third hop",)),
                requires_synthesis=True,
                continue_planning=len(follow_up_calls) == 1,
            )
        ),
        identity={"version": "test-sequential-follow-up"},
    )
    retriever = StagedRetriever()
    pipeline = RagPipeline(retriever, generator=Generator(), multihop_planner=planner)

    result = pipeline.answer(
        SearchRequest("Answer a fact that requires four linked evidence lookups."),
        authorize=lambda: set(retriever.children),
    )

    assert retriever.queries == [
        "Answer a fact that requires four linked evidence lookups.",
        "first hop", "second hop", "third hop",
    ]
    follow_trace = result["trace"]["multi_hop"]["follow_up"]
    assert follow_trace["status"] == "complete"
    assert follow_trace["queries"] == ["second hop", "third hop"]
    assert [round_["continue_planning"] for round_ in follow_trace["rounds"]] == [True, False]
    assert result["trace"]["multi_hop"]["hops"] == 4


def test_pipeline_skips_follow_up_after_direct_non_synthesis_plan():
    retriever = Retriever()
    follow_up_calls = []
    planner = CallableMultiHopPlanner(
        lambda _request: MultiHopDecision(),
        follow_up=lambda *_args, **_kwargs: (
            follow_up_calls.append(True) or MultiHopDecision(
                mode="decompose", queries=("an unrelated follow-up",)
            )
        ),
        identity={"version": "test-direct-plan-no-follow-up"},
    )
    pipeline = RagPipeline(retriever, generator=Generator(), multihop_planner=planner)

    result = pipeline.answer(
        SearchRequest("Bảo hiểm ngân hàng có ưu điểm gì?"),
        authorize=lambda: {"child-1", "child-2"},
    )

    assert result["status"] == "answered"
    assert retriever.queries == ["Bảo hiểm ngân hàng có ưu điểm gì?"]
    assert follow_up_calls == []
    assert result["trace"]["multi_hop"]["follow_up"] == {
        "status": "skipped", "reason": "planner_did_not_request_follow_up",
    }


def test_failed_planner_keeps_query_synthesis_route():
    class FailedPlanner:
        identity = {"version": "test-failed-planner"}

        def plan(self, _request):
            raise ValueError("invalid planner response")

    class Reader:
        identity = {"version": "test-reader"}

        def answer(self, *_args):
            raise AssertionError("a relation-chain question must use generation")

    retriever = Retriever()
    generator = StructuredSynthesisGenerator(enough=False)
    pipeline = RagPipeline(
        retriever,
        generator=generator,
        answer_policy="vi_mrc",
        mrc_reader=Reader(),
        mrc_recovery=False,
        multihop_planner=FailedPlanner(),
    )

    result = pipeline.answer(
        SearchRequest("Chồng của Carole Lombard nổi tiếng với vai nào?"),
        authorize=lambda: {"child-1", "child-2"},
    )

    assert result["status"] == "insufficient_evidence"
    assert result["trace"]["multi_hop"]["status"] == "planner_failed"
    assert result["trace"]["multi_hop"]["requires_synthesis"] is True
    assert result["trace"]["answer_strategy"] == "generator:structured_synthesis"
    assert "Return one atomic fact per required step" in generator.calls[0][0][0]["content"]
    assert result["trace"]["mrc_reader"] is None


@pytest.mark.parametrize(
    ("query", "margin", "expected_reader_calls", "expected_generator_calls", "expected_strategy"),
    [
        ("Trong trường hợp nào việc sửa đổi tài liệu không làm thay đổi tên gọi của nó?",
         22.0, 1, 0, "vi_mrc:direct_extractive_first"),
        ("Trong trường hợp nào việc sửa đổi tài liệu không làm thay đổi tên gọi của nó?",
         4.0, 1, 1, "generator:structured_synthesis"),
        ("Crom có đặc điểm gì đặc biệt so với những nguyên tố khác phải không?",
         22.0, 0, 1, "generator:structured_synthesis"),
        ("Album có bài hát Pennyroyal Tea là album phòng thu thứ mấy của Nirvana?",
         22.0, 0, 1, "generator:structured_synthesis"),
        ("Đội bóng Luke Shaw đang thi đấu có biệt danh gì?",
         22.0, 0, 1, "generator:structured_synthesis"),
    ],
)
def test_vi_mrc_extractive_first_is_limited_to_non_boolean_heuristic_synthesis(
    query, margin, expected_reader_calls, expected_generator_calls, expected_strategy,
):
    text = "Việc giữ nguyên tên chỉ được chấp nhận khi tác giả trước đó cho phép giữ lại tên gọi."
    item = _item("child-1", text)

    class DirectRetriever(Retriever):
        def retrieve(self, request, *, authorize):
            authorize()
            return {"context": {"items": [item], "skipped_budget_child_ids": [],
                                "context": text}, "trace": {}}

    class CountingGenerator(Generator):
        def __init__(self):
            self.calls = 0

        def generate(self, messages, schema):
            self.calls += 1
            response = super().generate(messages, schema)
            payload = json.loads(messages[1]["content"])
            if is_boolean_query(payload.get("question", "")):
                value = json.loads(response["text"])
                value["answer"] = "yes"
                response["text"] = json.dumps(value, ensure_ascii=False)
            return response

    class Reader:
        top_passages = 3
        retry_margin_threshold = 5.0
        identity = {"version": "test-direct-extractive-reader"}

        def __init__(self):
            self.calls = 0

        def answer_adaptive(self, _question, evidence):
            self.calls += 1
            answer = "khi tác giả trước đó cho phép giữ lại tên gọi"
            start = text.index(answer)
            return {"status": "answered", "candidate": {
                "answer": answer, "source": evidence[0]["id"], "start": start,
                "end": start + len(answer), "null_margin": margin,
            }}

    generator = CountingGenerator()
    reader = Reader()
    result = RagPipeline(
        DirectRetriever(), generator=generator, answer_policy="vi_mrc",
        mrc_reader=reader, mrc_recovery=False,
    ).answer(SearchRequest(query), authorize=lambda: {"child-1"})

    assert result["status"] == "answered"
    assert result["trace"]["answer_strategy"] == expected_strategy
    assert reader.calls == expected_reader_calls
    assert generator.calls == expected_generator_calls


def test_reasoned_synthesis_uses_intermediate_entity_and_cites_both_hops():
    retriever = Retriever()
    planner = CallableMultiHopPlanner(
        lambda _request: MultiHopDecision(
            mode="decompose", queries=("Clark Gable nổi tiếng với vai nào?",),
            requires_synthesis=True,
        ),
        identity={"version": "test-reasoned-synthesis-planner"},
    )
    generator = StructuredSynthesisGenerator()

    class Reader:
        identity = {"version": "test-reader"}

        def answer(self, *_args):
            raise AssertionError("multi-hop synthesis must use the generator")

    pipeline = RagPipeline(
        retriever, generator=generator, answer_policy="vi_mrc", mrc_reader=Reader(),
        mrc_recovery=False, multihop_planner=planner,
    )
    result = pipeline.answer(
        SearchRequest("Chồng của Carole Lombard nổi tiếng với vai nào?"),
        authorize=lambda: {"child-1", "child-2"},
    )

    assert result["answer"] == "Rhett Butler [S2]"
    assert result["status"] == "answered"
    assert result["trace"]["answer_strategy"] == "generator:structured_synthesis"
    assert result["trace"]["answer_strategy_trace"]["synthesis"]["operation"] == "bridge_relation"
    assert result["claims"][0]["evidence"][0]["id"] == "S2"
    assert generator.calls[0][1] == reasoned_synthesis_schema(result["evidence"])


def test_reasoned_synthesis_rejects_citations_not_bound_to_supporting_facts():
    from services.rag.generation.rag_answer import validate_reasoned_synthesis

    evidence_text = "A supporting answer fact."
    unrelated_text = "An unrelated source passage."
    evidence = [{"id": "S1", "text": evidence_text,
                "record": {"source_id": "source-1", "source_spans": [{
                    "start": 0, "end": len(evidence_text),
                    "source_start": 0, "source_end": len(evidence_text),
                }]}}, {"id": "S2", "text": unrelated_text,
                "record": {"source_id": "source-2", "source_spans": [{
                    "start": 0, "end": len(unrelated_text),
                    "source_start": 0, "source_end": len(unrelated_text),
                }]}}]
    raw = {"finish_reason": "stop", "text": json.dumps({
        "status": "answered", "facts": [{
            "subject": "A", "subject_type": "entity", "relation": "has",
            "object": "fact", "object_type": "value", "quote": "answer fact",
            "quote_source_id": "S1", "evidence": [{"id": "S1"}], "depends_on": None,
        }], "answer_fact_indices": [0],
        "operation": "compare", "answer": "No",
        "evidence": [{"id": "S1"}, {"id": "S2"}],
    })}

    result, _trace = validate_reasoned_synthesis(raw, evidence)

    assert result["answer"] == "No [S1]"
    assert [cite["id"] for cite in result["claims"][0]["evidence"]] == ["S1"]


def _valid_reasoned_value(*, answer="Rhett Butler", operation="lookup", fact=None):
    evidence_text = "Clark Gable nổi tiếng với vai Rhett Butler."
    item = _item("source-1", evidence_text)
    evidence = [{"id": "S1", "text": evidence_text,
                 "record": {"source_id": item["source_id"], "source_spans": item["source_spans"]}}]
    fact = fact or {
        "subject": "Clark Gable", "subject_type": "person", "relation": "famous role",
        "object": "Rhett Butler", "object_type": "character", "quote": "Rhett Butler",
        "quote_source_id": "S1", "evidence": [{"id": "S1"}], "depends_on": None,
    }
    return evidence, {"finish_reason": "stop", "text": json.dumps({
        "status": "answered", "facts": [fact], "answer_fact_indices": [0],
        "operation": operation, "answer": answer, "evidence": [{"id": "S1"}],
    })}


def test_reasoned_synthesis_rejects_quote_that_is_not_in_source():
    evidence, raw = _valid_reasoned_value(fact={
        "subject": "Clark Gable", "subject_type": "person", "relation": "famous role",
        "object": "Rhett Butler", "object_type": "character", "quote": "King Kong",
        "quote_source_id": "S1", "evidence": [{"id": "S1"}], "depends_on": None,
    })
    try:
        validate_reasoned_synthesis(raw, evidence)
    except ValueError as error:
        assert str(error) == "invalid_reasoned_fact_quote"
    else:
        raise AssertionError("a fabricated fact quote must be rejected")


def test_reasoned_synthesis_rejects_answer_that_does_not_match_selected_fact():
    evidence, raw = _valid_reasoned_value(answer="James Bond")
    try:
        validate_reasoned_synthesis(raw, evidence)
    except ValueError as error:
        assert str(error) == "reasoned_answer_not_bound_to_selected_fact"
    else:
        raise AssertionError("answer must match the selected fact object")


def test_reasoned_synthesis_rejects_yes_when_selected_facts_conflict_on_entity_type():
    evidence_texts = [
        "James Sherman represented New York from 1887.",
        "New York City is called New York to distinguish it from New York State.",
    ]
    evidence = []
    for index, text in enumerate(evidence_texts, 1):
        item = _item(f"type-source-{index}", text)
        evidence.append({"id": f"S{index}", "text": text,
                         "record": {"source_id": item["source_id"],
                                    "source_spans": item["source_spans"]}})
    facts = [
        {"subject": "James Sherman", "subject_type": "person", "relation": "represented",
         "object": "New York State", "object_type": "state", "quote": evidence_texts[0],
         "quote_source_id": "S1", "evidence": [{"id": "S1"}], "depends_on": None},
        {"subject": "New York City", "subject_type": "city", "relation": "also called",
         "object": "New York", "object_type": "alias", "quote": evidence_texts[1],
         "quote_source_id": "S2", "evidence": [{"id": "S2"}], "depends_on": None},
    ]
    raw = {"finish_reason": "stop", "text": json.dumps({
        "status": "answered", "facts": facts, "answer_fact_indices": [0, 1],
        "operation": "equality", "answer": "yes",
        "evidence": [{"id": "S1"}, {"id": "S2"}],
    })}

    try:
        validate_reasoned_synthesis(
            raw, evidence, query="Is the city represented by James Sherman called New York?",
        )
    except ValueError as error:
        assert str(error) == "reasoned_boolean_entity_type_conflict"
    else:
        raise AssertionError("same surface name must not merge city and state in a yes answer")


def test_reasoned_synthesis_rejects_yes_when_geographic_type_lacks_quote_support():
    evidence_texts = [
        "James Sherman represented New York from 1887.",
        "The city is called New York City to distinguish it from New York State.",
    ]
    evidence = []
    for index, text in enumerate(evidence_texts, 1):
        item = _item(f"ambiguous-type-source-{index}", text)
        evidence.append({"id": f"S{index}", "text": text,
                         "record": {"source_id": item["source_id"],
                                    "source_spans": item["source_spans"]}})
    facts = [
        {"subject": "James Sherman", "subject_type": "person", "relation": "represented",
         "object": "New York", "object_type": "city", "quote": evidence_texts[0],
         "quote_source_id": "S1", "evidence": [{"id": "S1"}], "depends_on": None},
        {"subject": "New York", "subject_type": "city", "relation": "commonly called",
         "object": "New York City", "object_type": "city", "quote": evidence_texts[1],
         "quote_source_id": "S2", "evidence": [{"id": "S2"}], "depends_on": None},
    ]

    def raw_with_answer(answer, operation="verify"):
        return {"finish_reason": "stop", "text": json.dumps({
            "status": "answered", "facts": facts, "answer_fact_indices": [0, 1],
            "operation": operation, "answer": answer,
            "evidence": [{"id": "S1"}, {"id": "S2"}],
        })}

    try:
        validate_reasoned_synthesis(
            raw_with_answer("yes"), evidence,
            query="Is the city represented by James Sherman called New York?",
        )
    except ValueError as error:
        assert str(error) == "reasoned_boolean_entity_type_conflict"
    else:
        raise AssertionError("an affirmative answer cannot infer city from a bare ambiguous place name")

    try:
        validate_reasoned_synthesis(
            raw_with_answer("yes"), evidence,
            query="Thanh pho ma James Sherman dai dien thuong goi la New York phai khong?",
        )
    except ValueError as error:
        assert str(error) == "reasoned_boolean_entity_type_conflict"
    else:
        raise AssertionError("accentless boolean questions need the same entity-type guard")

    result, _trace = validate_reasoned_synthesis(
        raw_with_answer("no", operation="lookup"), evidence,
        query="Thanh pho ma James Sherman dai dien thuong goi la New York phai khong?",
    )
    assert result["status"] == "answered"
    try:
        validate_reasoned_synthesis(
            raw_with_answer("New York", operation="lookup"), evidence,
            query="Thanh pho ma James Sherman dai dien thuong goi la New York phai khong?",
        )
    except ValueError as error:
        assert str(error) == "reasoned_boolean_answer_form"
    else:
        raise AssertionError("an entity label is not a valid boolean answer")

    facts[0]["object"] = "New York City"
    facts[0]["quote"] = "James Sherman represented New York City from 1887."
    supported_item = _item("ambiguous-type-source-1", facts[0]["quote"])
    evidence[0] = {"id": "S1", "text": facts[0]["quote"],
                   "record": {"source_id": supported_item["source_id"],
                              "source_spans": supported_item["source_spans"]}}
    result, _trace = validate_reasoned_synthesis(
        raw_with_answer("yes"), evidence,
        query="Is the city represented by James Sherman called New York?",
    )
    assert result["status"] == "answered"


def test_reasoned_boolean_accepts_shared_country_without_country_word_in_every_quote():
    evidence_texts = [
        "Local H is an American rock band originally formed in Zion, Illinois in 1987.",
        "For Against is a United States post-punk/dream pop band from Lincoln, Nebraska.",
    ]
    evidence = []
    for index, text in enumerate(evidence_texts, 1):
        item = _item(f"country-source-{index}", text)
        evidence.append({"id": f"S{index}", "text": text,
                         "record": {"source_id": item["source_id"],
                                    "source_spans": item["source_spans"]}})
    subjects = ("Local H", "For Against")
    facts = [
        {"subject": subject, "subject_type": "organization", "relation": "from",
         "object": "United States", "object_type": "country", "quote": text,
         "quote_source_id": f"S{index}", "evidence": [{"id": f"S{index}"}],
         "depends_on": None}
        for index, (subject, text) in enumerate(zip(subjects, evidence_texts), 1)
    ]
    raw = {"finish_reason": "stop", "text": json.dumps({
        "status": "answered", "facts": facts, "answer_fact_indices": [0, 1],
        "operation": "equality", "answer": "yes",
        "evidence": [{"id": "S1"}, {"id": "S2"}],
    })}

    result, _trace = validate_reasoned_synthesis(
        raw, evidence, query="Are Local H and For Against both from the United States?",
    )

    assert result["status"] == "answered"
    assert result["answer"].startswith("yes")


def test_reasoned_synthesis_removes_unrequested_details_from_lookup_answer():
    evidence, raw = _valid_reasoned_value(
        answer="Clark Gable also appeared in several films and is best known for Rhett Butler",
    )

    result, _trace = validate_reasoned_synthesis(raw, evidence)

    assert result["answer"] == "Rhett Butler [S1]"


def test_reasoned_synthesis_maps_ellipsis_quote_to_each_exact_source_fragment():
    from services.rag.generation.rag_answer import _reasoned_quote_spans

    source_text = "The Leicester City Football Club, also known as 'The Foxes', won the match."
    item = _item("source-1", source_text)
    evidence = {"id": "S1", "text": source_text,
                "record": {"source_id": item["source_id"], "source_spans": item["source_spans"]}}
    spans = _reasoned_quote_spans(
        evidence, "The Leicester City Football Club … also known as ‘The Foxes’",
    )
    assert len(spans) == 2
    assert spans[0]["start"] < spans[1]["start"]

    single_quote_source = "The Foxes are Leicester City's nickname."
    item = _item("source-2", single_quote_source)
    evidence = {"id": "S2", "text": single_quote_source,
                "record": {"source_id": item["source_id"], "source_spans": item["source_spans"]}}
    spans = _reasoned_quote_spans(evidence, "The Foxes are Leicester City’s nickname.")
    assert len(spans) == 1


def test_reasoned_synthesis_maps_quotes_when_only_title_punctuation_differs():
    from services.rag.generation.rag_answer import _reasoned_quote_spans

    source_text = 'The Hork-Bajir Chronicles is the second companion book to the "Animorphs" series.'
    item = _item("source-3", source_text)
    evidence = {"id": "S3", "text": source_text,
                "record": {"source_id": item["source_id"], "source_spans": item["source_spans"]}}

    spans = _reasoned_quote_spans(
        evidence, "The Hork-Bajir Chronicles is the second companion book to the Animorphs series.",
    )

    assert spans == [{"source_id": "source-3", "start": 0, "end": len(source_text)}]


def test_reasoned_synthesis_matches_ordinal_and_organization_name_variants():
    from services.rag.generation.rag_answer import _answer_matches_fact_object

    assert _answer_matches_fact_object("Album In Utero là album phòng thu thứ ba", "third")
    assert _answer_matches_fact_object("Tập đoàn ENIC", "ENIC Group")


def test_reasoned_synthesis_rejects_broken_typed_fact_chain():
    evidence_text = "Carole Lombard's husband was Clark Gable; Clark Gable played Rhett Butler."
    item = _item("source-1", evidence_text)
    evidence = [{"id": "S1", "text": evidence_text,
                 "record": {"source_id": item["source_id"], "source_spans": item["source_spans"]}}]
    facts = [
        {"subject": "Carole Lombard", "subject_type": "person", "relation": "husband",
         "object": "Clark Gable", "object_type": "person", "quote": "husband was Clark Gable",
         "quote_source_id": "S1", "evidence": [{"id": "S1"}], "depends_on": None},
        {"subject": "Rhett Butler", "subject_type": "character", "relation": "played by",
         "object": "Clark Gable", "object_type": "person", "quote": "Clark Gable played Rhett Butler",
         "quote_source_id": "S1", "evidence": [{"id": "S1"}], "depends_on": 0},
    ]
    raw = {"finish_reason": "stop", "text": json.dumps({
        "status": "answered", "facts": facts, "answer_fact_indices": [1],
        "operation": "bridge_relation", "answer": "Clark Gable", "evidence": [{"id": "S1"}],
    })}
    try:
        validate_reasoned_synthesis(raw, evidence)
    except ValueError as error:
        assert str(error) == "invalid_reasoned_fact_chain"
    else:
        raise AssertionError("a fact chain must continue from the prior fact object")


def test_reasoned_synthesis_collapses_duplicate_facts_with_invalid_dependency_edges():
    evidence_texts = {
        "S1": ("Scott Derrickson is an American director.", "source-1"),
        "S2": ("Edward Davis Wood Jr. was an American filmmaker.", "source-2"),
    }
    evidence = []
    for source_id, (text, record_id) in evidence_texts.items():
        item = _item(record_id, text)
        evidence.append({"id": source_id, "text": text,
                         "record": {"source_id": item["source_id"],
                                    "source_spans": item["source_spans"]}})

    scott = {
        "subject": "Scott Derrickson", "subject_type": "person",
        "relation": "has nationality", "object": "American",
        "object_type": "nationality", "quote": "Scott Derrickson is an American director.",
        "quote_source_id": "S1", "evidence": [{"id": "S1"}], "depends_on": None,
    }
    ed = {
        "subject": "Ed Wood", "subject_type": "person",
        "relation": "has nationality", "object": "American",
        "object_type": "nationality", "quote": "Edward Davis Wood Jr. was an American filmmaker.",
        "quote_source_id": "S2", "evidence": [{"id": "S2"}], "depends_on": None,
    }
    duplicate_scott = {**scott, "depends_on": 2}
    duplicate_ed = {**ed, "depends_on": 2}
    raw = {"finish_reason": "stop", "text": json.dumps({
        "status": "answered", "facts": [scott, ed, duplicate_scott, duplicate_ed],
        "answer_fact_indices": [1, 2], "operation": "equality", "answer": "yes",
        "evidence": [{"id": "S1"}, {"id": "S2"}],
    })}

    result, trace = validate_reasoned_synthesis(
        raw, evidence, query="Were Scott Derrickson and Ed Wood of the same nationality?",
    )

    assert result["answer"] == "yes [S1] [S2]"
    assert trace["answer_fact_indices"] == [1, 0]


def test_reasoned_synthesis_checks_boolean_values_against_selected_facts():
    evidence = []
    facts = []
    for source_id, subject, nationality in (("S1", "Person A", "American"), ("S2", "Person B", "Canadian")):
        text = f"{subject} is {nationality}."
        item = _item("source-" + source_id[-1], text)
        evidence.append({"id": source_id, "text": text,
                         "record": {"source_id": item["source_id"], "source_spans": item["source_spans"]}})
        facts.append({"subject": subject, "subject_type": "person", "relation": "nationality",
                      "object": nationality, "object_type": "nationality", "quote": text,
                      "quote_source_id": source_id, "evidence": [{"id": source_id}], "depends_on": None})
    query = "Were Person A and Person B of the same nationality?"
    for answer in ("yes", "no"):
        raw = {"finish_reason": "stop", "text": json.dumps({
            "status": "answered", "facts": facts, "answer_fact_indices": [0, 1],
            "operation": "equality", "answer": answer,
            "evidence": [{"id": "S1"}, {"id": "S2"}],
        })}
        if answer == "yes":
            try:
                validate_reasoned_synthesis(raw, evidence, query=query)
            except ValueError as error:
                assert str(error) == "reasoned_boolean_value_conflict"
            else:
                raise AssertionError("different nationalities must not support yes")
        else:
            result, _ = validate_reasoned_synthesis(raw, evidence, query=query)
            assert result["answer"] == "no [S1] [S2]"

    same_facts = [dict(fact, object="American") for fact in facts]
    raw = {"finish_reason": "stop", "text": json.dumps({
        "status": "answered", "facts": same_facts, "answer_fact_indices": [0, 1],
        "operation": "equality", "answer": "no", "evidence": [{"id": "S1"}, {"id": "S2"}],
    })}
    try:
        validate_reasoned_synthesis(raw, evidence, query=query)
    except ValueError as error:
        assert str(error) == "reasoned_boolean_value_conflict"
    else:
        raise AssertionError("same nationalities must not support no")


def test_reasoned_synthesis_rejects_work_count_from_unrelated_subject_relation():
    evidence_text = "Tom Hanks won 2 awards."
    item = _item("source-1", evidence_text)
    evidence = [{"id": "S1", "text": evidence_text,
                 "record": {"source_id": item["source_id"], "source_spans": item["source_spans"]}}]
    raw = {"finish_reason": "stop", "text": json.dumps({
        "status": "answered", "facts": [{
            "subject": "Tom Hanks", "subject_type": "person", "relation": "won awards",
            "object": "2", "object_type": "quantity", "quote": "won 2 awards",
            "quote_source_id": "S1", "evidence": [{"id": "S1"}], "depends_on": None,
        }], "answer_fact_indices": [0], "operation": "count", "answer": "2",
        "evidence": [{"id": "S1"}],
    })}
    try:
        validate_reasoned_synthesis(raw, evidence, query="Tom Hanks đóng bao nhiêu phim?")
    except ValueError as error:
        assert str(error) == "reasoned_answer_target_type_mismatch"
    else:
        raise AssertionError("a count about a related entity must not answer a film count")


def test_reasoned_synthesis_returns_number_only_when_count_unit_is_in_question():
    evidence_text = "Forrest Gump đem về tổng cộng 4 giải Oscar."
    item = _item("source-1", evidence_text)
    evidence = [{"id": "S1", "text": evidence_text,
                 "record": {"source_id": item["source_id"], "source_spans": item["source_spans"]}}]
    raw = {"finish_reason": "stop", "text": json.dumps({
        "status": "answered", "facts": [{
            "subject": "Forrest Gump", "subject_type": "film", "relation": "Oscar awards",
            "object": "4", "object_type": "quantity", "quote": "4 giải Oscar",
            "quote_source_id": "S1", "evidence": [{"id": "S1"}], "depends_on": None,
        }], "answer_fact_indices": [0], "operation": "count",
        "answer": "4 giải Oscar", "evidence": [{"id": "S1"}],
    }, ensure_ascii=False)}

    answer, _trace = validate_reasoned_synthesis(
        raw, evidence, query="Tác phẩm giúp Tom Hanks giành Oscar tổng cộng nhận được bao nhiêu giải Oscar?",
    )

    assert answer["answer"] == "4 [S1]"


def test_reasoned_synthesis_normalizes_ordinal_prefix_when_question_supplies_rank_type():
    evidence_text = "Dallas là thành phố lớn thứ 9 tại Hoa Kỳ."
    item = _item("source-1", evidence_text)
    evidence = [{"id": "S1", "text": evidence_text,
                 "record": {"source_id": item["source_id"], "source_spans": item["source_spans"]}}]
    raw = {"finish_reason": "stop", "text": json.dumps({
        "status": "answered", "facts": [{
            "subject": "Dallas", "subject_type": "city", "relation": "population rank",
            "object": "9", "object_type": "ordinal", "quote": "thứ 9",
            "quote_source_id": "S1", "evidence": [{"id": "S1"}], "depends_on": None,
        }], "answer_fact_indices": [0], "operation": "lookup",
        "answer": "thứ 9", "evidence": [{"id": "S1"}],
    }, ensure_ascii=False)}

    answer, _trace = validate_reasoned_synthesis(
        raw, evidence, query="Thành phố Dallas lớn thứ mấy tại Hoa Kỳ?",
    )

    assert answer["answer"] == "9 [S1]"


def test_reasoned_synthesis_localizes_english_ordinal_for_vietnamese_question():
    evidence_text = "In Utero là album phòng thu thứ ba của Nirvana."
    item = _item("source-1", evidence_text)
    evidence = [{"id": "S1", "text": evidence_text,
                 "record": {"source_id": item["source_id"], "source_spans": item["source_spans"]}}]
    raw = {"finish_reason": "stop", "text": json.dumps({
        "status": "answered", "facts": [{
            "subject": "In Utero", "subject_type": "album", "relation": "studio album number",
            "object": "third", "object_type": "ordinal", "quote": "thứ ba",
            "quote_source_id": "S1", "evidence": [{"id": "S1"}], "depends_on": None,
        }], "answer_fact_indices": [0], "operation": "lookup",
        "answer": "third", "evidence": [{"id": "S1"}],
    }, ensure_ascii=False)}

    answer, _trace = validate_reasoned_synthesis(
        raw, evidence,
        query="Album có bài hát Pennyroyal Tea là album phòng thu thứ mấy của Nirvana?",
    )

    assert answer["answer"] == "ba [S1]"


def test_explicit_age_comparison_uses_both_source_dates_without_a_generator_call():
    question = "John Stones nhỏ tuổi hơn Oliver Kahn phải không?"
    evidence = [
        _item("child-1", "John Stones\n\nJohn Stones (sinh ngày 28 tháng 5 năm 1994) là cầu thủ."),
        _item("child-2", "Oliver Kahn\n\nOliver Kahn (sinh 15 tháng 6 năm 1969) là thủ môn."),
    ]
    result = solve_explicit_age_comparison(question, evidence)
    assert is_explicit_age_comparison(question)
    assert result["answer"] == "đúng"
    assert [item["id"] for item in result["evidence"]] == ["child-1", "child-2"]

    who_question = "Who is older, John Stones or Oliver Kahn?"
    who_result = solve_explicit_age_comparison(who_question, evidence)
    assert is_explicit_age_comparison(who_question)
    assert who_result["answer"] == "Oliver Kahn"

    class NeverGenerate(Generator):
        def generate(self, *_args):
            raise AssertionError("explicit date comparisons should use the deterministic operator")

    class NeverPlan:
        identity = {"version": "test-never-plan"}

        def plan(self, _request):
            raise AssertionError("explicit date comparisons should skip the model planner")

    class AgeRetriever(Retriever):
        def retrieve(self, request, *, authorize):
            authorize()
            self.queries.append(request.query)
            context_items = [dict(item) for item in evidence]
            return {
                "status": "retrieved_unverified", "ranked_child_ids": ["child-1", "child-2"],
                "context": {"items": context_items, "skipped_budget_child_ids": [],
                            "context": "\n\n".join(item["text"] for item in context_items)},
                "flags": [], "trace": {"total_ms": 1.0, "query_embeddings_computed": 1,
                                         "passes": []},
            }

    pipeline = RagPipeline(
        AgeRetriever(), generator=NeverGenerate(), answer_policy="vi_mrc",
        mrc_reader=type("Reader", (), {"identity": {"version": "test-reader"},
                                      "answer": lambda *_args: (_ for _ in ()).throw(
                                          AssertionError("reader should not be used"))})(),
        mrc_recovery=False, multihop_planner=NeverPlan(),
    )
    answer = pipeline.answer(SearchRequest(question), authorize=lambda: {"child-1", "child-2"})
    assert answer["answer"] == "đúng [S1] [S2]"
    assert answer["trace"]["answer_strategy"] == "reasoning:deterministic_age_comparison"
    assert answer["trace"]["multi_hop"]["status"] == "bypassed"

    who_answer = pipeline.answer(
        SearchRequest("Who is older, John Stones or Oliver Kahn?"),
        authorize=lambda: {"child-1", "child-2"},
    )
    assert who_answer["answer"] == "Oliver Kahn [S1] [S2]"
    assert who_answer["trace"]["answer_strategy"] == "reasoning:deterministic_age_comparison"
    assert who_answer["trace"]["multi_hop"]["status"] == "bypassed"


def test_source_bound_alias_list_preserves_every_requested_name_without_generation():
    source_text = (
        "Hồ Hoàn Kiếm\n\nTrước kia, hồ còn có các tên gọi là hồ Lục Thuỷ, "
        "hồ Thuỷ Quân, hồ Tả Vọng và Hữu Vọng."
    )
    query = "Hồ Hoàn Kiếm trước đây còn được gọi là gì?"
    item = _item("alias-source", source_text)
    evidence = [{"id": "S1", "title": "Hồ Hoàn Kiếm", "text": source_text,
                 "record": {"source_id": item["source_id"],
                            "source_spans": item["source_spans"]}}]
    value = solve_explicit_alias_list(query, evidence)
    assert value is not None
    assert value["answer"].endswith("hồ Tả Vọng và Hữu Vọng")
    validated, trace = validate_reasoned_synthesis(
        {"finish_reason": "stop", "text": json.dumps(value, ensure_ascii=False)},
        evidence, query=query,
    )
    assert validated["answer"].startswith("hồ Lục Thuỷ")
    assert trace["operation"] == "lookup"

    class AliasRetriever:
        counter = Counter()
        identity = {"version": "alias-retriever"}
        children = {"alias-source": {}}

        def retrieve(self, request, *, authorize):
            authorize()
            return {"context": {"items": [item], "context": source_text}, "trace": {}}

    class NeverGenerate(Generator):
        def generate(self, messages, schema):
            raise AssertionError("an exact evidence-bound alias list needs no generation call")

    pipeline = RagPipeline(AliasRetriever(), generator=NeverGenerate())
    result = pipeline.answer(SearchRequest(query), authorize=lambda: {"alias-source"})
    assert result["status"] == "answered"
    assert result["claims"][0]["text"] == value["answer"]
    assert result["trace"]["answer_strategy"] == "reasoning:source_bound_alias_list"


def test_source_bound_multipart_handles_language_mismatch_without_abstaining():
    query = "In which years were Noi cac and Co mat vien established under Minh Mang, and what roles did they have?"
    first = _item(
        "history-1",
        "Năm 1829, lập Nội các thay thế cho Văn thư phòng với chức năng như một cơ quan hành chính trung ương, chuyển và tiếp nhận công văn.",
    )
    second = _item(
        "history-2",
        "Năm 1834, lập Cơ mật viện làm cơ quan tư vấn tối cao cho nhà vua về những vấn đề trọng đại.",
    )
    evidence = [
        {"id": "S1", "text": first["text"],
         "record": {"source_id": first["source_id"], "source_spans": first["source_spans"]}},
        {"id": "S2", "text": second["text"],
         "record": {"source_id": second["source_id"], "source_spans": second["source_spans"]}},
    ]
    value = solve_source_bound_multifact(query, evidence)
    assert value is not None
    assert value["operation"] == "source_bound_multipart"
    validated, trace = validate_reasoned_synthesis(
        {"finish_reason": "stop", "text": json.dumps(value, ensure_ascii=False)},
        evidence, query=query,
    )
    assert validated["status"] == "answered"
    assert "1829" in validated["answer"] and "1834" in validated["answer"]
    assert trace["operation"] == "source_bound_multipart"


def test_source_bound_multipart_does_not_capture_single_target_comparisons():
    query = "Giữa Viện dân biểu và Thượng viện thì bên nào có số ủy ban thường trực ít hơn?"
    evidence = [{
        "id": "S1",
        "text": "Viện dân biểu có 20 uỷ ban thường trực, trong khi con số này tại Thượng viện là 16.",
    }, {
        "id": "S2",
        "text": "Một viện có số đại biểu theo tỷ lệ dân số, trong khi viện còn lại có số đại biểu bằng nhau.",
    }]
    assert solve_source_bound_multifact(query, evidence) is None


def test_source_bound_multipart_does_not_capture_relative_clause_and_title_connector():
    query = "What government position was held by the woman who portrayed Corliss Archer in Kiss and Tell?"
    evidence = [{
        "id": "S1",
        "text": "Kiss and Tell is a 1945 film starring Shirley Temple as Corliss Archer.",
    }]
    assert solve_source_bound_multifact(query, evidence) is None


def test_bilingual_award_alias_bridges_two_exact_sources_without_reader_or_generator():
    query = (
        "Giải thưởng nào Roger D. Kornberg nhận được có tên tiếng Anh là "
        "Eli Lilly Award in Biological Chemistry?"
    )
    person_text = (
        "Roger D. Kornberg\n\nÔng cũng nhận được Giải Eli Lilly về Hóa Sinh năm 1981, "
        "giải Passano năm 1982."
    )
    award_text = (
        "Giải Eli Lilly về Hóa Sinh\n\nGiải Eli Lilly về Hóa Sinh "
        "(tiếng Anh: Eli Lilly Award in Biological Chemistry) là một giải thưởng."
    )
    evidence = []
    for evidence_id, title, text in (
        ("S1", "Roger D. Kornberg", person_text),
        ("S2", "Giải Eli Lilly về Hóa Sinh", award_text),
    ):
        item = _item(evidence_id, text)
        evidence.append({"id": evidence_id, "title": title, "text": text,
                         "record": {"source_id": item["source_id"],
                                    "source_spans": item["source_spans"]}})

    value = solve_bilingual_award_alias(query, evidence)
    assert value is not None
    assert solve_bilingual_award_alias(
        query.replace("Eli Lilly Award in Biological Chemistry", "Unknown English Award"),
        evidence,
    ) is None
    assert solve_bilingual_award_alias(
        query.replace("Roger D. Kornberg", "Carole Lombard"), evidence,
    ) is None
    validated, trace = validate_reasoned_synthesis(
        {"finish_reason": "stop", "text": json.dumps(value, ensure_ascii=False)},
        evidence, query=query,
    )
    assert validated["answer"].startswith("Giải Eli Lilly về Hóa Sinh")
    assert trace["answer_fact_indices"] == [0, 1]

    class AliasRetriever:
        counter = Counter()
        identity = {"version": "bilingual-award-alias-retriever"}
        children = {"person-source": {}, "award-source": {}}

        def retrieve(self, request, *, authorize):
            allowed = authorize()
            items = [
                _item("person-source", person_text),
                _item("award-source", award_text),
            ]
            return {"context": {"items": [item for item in items
                                             if item["id"] in allowed],
                                 "context": person_text + "\n\n" + award_text},
                    "trace": {}}

    class NeverGenerate(Generator):
        def generate(self, messages, schema):
            raise AssertionError("verified bilingual alias facts need no generator call")

    class NeverRead:
        identity = {"version": "test-reader"}

        def answer(self, *_args):
            raise AssertionError("multi-source alias questions should not use Vi-MRC")

    pipeline = RagPipeline(
        AliasRetriever(), generator=NeverGenerate(), answer_policy="vi_mrc",
        mrc_reader=NeverRead(), mrc_recovery=False,
    )
    result = pipeline.answer(
        SearchRequest(query), authorize=lambda: {"person-source", "award-source"},
    )
    assert result["status"] == "answered"
    assert result["answer"].startswith("Giải Eli Lilly về Hóa Sinh")
    assert result["trace"]["answer_strategy"] == "reasoning:source_bound_bilingual_award_alias"


def test_boolean_normalization_uses_the_question_language():
    assert localize_boolean_answer("Điều này đúng phải không?", "yes") == "đúng"
    assert localize_boolean_answer("Điều này đúng phải không?", "false") == "không"
    assert localize_boolean_answer("Điều này đúng phải không?", "Có, nguồn xác nhận điều đó.") == "đúng"
    assert localize_boolean_answer("Điều này đúng phải không?", "Không, nguồn mô tả một thực thể khác.") == "không"
    assert localize_boolean_answer("Điều này đúng phải không?", "Không có đủ bằng chứng.") == "Không có đủ bằng chứng."
    assert localize_boolean_answer("Điều này đúng phải không?", "dung") == "đúng"
    assert localize_boolean_answer("Dieu nay dung phai khong?", "no") == "không"
    assert localize_boolean_answer("Dieu nay dung khong?", "khong") == "không"
    assert is_boolean_query("Dieu nay dung phai khong?")
    assert is_boolean_query("Dieu nay dung khong?")
    assert not is_boolean_query("Tai sao dieu nay xay ra?")
    assert localize_boolean_answer("Is this true?", "yes") == "yes"


def test_vietnamese_config_gates_passage_packing_to_accent_fallback():
    config = vietnamese_education_config()

    assert config.accent_fallback is True
    assert config.context_selection == "passages"
    assert config.passage_pool == "fused"
    assert config.passage_strategy == "rank_lexical"
    assert config.passage_bigrams is True
    assert config.passage_gate == "accent_fallback"


def test_passage_packing_falls_back_when_it_drops_a_requested_facet(monkeypatch):
    config = RetrievalConfig(
        arms=("dense", "lexical"),
        decompose_comparisons=False,
        balance_facets=False,
        enable_recovery=False,
        context_selection="passages",
        passage_gate="always",
        seed_limit=1,
        rerank_limit=1,
        fusion_limit=1,
        neighbor_radius=0,
        linked_unit_limit=0,
    )
    retriever = TextRetriever.__new__(TextRetriever)
    retriever.config = config
    retriever.children = {"child-1": {"id": "child-1", "source_id": "source-1"}}
    retriever.bundle = {"children": [], "parents": []}
    retriever.np = None
    retriever.reranker = None
    retriever.counter = Counter()

    passage = {"context": "only the first facet", "items": [{"id": "passage-1", "text": "first"}]}
    chunk = {"context": "both facets", "items": [{"id": "chunk-1", "text": "first second"}]}
    monkeypatch.setattr(retrieval_module, "passage_context", lambda *args, **kwargs: (
        passage, {"status": "applied"}
    ))
    monkeypatch.setattr(retrieval_module, "expand_context", lambda *args, **kwargs: chunk)
    monkeypatch.setattr(retrieval_module, "facet_supported", lambda facet, records, fold_accents=False: (
        facet == "first" and records is passage["items"]
    ) or records is chunk["items"])

    trace = {"accent_fallback": []}
    _, context, missing = retriever._rank_and_pack(
        [{"id": "child-1", "fusion_score": 1.0}],
        {"facets": ("first", "second")}, {"child-1"},
        query="first and second", deadline=float("inf"), trace=trace,
    )

    assert context is chunk
    assert missing == []
    assert trace["passage_selection"]["status"] == "fallback_chunks_missing_facets"
    assert trace["passage_selection"]["fallback_reason"] == "missing_lexical_facets"


def test_section_unit_fallback_is_opt_in_and_preserves_seed_order(monkeypatch):
    children = {
        "seed": {"id": "seed", "source_id": "source-1", "section_id": "newton", "unit_id": None},
        "formula": {"id": "formula", "source_id": "source-1", "section_id": "newton", "unit_id": None},
        "other-section": {"id": "other-section", "source_id": "source-1", "section_id": "heat", "unit_id": None},
        "other-source": {"id": "other-source", "source_id": "source-2", "section_id": "newton", "unit_id": None},
        "named": {"id": "named", "source_id": "source-1", "section_id": "newton", "unit_id": "exercise-1"},
    }

    def run(monkeypatch, enabled):
        monkeypatch.setattr(
            retrieval_module, "expand_context",
            lambda bundle, ids, **kwargs: {
                "context": " ".join(ids),
                "items": [{"id": cid} for cid in ids],
            },
        )
        retriever = TextRetriever.__new__(TextRetriever)
        retriever.config = RetrievalConfig(
            arms=("dense", "lexical"), seed_limit=1, rerank_limit=1, fusion_limit=1,
            linked_unit_limit=1, neighbor_radius=0, section_unit_fallback=enabled,
        )
        retriever.children = children
        retriever.bundle = {"children": [], "parents": []}
        retriever.np = None
        retriever.reranker = None
        retriever.counter = Counter()
        retriever._has_matching_child_tokens = False
        _, context, _ = retriever._rank_and_pack(
            [{"id": "seed", "fusion_score": 1.0}], {"facets": ()}, set(children),
            query="Newton", deadline=float("inf"), trace={"accent_fallback": []},
        )
        return [item["id"] for item in context["items"]]

    assert run(monkeypatch, False) == ["seed"]
    assert run(monkeypatch, True) == ["seed", "formula"]
