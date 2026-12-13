import json

from services.rag.pipeline import RagPipeline
from services.rag.retrieval.conversation_state import (
    ConversationAwareMultiHopPlanner,
    ConversationState,
    ConversationStateManager,
    ConversationStateQueryWriter,
    ModelConversationQueryRewriter,
    ModelConversationQueryWriter,
)
from services.rag.retrieval.multihop import CallableMultiHopPlanner, MultiHopDecision
from services.rag.search.retrieval_plan import SearchRequest, is_simple_conversation_query


class Counter:
    identity = {"unit": "tokens", "name": "conversation-test-counter", "version": "1"}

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
    identity = {"version": "conversation-test-retriever"}
    children = {
        "child-1": {"source_id": "child-1"},
        "child-2": {"source_id": "child-2"},
    }

    def __init__(self):
        self.queries = []

    def retrieve(self, request, *, authorize):
        authorize()
        self.queries.append(request.query)
        item = (_item("child-2", "Clark Gable nổi tiếng với vai Rhett Butler.")
                if request.query.startswith("Clark Gable")
                else _item("child-1", "Clark Gable là chồng của Carole Lombard."))
        return {
            "status": "retrieved_unverified",
            "ranked_child_ids": [item["id"]],
            "context": {"items": [item], "skipped_budget_child_ids": [], "context": item["text"]},
            "flags": [],
            "trace": {"total_ms": 1.0, "query_embeddings_computed": 1, "passes": []},
        }


class Generator:
    counter = Counter()
    identity = {"version": "conversation-test-generator"}
    context_tokens = 4096
    max_new_tokens = 128

    def count_messages(self, messages):
        return sum(self.counter.count(message["content"]) for message in messages)

    def generate(self, messages, schema):
        payload = json.loads(messages[1]["content"])
        evidence_id = payload["evidence"][-1]["id"]
        if "facts" in schema.get("properties", {}):
            quote = payload["evidence"][-1]["text"]
            return {"finish_reason": "stop", "text": json.dumps({
                "status": "answered",
                "facts": [{"subject": "Clark Gable", "subject_type": "person",
                           "relation": "famous role", "object": "Rhett Butler",
                           "object_type": "character", "quote": quote,
                           "quote_source_id": evidence_id, "evidence": [{"id": evidence_id}],
                           "depends_on": None}],
                "answer_fact_indices": [0],
                "operation": "lookup", "answer": "Rhett Butler",
                "evidence": [{"id": evidence_id}],
            }, ensure_ascii=False)}
        return {"finish_reason": "stop", "text": json.dumps({
            "status": "answered",
            "claims": [{"text": "Rhett Butler", "evidence": [{"id": evidence_id}]}],
        }, ensure_ascii=False)}


def test_state_is_bounded_and_record_result_keeps_source_metadata_only():
    manager = ConversationStateManager()
    state = manager.update(
        summary="Clark Gable là chồng của Carole Lombard.",
        entities=["Clark Gable", "Carole Lombard"],
        task_state="đang hỏi tiếp về người vừa nêu",
        last_query="Chồng của Carole Lombard là ai?",
    )
    assert state.turn_count == 0
    assert "Thực thể chính: Clark Gable, Carole Lombard" in manager.context_hint()
    assert "Câu hỏi trước: Chồng của Carole Lombard là ai?" in manager.context_hint()

    result = {"claims": [{"text": "Rhett Butler", "evidence": [{"id": "child-2"}]}],
              "evidence": [{"record": {"source_id": "doc-2", "text": "Vai Rhett Butler."}}]}
    state = manager.record_result(SearchRequest("vai nổi tiếng của ông ấy?"), result)
    assert state.turn_count == 1
    assert state.summary == "Rhett Butler"
    assert state.last_query == "vai nổi tiếng của ông ấy?"
    assert state.retrieved_source_ids == ("doc-2",)
    assert state.retrieved_snippets == ("Vai Rhett Butler.",)

    stale_entities = ConversationStateManager()
    stale_entities.update(entities=["Clark Gable"])
    refreshed = stale_entities.record_result(
        SearchRequest("Vợ của Clark Gable là ai?"), result,
    )
    assert refreshed.entities == ()
    assert refreshed.summary == "Rhett Butler"


def test_record_result_prefers_short_cited_answer_entity_over_page_title():
    manager = ConversationStateManager()
    result = {
        "claims": [{"text": "Clark Gable", "evidence": [{"id": "S1"}]}],
        "evidence": [{
            "id": "S1",
            "record": {
                "source_id": "doc-c",
                "text": "Clark Gable là chồng của Carole Lombard. // Nội dung // Carole Lombard – Wikipedia tiếng Việt // vi-Culture",
            },
        }],
    }
    state = manager.record_result(SearchRequest("Chồng của Carole Lombard là ai?"), result)

    assert state.entities[:2] == ("Clark Gable", "Carole Lombard")
    writer = ConversationStateQueryWriter(manager)
    assert writer.rewrite(SearchRequest("Ông ấy nổi tiếng với vai nào?")) == \
        "Clark Gable: Ông ấy nổi tiếng với vai nào?"


def test_query_writer_rewrites_reference_and_leaves_standalone_query_unchanged():
    manager = ConversationStateManager()
    manager.update(summary="Clark Gable là chồng của Carole Lombard.", entities=["Clark Gable"])
    writer = ConversationStateQueryWriter(manager)

    assert writer.rewrite(SearchRequest("vai nổi tiếng của ông ấy?")) == \
        "Clark Gable: vai nổi tiếng của ông ấy?"
    assert writer.plan(SearchRequest("Mỹ chính thức công bố gì vào tháng 7/2020?")).mode == "direct"

    summary_only = ConversationStateManager()
    summary_only.update(summary="Nghiên cứu trí tuệ nhân tạo được thực hiện tại nhiều viện.")
    conservative = ConversationStateQueryWriter(summary_only)
    assert conservative.rewrite(SearchRequest("Bài viết chính về cái gì?")) == \
        "Nghiên cứu trí tuệ nhân tạo: Bài viết chính về cái gì?"
    assert conservative.rewrite(SearchRequest("Nó có ứng dụng gì?")) == \
        "Nghiên cứu trí tuệ nhân tạo: Nó có ứng dụng gì?"
    standalone_question = "MOSFET đa cổng bắt đầu với cái gì?"
    assert conservative.rewrite(SearchRequest(standalone_question)) == standalone_question

    recent_news = "Gần đây, hai chip năng lượng thấp được giới thiệu là gì?"
    unrelated_state = ConversationStateManager()
    unrelated_state.update(summary="Bởi vì họ không mở chuyên ngành IoT.")
    assert ConversationStateQueryWriter(unrelated_state).rewrite(
        SearchRequest(recent_news)
    ) == recent_news

    unstable_summary = ConversationStateManager()
    unstable_summary.update(summary="Sau đó nó được hoàn thành vào năm 1889.")
    policy_query = "Vì sao người lao động quan tâm đến các chế độ bảo hiểm xã hội?"
    assert ConversationStateQueryWriter(unstable_summary).rewrite(
        SearchRequest(policy_query)
    ) == policy_query

    previous_question = ConversationStateManager()
    previous_question.update(last_query="Bảo hiểm giá hoạt động như thế nào?")
    previous_writer = ConversationStateQueryWriter(previous_question)
    assert previous_writer.rewrite(SearchRequest("Đặc điểm của nó là gì?")) == \
        "Bảo hiểm giá hoạt động như thế nào: Đặc điểm của nó là gì?"

    entity_beats_answer_summary = ConversationStateManager()
    entity_beats_answer_summary.update(
        summary=("Số người tham gia càng đông, tổn thất càng phân tán mỏng, "
                 "rủi ro càng giảm thiểu ở mức độ thấp nhất thể hiện ở mức phí "
                 "bảo hiểm phải đóng là nhỏ nhất."),
        entities=["Bảo hiểm thương mại"],
    )
    entity_writer = ConversationStateQueryWriter(entity_beats_answer_summary)
    assert entity_writer.rewrite(SearchRequest("Đây là tiền đề khách quan nào?")) == \
        "Bảo hiểm thương mại: Đây là tiền đề khách quan nào?"

    underspecified = ConversationStateManager()
    underspecified.update(entities=["Công nghệ nano"])
    underspecified_writer = ConversationStateQueryWriter(underspecified)
    assert underspecified_writer.rewrite(SearchRequest("thay đổi khi nào?")) == \
        "Công nghệ nano: thay đổi khi nào?"
    assert underspecified_writer.rewrite(
        SearchRequest("Các sản phẩm này được giới hạn trong các ứng dụng nào?")
    ) == "Công nghệ nano: Các sản phẩm này được giới hạn trong các ứng dụng nào?"
    assert underspecified_writer.rewrite(SearchRequest("Còn ai nữa?")) == \
        "Công nghệ nano: Còn ai nữa?"
    standalone_date_query = "Ngày nào được chọn để phát hành?"
    assert underspecified_writer.rewrite(SearchRequest(standalone_date_query)) == standalone_date_query


def test_query_resolution_uses_compact_source_anchor_and_rejects_proposition_references():
    manager = ConversationStateManager()
    manager.update(
        last_query="Các nhà nghiên cứu trí tuệ nhân tạo trên khắp thế giới đang làm việc gì?",
        retrieved_snippets=(
            "Trên thế giới có nhiều nhà nghiên cứu. // Trí tuệ nhân tạo – Wikipedia tiếng Việt // vi-Technology",
        ),
    )
    writer = ConversationStateQueryWriter(manager)
    topic = writer.resolve_trace(SearchRequest("Bài viết chính về cái gì?"))
    assert topic["query"] == "Trí tuệ nhân tạo: Bài viết chính về cái gì?"
    assert topic["reason"] == "topic_anchor"

    proposition = ConversationStateManager()
    proposition.update(entities=["Bảo hiểm thương mại"])
    proposition_writer = ConversationStateQueryWriter(proposition)
    decision = proposition_writer.resolve_trace(SearchRequest("Đây là tiền đề khách quan nào?"))
    assert decision["query"] == "Đây là tiền đề khách quan nào?"
    assert decision["reason"] == "proposition_reference"

    compound = ConversationStateManager()
    compound.update(entities=["Dinh dưỡng"])
    compound_writer = ConversationStateQueryWriter(compound)
    decision = compound_writer.resolve_trace(SearchRequest(
        "Tại sao họ phản đối? Điều gì phù hợp với chế độ ăn uống của người Do Thái của họ?"
    ))
    assert decision["query"].startswith("Tại sao họ phản đối?")
    assert decision["reason"] == "multi_question_reference"


def test_query_writer_runs_through_existing_pipeline_planner_contract():
    manager = ConversationStateManager()
    manager.update(entities=["Clark Gable"])
    writer = ConversationStateQueryWriter(manager)
    retriever = Retriever()
    pipeline = RagPipeline(retriever, generator=Generator(), multihop_planner=writer)

    result = pipeline.answer(
        SearchRequest("vai nổi tiếng của ông ấy?"),
        authorize=lambda: {"child-1", "child-2"},
    )

    assert result["status"] == "answered"
    assert retriever.queries == [
        "vai nổi tiếng của ông ấy?",
        "Clark Gable: vai nổi tiếng của ông ấy?",
    ]
    assert result["trace"]["multi_hop"]["mode"] == "decompose"


def test_state_rewrite_marks_relation_chain_for_structured_synthesis():
    manager = ConversationStateManager()
    manager.update(entities=["Clark Gable"])
    writer = ConversationStateQueryWriter(manager)

    decision = writer.plan(SearchRequest(
        "Vợ của ông ấy nổi tiếng với vai nào?"
    ))

    assert decision.mode == "decompose"
    assert decision.queries == (
        "Clark Gable: Vợ của ông ấy nổi tiếng với vai nào?",
    )
    assert decision.requires_synthesis is True


def test_pipeline_routes_resolved_relation_chain_to_structured_answer_contract():
    manager = ConversationStateManager()
    manager.update(entities=["Clark Gable"])
    retriever = Retriever()
    pipeline = RagPipeline(
        retriever, generator=Generator(), answer_policy="baseline",
    )

    result = pipeline.answer(
        SearchRequest("Vợ của ông ấy nổi tiếng với vai nào?"),
        authorize=lambda: {"child-1", "child-2"},
        conversation_state=manager,
    )

    assert result["status"] == "answered"
    assert result["answer"] == "Rhett Butler [S2]"
    assert result["trace"]["answer_strategy"] == "generator:structured_synthesis"
    assert result["trace"]["query_understanding"]["changed"] is True


def test_conversation_aware_planner_uses_state_only_for_direct_follow_up():
    manager = ConversationStateManager()
    manager.update(entities=["Clark Gable"])
    writer = ConversationStateQueryWriter(manager)

    class NeverPlan:
        identity = {"version": "test-never-plan"}

        def plan(self, _request):
            raise AssertionError("a direct follow-up should not call the model hop planner")

    planner = ConversationAwareMultiHopPlanner(writer, NeverPlan())
    decision = planner.plan(SearchRequest("vai nổi tiếng của ông ấy?"))
    assert decision == MultiHopDecision(mode="decompose", queries=(
        "Clark Gable: vai nổi tiếng của ông ấy?",
    ))


def test_conversation_aware_planner_composes_state_with_a_real_relation_chain():
    manager = ConversationStateManager()
    manager.update(entities=["Clark Gable"])
    writer = ConversationStateQueryWriter(manager)
    model_planner = CallableMultiHopPlanner(
        lambda request: MultiHopDecision(
            mode="decompose", queries=("Vợ của Clark Gable nổi tiếng với vai nào?",)
        ) if "ông ấy" in request.query else MultiHopDecision(),
        identity={"version": "test-composed-planner"},
    )
    planner = ConversationAwareMultiHopPlanner(writer, model_planner)

    decision = planner.plan(SearchRequest("Vợ của ông ấy nổi tiếng với vai nào?"))

    assert decision == MultiHopDecision(mode="decompose", queries=(
        "Clark Gable: Vợ của ông ấy nổi tiếng với vai nào?",
        "Vợ của Clark Gable nổi tiếng với vai nào?",
    ), requires_synthesis=True)


def test_conversation_aware_planner_does_not_drop_state_synthesis_requirement():
    manager = ConversationStateManager()
    manager.update(entities=["Clark Gable"])
    writer = ConversationStateQueryWriter(manager)
    model_planner = CallableMultiHopPlanner(
        lambda _request: MultiHopDecision(),
        identity={"version": "test-direct-model-plan"},
    )

    decision = ConversationAwareMultiHopPlanner(writer, model_planner).plan(
        SearchRequest("Vợ của ông ấy nổi tiếng với vai nào?")
    )

    assert decision.mode == "decompose"
    assert decision.requires_synthesis is True


def test_pipeline_simple_conversation_skips_retrieval_and_citations():
    class SmallTalkGenerator(Generator):
        def generate(self, messages, schema):
            assert "casual message" in messages[0]["content"]
            return {"finish_reason": "stop", "usage": {"prompt_tokens": 7},
                    "text": json.dumps({"response": "Xin chào, mình có thể giúp gì cho bạn?"}, ensure_ascii=False)}

    retriever = Retriever()
    pipeline = RagPipeline(retriever, generator=SmallTalkGenerator())
    result = pipeline.answer(SearchRequest("Xin chào!"), authorize=lambda: {"child-1"})

    assert result["status"] == "answered"
    assert result["answer"] == "Xin chào, mình có thể giúp gì cho bạn?"
    assert result["claims"] == []
    assert result["evidence"] == []
    assert result["retrieval"]["ranked_child_ids"] == []
    assert result["trace"]["answer_strategy"] == "generator:conversation"
    assert retriever.queries == []
    assert not is_simple_conversation_query("Bảo hiểm xã hội là gì?")


def test_pipeline_accepts_per_conversation_state_and_updates_it_after_answer():
    manager = ConversationStateManager()
    manager.update(entities=["Clark Gable"])
    retriever = Retriever()
    pipeline = RagPipeline(retriever, generator=Generator())

    result = pipeline.answer(
        SearchRequest("Vai nổi tiếng của ông ấy là gì?"),
        authorize=lambda: {"child-1", "child-2"},
        conversation_state=manager,
    )

    assert result["status"] == "answered"
    assert retriever.queries == [
        "Vai nổi tiếng của ông ấy là gì?",
        "Clark Gable: Vai nổi tiếng của ông ấy là gì?",
    ]
    assert result["trace"]["conversation_state"]["status"] == "updated"
    assert result["trace"]["conversation_state"]["turn_count"] == 1
    assert manager.snapshot().summary == "Rhett Butler"
    assert manager.snapshot().entities == ("Rhett Butler",)
    assert ConversationStateQueryWriter(manager).rewrite(
        SearchRequest("Nhân vật đó do ai đóng?"),
    ) == "Rhett Butler: Nhân vật đó do ai đóng?"


def test_per_turn_state_overrides_a_planner_bound_to_another_conversation():
    stale = ConversationStateManager()
    stale.update(entities=["Clark Gable"])
    stale_planner = ConversationAwareMultiHopPlanner(
        ConversationStateQueryWriter(stale),
    )
    current = ConversationStateManager()
    current.update(summary="Rhett Butler")
    retriever = Retriever()
    pipeline = RagPipeline(
        retriever, generator=Generator(), multihop_planner=stale_planner,
    )

    pipeline.answer(
        SearchRequest("Nhân vật đó do ai đóng?"),
        authorize=lambda: {"child-1", "child-2"},
        conversation_state=current,
    )

    assert retriever.queries == [
        "Nhân vật đó do ai đóng?",
        "Rhett Butler: Nhân vật đó do ai đóng?",
    ]


def test_pipeline_clears_memory_when_its_source_is_no_longer_authorized():
    manager = ConversationStateManager()
    manager.update(
        summary="Clark Gable", entities=["Clark Gable"],
        retrieved_source_ids=["restricted-source"],
        retrieved_snippets=["Clark Gable là chồng của Carole Lombard."],
    )
    retriever = Retriever()
    pipeline = RagPipeline(retriever, generator=Generator())

    result = pipeline.answer(
        SearchRequest("Vai nổi tiếng của ông ấy là gì?"),
        authorize=lambda: {"child-1"},
        conversation_state=manager,
    )

    assert retriever.queries == ["Vai nổi tiếng của ông ấy là gì?"]
    assert result["trace"]["conversation_state"]["invalidated_previous_state"] is True
    assert manager.snapshot().retrieved_source_ids == ("child-1",)
    assert manager.snapshot().summary == "Rhett Butler"


def test_model_rewriter_caches_a_turn_and_falls_back_on_invalid_output():
    class RewriteGenerator:
        def __init__(self):
            self.calls = 0

        def generate(self, _messages, _schema):
            self.calls += 1
            if self.calls == 1:
                return {"finish_reason": "stop", "text": json.dumps({
                    "rewrite_required": True, "standalone_query": "Clark Gable còn ai nữa?"
                }, ensure_ascii=False)}
            return {"finish_reason": "stop", "text": "not-json"}

    manager = ConversationStateManager()
    manager.update(entities=["Clark Gable"], last_query="Clark Gable là ai?")
    generator = RewriteGenerator()
    writer = ModelConversationQueryWriter(generator, manager)
    request = SearchRequest("Còn ai nữa?")

    trace = writer.resolve_trace(request)
    assert trace["changed"] is True
    assert trace["reason"] == "model_rewrite"
    decision = writer.plan(request)
    assert decision.mode == "decompose"
    assert decision.queries == ("Clark Gable còn ai nữa?",)
    assert generator.calls == 1

    manager.update(increment_turn=True)
    fallback = writer.resolve_trace(request)
    assert fallback["query"] == request.query
    assert fallback["changed"] is False
    assert fallback["reason"] == "rewrite_error"


def test_pipeline_model_rewriter_preserves_original_and_resolved_retrieval():
    class Rewriter(ModelConversationQueryRewriter, Generator):
        def __init__(self):
            self.calls = 0
            self.identity = {"version": "test-model-rewriter"}

        def __call__(self, state_manager):
            self.calls += 1
            return ModelConversationQueryWriter(self, state_manager)

        def generate(self, messages, schema):
            if "standalone_query" in schema.get("properties", {}):
                return {"finish_reason": "stop", "text": json.dumps({
                    "rewrite_required": True, "standalone_query": "Clark Gable còn ai nữa?"
                }, ensure_ascii=False)}
            return super().generate(messages, schema)

    manager = ConversationStateManager()
    manager.update(entities=["Clark Gable"], last_query="Clark Gable là ai?")
    retriever = Retriever()
    rewriter = Rewriter()
    pipeline = RagPipeline(
        retriever, generator=rewriter, conversation_query_rewriter=rewriter,
    )
    request = SearchRequest("Còn ai nữa?")
    result = pipeline.answer(
        request, authorize=lambda: {"child-1", "child-2"}, conversation_state=manager,
    )

    assert result["status"] == "answered"
    assert retriever.queries == [request.query, "Clark Gable còn ai nữa?"]
    assert rewriter.calls == 1

    stateless = RagPipeline(Retriever(), generator=rewriter, conversation_query_rewriter=rewriter)
    stateless.answer(request, authorize=lambda: {"child-1", "child-2"})
    assert rewriter.calls == 1
