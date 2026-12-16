import json
import threading
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, ClassVar, Literal
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import httpx
import jwt
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError
from rag.generation.tasks.quiz.knowledge_units import KnowledgeUnit
from sqlalchemy import select

from app.config import Settings
from app.integrations.core_client import ClassAction, CoreClient
from app.integrations.document_client import GrantSnapshot, HttpDocumentClient
from app.integrations.learning_client import HttpLearningClient
from app.main import create_app
from app.modules.quiz import service as quiz_service
from app.modules.quiz.models import DraftStatus, QuizItemDraft, QuizJob, QuizUnitFactCache
from app.modules.quiz.router import JobView

JWT_SECRET = "exam-blueprint-test-jwt-secret-0001"
LEVELS = ("biet", "hieu", "van_dung")
PAPER_ITEM_KEYS = {
    "idempotency_key",
    "item",
    "level",
    "generated_by",
    "edited_after_generation",
    "provenance",
    "sources",
    "section_key",
    "group_id",
    "cognitive_level",
    "topic",
    "topic_path",
    "points",
    "answer_format",
    "lock_option_order",
}


# Mirrors of Learning's internal import contract (services/learning/.../internal/schemas.py
# and assessment ExamSectionConfig / MatrixSnapshotRow); both forbid unknown fields.
# They keep this test self-contained; the authoritative check is Learning's
# tests/test_cross_service_wire.py::test_ai_exam_paper_export_and_bank_coverage_wire,
# which sends AI's real paper to Learning's real import endpoint.
class _PaperItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    idempotency_key: UUID
    item: dict[str, Any]
    level: str = Field(min_length=1, max_length=100)
    generated_by: Literal["AI"]
    edited_after_generation: StrictBool
    provenance: dict[str, Any]
    sources: list[dict[str, Any]]
    section_key: str | None = Field(default=None, max_length=32)
    group_id: str | None = Field(default=None, max_length=100)
    cognitive_level: Literal["biet", "hieu", "van_dung"] | None = None
    topic: str = Field(default="", max_length=200)
    topic_path: str = Field(default="", max_length=255)
    points: float = Field(default=1.0, gt=0, le=9999.99)
    answer_format: Literal["text", "thpt_4char_numeric"] | None = None
    lock_option_order: StrictBool = False


class _PaperRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    class_id: UUID
    school_id: UUID
    idempotency_key: UUID
    approved_by: UUID
    target_kind: Literal["ASSESSMENT", "PRACTICE"] = "ASSESSMENT"
    title: str = Field(min_length=1, max_length=255)
    topic: str = Field(default="", max_length=200)
    code: str = Field(default="", max_length=64)
    exam_format: Literal["STANDARD", "THPT_2025", "HYBRID"] = "THPT_2025"
    paper_header: dict[str, Any] | None = None
    sections: list[dict[str, Any]] = Field(default_factory=list, max_length=10)
    question_groups: list[dict[str, Any]] = Field(default_factory=list, max_length=50)
    matrix_snapshot: list[dict[str, Any]] = Field(default_factory=list, max_length=200)
    scoring_rules: dict[str, Any] = Field(default_factory=dict)
    duration_minutes: int = Field(default=50, gt=0, le=525600)
    items: list[_PaperItem] = Field(min_length=1, max_length=100)


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(min_length=1, max_length=32)
    title: str = Field(min_length=1, max_length=255)
    instruction: str = Field(default="", max_length=1000)
    item_type: Literal[
        "single_choice", "multiple_choice", "true_false", "short_answer", "short_essay", "mixed"
    ] = "mixed"
    points_per_item: float | None = Field(default=None, gt=0, le=9999.99)
    shuffle_items: bool = True
    shuffle_options: bool = True


class _MatrixRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    topic: str = Field(min_length=1, max_length=255)
    section_key: str = Field(min_length=1, max_length=32)
    cognitive_level: Literal["biet", "hieu", "van_dung"]
    count: int = Field(ge=0, le=200)
    points: float = Field(ge=0, le=9999.99)


def _token(user_id, roles):
    now = datetime.now(UTC)
    return jwt.encode(
        {
            "sub": str(user_id),
            "roles": list(roles),
            "session_version": 1,
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=15)).timestamp()),
        },
        JWT_SECRET,
        algorithm="HS256",
    )


def _setup_app(sqlite_db):
    school_id, class_id = uuid4(), uuid4()
    teacher_id, student_id = uuid4(), uuid4()
    doc_id, version_id = uuid4(), uuid4()
    bank_item_id = uuid4()
    state = {"current_role": "LECTURER", "grant_active": True}
    coverage_calls: list[dict] = []
    paper_imports: list[dict] = []
    paper_errors: list[str] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/internal/v1/auth/introspect":
            uid = teacher_id if state["current_role"] == "LECTURER" else student_id
            return httpx.Response(
                200,
                json={
                    "active": True,
                    "user": {
                        "id": str(uid),
                        "school_id": str(school_id),
                        "roles": [state["current_role"]],
                        "status": "ACTIVE",
                    },
                },
            )
        if path == f"/api/v1/classes/{class_id}":
            return httpx.Response(
                200,
                json={
                    "id": str(class_id),
                    "school_id": str(school_id),
                    "status": "ACTIVE",
                    "grade_level": 10,
                    "teaching_role": "PRIMARY",
                },
            )
        if path == f"/internal/v1/classes/{class_id}/access":
            uid = request.url.params["user_id"]
            action = request.url.params["action"]
            allowed = (
                uid == str(teacher_id) and action == ClassAction.PARTICIPATE_CURRENT_CLASS.value
            )
            return httpx.Response(
                200,
                json={
                    "allowed": allowed,
                    "class_id": str(class_id),
                    "user_id": uid,
                    "action": action,
                    "school_id": str(school_id),
                    "class_status": "ACTIVE",
                    "teaching_role": "PRIMARY" if allowed else None,
                },
            )
        if path == f"/internal/v1/classes/{class_id}/documents/active-grants":
            grants = (
                [
                    {
                        "document_id": str(doc_id),
                        "document_version_id": str(version_id),
                        "source_id": "textbook",
                    }
                ]
                if state["grant_active"]
                else []
            )
            return httpx.Response(
                200, json={"class_id": str(class_id), "school_id": str(school_id), "grants": grants}
            )
        if path == "/internal/v1/bank/coverage" and request.method == "POST":
            body = json.loads(request.content)
            coverage_calls.append(body)
            assert set(body) == {"school_id", "class_id", "limit_recent_texts"}
            return httpx.Response(
                200,
                json={
                    "school_id": body["school_id"],
                    "class_id": body["class_id"],
                    "total_items": 4,
                    "by_type": {"single_choice": 3, "true_false": 1},
                    "by_topic_type": [
                        {"topic": "Chương 1", "type": "single_choice", "count": 3},
                        {"topic": "Chương 1", "type": "true_false", "count": 1},
                    ],
                    "recent_texts": [
                        {
                            "item_id": str(bank_item_id),
                            "text": "Câu hỏi cũ trong ngân hàng đề về sinh học tế bào.",
                        }
                    ],
                },
            )
        if path == "/internal/v1/exam-papers/import" and request.method == "POST":
            body = json.loads(request.content)
            paper_imports.append({"body": body, "key": request.headers["Idempotency-Key"]})
            try:
                _PaperRequest.model_validate(body)
                for section in body["sections"]:
                    _Section.model_validate(section)
                for row in body["matrix_snapshot"]:
                    _MatrixRow.model_validate(row)
            except ValidationError as exc:
                paper_errors.append(str(exc))
                return httpx.Response(422, json={"error": "VALIDATION_ERROR"})
            assert request.headers["Idempotency-Key"] == body["idempotency_key"]
            return httpx.Response(
                201,
                json={
                    "class_id": body["class_id"],
                    "school_id": body["school_id"],
                    "idempotency_key": body["idempotency_key"],
                    "activity_id": str(uuid5(NAMESPACE_URL, "activity:" + body["idempotency_key"])),
                    "version_id": str(uuid5(NAMESPACE_URL, "version:" + body["idempotency_key"])),
                    "target_kind": body["target_kind"],
                    "question_count": len(body["items"]),
                    "learning_item_ids": [
                        str(uuid5(NAMESPACE_URL, "item:" + item["idempotency_key"]))
                        for item in body["items"]
                    ],
                },
            )
        return httpx.Response(404)

    settings = Settings(
        core_service_key="core-key",
        core_api_url="http://core.test",
        document_mode="http",
        document_api_url="http://document.test",
        document_service_key="doc-key",
        learning_mode="http",
        learning_api_url="http://learning.test",
        learning_service_key="learn-key",
        learning_quiz_export_path="/internal/test/export",
        ai_inline_quiz_execution=True,
    )
    app = create_app(settings)
    http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    return SimpleNamespace(
        app=app,
        settings=settings,
        http=http,
        school_id=school_id,
        class_id=class_id,
        teacher_id=teacher_id,
        student_id=student_id,
        version_id=version_id,
        bank_item_id=bank_item_id,
        state=state,
        coverage_calls=coverage_calls,
        paper_imports=paper_imports,
        paper_errors=paper_errors,
        teacher_headers={"Authorization": f"Bearer {_token(teacher_id, ('LECTURER',))}"},
        student_headers={"Authorization": f"Bearer {_token(student_id, ('STUDENT',))}"},
    )


def _attach(ctx, sqlite_db) -> None:
    # The lifespan replaces these; restore the mocked dependencies.
    ctx.app.state.database = sqlite_db
    ctx.app.state.core = CoreClient(ctx.http, ctx.settings)
    ctx.app.state.document = HttpDocumentClient(ctx.http, ctx.settings)
    ctx.app.state.learning = HttpLearningClient(ctx.http, ctx.settings)


class _FactGenerator:
    """LLM stand-in for fact extraction: one grounded fact per unit, levels in rotation."""

    context_tokens = 4096
    identity: ClassVar[dict] = {"model_sha256": "f" * 64, "build_info": "fake-build"}

    def __init__(self):
        self.calls: list[dict] = []
        self._lock = threading.Lock()
        self._facts = 0

    def count_messages(self, messages):
        return sum(len(m["content"]) for m in messages) // 4 + 16

    def generate(self, messages, schema, *, profile, max_new_tokens, seed):
        payload = json.loads(messages[-1]["content"])
        with self._lock:
            self.calls.append(payload)
            index = self._facts
            if payload["task"] == "quiz.fact_extract":
                self._facts += 1
        if payload["task"] != "quiz.fact_extract":
            # Items are stubbed; any other model call returns an empty object.
            return {
                "text": "{}",
                "finish_reason": "stop",
                "usage": {"prompt_tokens": 10, "completion_tokens": 2},
                "seconds": 0.01,
            }
        quotes: list[str] = []

        def walk(node):
            if isinstance(node, dict):
                if "enum" in node and node.get("maxLength") == 160:
                    quotes.extend(node["enum"])
                for value in node.values():
                    walk(value)
            elif isinstance(node, list):
                for value in node:
                    walk(value)

        walk(schema)
        quote = next(q for q in quotes if "Nội dung bài" in q)
        out = {
            "facts": [
                {
                    "statement": quote,
                    "kind": "definition",
                    "level_hint": LEVELS[index % len(LEVELS)],
                    "quotes": [{"id": "S1", "quote": quote}],
                }
            ]
        }
        return {
            "text": json.dumps(out, ensure_ascii=False),
            "finish_reason": "stop",
            "usage": {"prompt_tokens": 100, "completion_tokens": 20},
            "seconds": 0.01,
        }

    def fact_calls(self) -> int:
        return sum(1 for call in self.calls if call["task"] == "quiz.fact_extract")


_TOPICS = (
    "cấu trúc tế bào nhân thực",
    "chức năng của màng sinh chất",
    "quá trình hô hấp tế bào",
    "vai trò của enzyme",
    "quá trình quang hợp",
    "chu kì tế bào và nguyên phân",
)


def _build_units(version_id) -> list[KnowledgeUnit]:
    from rag.generation.tasks.quiz.knowledge_units import build_knowledge_units

    records = []
    for i, topic in enumerate(_TOPICS):
        text = (
            f"Nội dung bài {i} trình bày {topic}. "
            "Khái niệm được trình bày bằng lời văn đầy đủ, có ví dụ minh hoạ và giải thích rõ "
            "ràng để học sinh dễ ghi nhớ khi ôn tập cuối học kì."
        )
        records.append(
            {
                "id": f"r-{i}",
                "source_id": "textbook",
                "section_path": ["Chương 1", f"Bài {i + 1}"],
                "text": text,
                "source_spans": [
                    {
                        "start": 0,
                        "end": len(text),
                        "source_start": i * 400,
                        "source_end": i * 400 + len(text),
                        "block_id": f"b-{i}",
                        "section_id": f"s{i}",
                    }
                ],
            }
        )
    units = build_knowledge_units(
        records,
        count_tokens=lambda text: len(text) // 4 + 1,
        max_tokens=400,
        document_version_of=lambda _record: str(version_id),
    )
    assert len(units) == len(_TOPICS)
    return units


_EVIDENCE = [{"source_id": "textbook", "source_spans": [[0, 40]], "quote": "Nội dung bài"}]


def _item_for(slot_type: str, text: str) -> dict:
    if slot_type == "single_choice":
        return {
            "type": "single_choice",
            "stem": f"{text} Phát biểu nào đúng?",
            "correct_answer": f"Đáp án đúng về {text}",
            "distractors": [
                {"text": f"Phương án nhiễu {n} về {text}", "misconception": "nhầm khái niệm"}
                for n in range(1, 4)
            ],
            "explanation": "Theo nội dung bài học.",
            "evidence": list(_EVIDENCE),
        }
    if slot_type == "true_false_4":
        return {
            "type": "true_false_4",
            "context": f"Bối cảnh: {text}",
            "statements": [
                {"text": f"Mệnh đề {label} liên quan {text}", "truth": n % 2 == 0,
                 "evidence": list(_EVIDENCE)}
                for n, label in enumerate("abcd")
            ],
            "explanation": "Xét từng mệnh đề.",
        }
    if slot_type == "short_answer":
        return {
            "type": "short_answer",
            "stem": f"Tính giá trị liên quan {text}.",
            "answer": {"kind": "number", "value": "1.25"},
            "explanation": "Áp dụng công thức trong bài.",
            "evidence": list(_EVIDENCE),
        }
    return {
        "type": "short_essay",
        "stem": f"Trình bày và giải thích {text}.",
        "rubric": "Nêu đúng khái niệm (0.5đ); giải thích (1.0đ).",
        "evidence": list(_EVIDENCE),
    }


class _ItemStub:
    """Deterministic per-slot item generation (facts still come from the real extractor)."""

    def __init__(self):
        self.calls: list[dict] = []
        self._lock = threading.Lock()

    def __call__(self, _pipeline, _spec, slot, unit, facts, *, job_id, seed=None,
                 instruction=None, **_kw):
        with self._lock:
            self.calls.append({"slot": dict(slot), "instruction": instruction})
            serial = len(self.calls)
        text = f"{unit.section_path[-1]} lần {serial} ({slot['slot_id']})"
        if instruction:
            text = f"{text} [{instruction}]"
        return {
            "id": f"draft-{job_id}-{slot['slot_id']}",
            "job_id": job_id,
            "slot_id": slot["slot_id"],
            "row_index": slot.get("row_index"),
            "section_key": slot.get("section_key"),
            "points": slot.get("points"),
            "answer_format": slot.get("answer_format"),
            "type": slot["type"],
            "level": slot["level"],
            "source": slot.get("source", "theory"),
            "form_index": int(slot.get("form_index") or 1),
            "ku_id": unit.id,
            "fact_ids": list(slot["fact_ids"]),
            "seed": slot["seed"] if seed is None else seed,
            "attempts": 1,
            "flags": [],
            "item": _item_for(slot["type"], text),
            "error_code": None,
            "provenance": {"task": f"quiz.item.{slot['type']}", "task_version": "stub-1"},
            "generation_records": [],
            "status": "PASSED",
        }


def _job_request(version_id, *, blueprint=None) -> dict:
    return {
        "purpose": "ASSESSMENT_DRAFT",
        "subject": "Sinh học",
        "scope": [{"document_version_id": str(version_id)}],
        "job_mode": "THPT_EXAM",
        "blueprint": blueprint,
        "matrix": [
            {"section": "Chương 1", "type": "single_choice", "level": "biet", "count": 2,
             "section_key": "PART_1", "points": 0.25},
            {"section": "Chương 1", "type": "true_false_4", "level": "hieu", "count": 1,
             "section_key": "PART_2", "points": 1.0},
            {"section": "Chương 1", "type": "short_answer", "level": "van_dung", "count": 1,
             "section_key": "PART_3", "points": 0.5, "answer_format": "thpt_4char_numeric"},
            {"section": "Chương 1", "type": "short_essay", "level": "van_dung", "count": 1,
             "section_key": "PART_4", "points": 1.5},
        ],
    }


def test_presets_endpoint_lists_thpt_2025_presets_for_teachers_only(sqlite_db):
    ctx = _setup_app(sqlite_db)
    with TestClient(ctx.app) as client:
        _attach(ctx, sqlite_db)
        url = f"/api/v1/classes/{ctx.class_id}/quiz/presets"
        resp = client.get(url, headers=ctx.teacher_headers)
        assert resp.status_code == 200, resp.text
        presets = {preset["id"]: preset for preset in resp.json()}
        assert set(presets) == {"thpt_2025_toan", "thpt_2025_khtn", "thpt_2025_khxh", "hybrid_70_30"}
        assert presets["thpt_2025_toan"]["total_items"] == 22
        assert presets["hybrid_70_30"]["sections"][-1]["item_type"] == "short_essay"

        ctx.state["current_role"] = "STUDENT"
        assert client.get(url, headers=ctx.student_headers).status_code == 403
        client.portal.call(ctx.http.aclose)


def test_thpt_exam_flow_fact_cache_preflight_cell_regenerate_and_paper_export(
    sqlite_db, monkeypatch
):
    from rag.generation.pipeline import GroundedTaskPipeline
    from rag.generation.runtime.scheduler import SlotScheduler

    ctx = _setup_app(sqlite_db)
    units = _build_units(ctx.version_id)
    monkeypatch.setattr(quiz_service, "load_quiz_units", lambda *_a, **_kw: units)
    generator = _FactGenerator()
    pipeline = GroundedTaskPipeline(generator, scheduler=SlotScheduler(4))
    items = _ItemStub()
    monkeypatch.setattr(quiz_service.rag_job, "generate_item", items)
    bank_texts_seen: list[list] = []
    real_run_job = quiz_service.run_job

    def spy_run_job(*args, **kwargs):
        bank_texts_seen.append(list(kwargs.get("bank_texts") or []))
        return real_run_job(*args, **kwargs)

    monkeypatch.setattr(quiz_service, "run_job", spy_run_job)
    blueprint = {"preset_id": "thpt_2025_toan", "duration_minutes": 90}
    base = f"/api/v1/classes/{ctx.class_id}/quiz"

    with TestClient(ctx.app) as client:
        _attach(ctx, sqlite_db)
        runtime = ctx.app.state.runtime
        monkeypatch.setattr(runtime, "pipeline", lambda: pipeline)
        headers = ctx.teacher_headers

        # Pre-flight before any extraction: every row needs LLM fact extraction.
        preflight_body = {**_job_request(ctx.version_id), "include_bank_coverage": True}
        preflight_body.pop("blueprint")
        before = client.post(f"{base}/preflight", headers=headers, json=preflight_body)
        assert before.status_code == 200, before.text
        report = before.json()
        assert [row["status"] for row in report["rows"]] == ["uncached"] * 4
        assert report["summary"]["ready_to_generate"] is True
        assert report["summary"]["bank_total_items"] == 4
        assert report["summary"]["bank_coverage_available"] is True
        assert report["rows"][0]["bank_candidates"] == 3
        assert report["rows"][1]["bank_candidates"] == 1
        assert report["rows"][0]["section_key"] == "PART_1"
        assert report["summary"]["total_points"] == 3.5
        assert generator.fact_calls() == 0

        # Job 1 extracts facts, generates all four THPT parts and stores the exam critic.
        job1 = client.post(
            f"{base}/jobs", headers=headers, json=_job_request(ctx.version_id, blueprint=blueprint)
        )
        assert job1.status_code == 202, job1.text
        job1_id = job1.json()["id"]
        status = client.get(f"{base}/jobs/{job1_id}", headers=headers).json()
        assert status["status"] == "COMPLETED", status
        assert status["job_mode"] == "THPT_EXAM"
        assert status["blueprint"] == blueprint
        critic = status["exam_critic"]
        assert critic["counts_by_section"] == {"PART_1": 2, "PART_2": 1, "PART_3": 1, "PART_4": 1}
        assert critic["total_points"] == 3.5
        first_job_extractions = generator.fact_calls()
        assert first_job_extractions == len(units)
        assert any(
            draft_id == f"bank:{ctx.bank_item_id}" for draft_id, _ in bank_texts_seen[-1]
        ), "Learning bank texts must reach near-duplicate detection"
        listed = client.get(f"{base}/jobs", headers=headers).json()
        assert listed[0]["job_mode"] == "THPT_EXAM" and listed[0]["exam_critic"] is not None

        drafts = client.get(f"{base}/jobs/{job1_id}/items", headers=headers).json()
        assert [d["slot_id"] for d in drafts] == ["r0-0", "r0-1", "r1-0", "r2-0", "r3-0"]
        by_slot = {d["slot_id"]: d for d in drafts}
        assert by_slot["r0-1"]["row_index"] == 0 and by_slot["r0-1"]["points"] == 0.25
        assert by_slot["r1-0"]["section_key"] == "PART_2"
        assert by_slot["r2-0"]["answer_format"] == "thpt_4char_numeric"
        assert by_slot["r3-0"]["item"]["type"] == "short_essay"

        with sqlite_db.SessionLocal() as session:
            cached_rows = session.scalars(select(QuizUnitFactCache)).all()
            assert len(cached_rows) == len(units)
            assert {row.ku_id for row in cached_rows} == {unit.id for unit in units}
            for row in cached_rows:
                assert row.document_version_id == ctx.version_id
                assert row.extractor_version == "quiz-fact-extract-1"
                assert row.is_exercise is False
                assert row.section_path_json[0] == "Chương 1"
                assert len(row.facts_json) == 1
                assert sum(row.level_counts_json.values()) == 1
            totals = {level: 0 for level in LEVELS}
            for row in cached_rows:
                for level, count in row.level_counts_json.items():
                    totals[level] += count
            assert totals == {"biet": 2, "hieu": 2, "van_dung": 2}

        # A fresh process has an empty in-memory cache: the persistent cache must answer.
        runtime._quiz_facts.clear()
        runtime._quiz_fact_versions.clear()
        after = client.post(f"{base}/preflight", headers=headers, json=preflight_body)
        assert after.status_code == 200, after.text
        assert [row["status"] for row in after.json()["rows"]] == ["ok"] * 4
        assert after.json()["summary"]["cached_units_total"] == len(units)

        runtime._quiz_facts.clear()
        runtime._quiz_fact_versions.clear()
        job2 = client.post(f"{base}/jobs", headers=headers, json=_job_request(ctx.version_id))
        assert job2.status_code == 202, job2.text
        status2 = client.get(f"{base}/jobs/{job2.json()['id']}", headers=headers).json()
        assert status2["status"] == "COMPLETED", status2
        assert status2["blueprint"] is None
        assert generator.fact_calls() == first_job_extractions, "job 2 must not call the LLM"

        # Cell regeneration skips reviewed drafts and only touches the requested row.
        accepted = client.post(
            f"{base}/items/{by_slot['r0-0']['id']}/review",
            headers=headers,
            json={"decision": "accept"},
        )
        assert accepted.status_code == 200, accepted.text
        regen = client.post(
            f"{base}/jobs/{job1_id}/cells/0/regenerate",
            headers=headers,
            json={"instruction": "Dùng ví dụ thực tế"},
        )
        assert regen.status_code == 200, regen.text
        regenerated = regen.json()
        assert [d["slot_id"] for d in regenerated] == ["r0-1"]
        assert regenerated[0]["regenerations"] == 1
        assert regenerated[0]["section_key"] == "PART_1"
        assert regenerated[0]["points"] == 0.25
        assert "[Dùng ví dụ thực tế]" in regenerated[0]["item"]["stem"]
        assert generator.fact_calls() == first_job_extractions
        assert (
            client.post(f"{base}/jobs/{job1_id}/cells/9/regenerate", headers=headers).status_code
            == 404
        )
        assert (
            client.post(f"{base}/jobs/{uuid4()}/cells/0/regenerate", headers=headers).status_code
            == 404
        )
        with sqlite_db.SessionLocal() as session:
            kept = session.get(QuizItemDraft, UUID(by_slot["r0-0"]["id"]))
            assert kept.status == DraftStatus.ACCEPTED
            assert kept.item_json["stem"] == by_slot["r0-0"]["item"]["stem"]

        # Rule D1: drafts the teacher has not approved never leave the AI service.
        export_url = f"{base}/jobs/{job1_id}/export-paper"
        unreviewed = client.post(
            export_url, headers=headers, json={"draft_ids": [by_slot["r0-1"]["id"]]}
        )
        assert unreviewed.status_code == 422
        assert (
            client.post(export_url, headers=headers, json={"draft_ids": [str(uuid4())]}).status_code
            == 404
        )
        assert client.post(export_url, headers=headers, json={"bogus": 1}).status_code == 422
        assert ctx.paper_imports == []

        others = [by_slot[slot]["id"] for slot in ("r0-1", "r1-0", "r2-0", "r3-0")]
        batch = client.post(
            f"{base}/jobs/{job1_id}/review-batch",
            headers=headers,
            json={"draft_ids": others, "decision": "accept"},
        )
        assert batch.status_code == 200 and batch.json()["updated"] == 4, batch.text
        assert (
            client.post(f"{base}/jobs/{job1_id}/cells/0/regenerate", headers=headers).status_code
            == 409
        )

        # Rules B6/B7: a revoked source blocks the paper (fail closed).
        ctx.state["grant_active"] = False
        revoked = client.post(export_url, headers=headers, json={"title": "Đề giữa kỳ"})
        assert revoked.status_code == 403
        assert ctx.paper_imports == []
        ctx.state["grant_active"] = True

        exported = client.post(
            export_url,
            headers=headers,
            json={"title": "Đề giữa kỳ", "code": "101", "target_kind": "ASSESSMENT"},
        )
        assert exported.status_code == 200, exported.text
        assert ctx.paper_errors == []
        receipt = exported.json()
        assert receipt["question_count"] == 5
        assert receipt["target_kind"] == "ASSESSMENT"

        paper = ctx.paper_imports[-1]["body"]
        assert paper["approved_by"] == str(ctx.teacher_id)
        assert paper["title"] == "Đề giữa kỳ" and paper["code"] == "101"
        assert paper["exam_format"] == "THPT_2025"
        assert paper["duration_minutes"] == 90
        assert [s["key"] for s in paper["sections"]] == ["PART_1", "PART_2", "PART_3", "PART_4"]
        assert [s["item_type"] for s in paper["sections"]] == [
            "single_choice",
            "true_false",
            "short_answer",
            "short_essay",
        ]
        assert paper["sections"][0]["points_per_item"] == 0.25
        assert all(set(item) <= PAPER_ITEM_KEYS for item in paper["items"])
        ordered_ids = [by_slot[s]["id"] for s in ("r0-0", "r0-1", "r1-0", "r2-0", "r3-0")]
        assert [item["idempotency_key"] for item in paper["items"]] == ordered_ids
        assert [item["section_key"] for item in paper["items"]] == [
            "PART_1",
            "PART_1",
            "PART_2",
            "PART_3",
            "PART_4",
        ]
        assert [item["points"] for item in paper["items"]] == [0.25, 0.25, 1.0, 0.5, 1.5]
        assert paper["items"][3]["answer_format"] == "thpt_4char_numeric"
        assert paper["items"][2]["cognitive_level"] == "hieu"
        assert paper["items"][0]["topic"] == "Chương 1"
        assert all(item["sources"] for item in paper["items"])
        assert "evidence" not in paper["items"][0]["item"]
        assert sum(row["count"] for row in paper["matrix_snapshot"]) == 5

        with sqlite_db.SessionLocal() as session:
            for draft_id, learning_item_id in zip(
                ordered_ids, receipt["learning_item_ids"], strict=True
            ):
                row = session.get(QuizItemDraft, UUID(draft_id))
                assert row.status == DraftStatus.EXPORTED
                assert row.learning_item_id == UUID(learning_item_id)

        # Retrying the same export reuses the same idempotency key (Learning replays).
        again = client.post(
            export_url,
            headers=headers,
            json={"title": "Đề giữa kỳ", "code": "101", "target_kind": "ASSESSMENT"},
        )
        assert again.status_code == 200, again.text
        assert again.json() == receipt
        assert ctx.paper_imports[-1]["key"] == ctx.paper_imports[-2]["key"]

        ctx.state["current_role"] = "STUDENT"
        assert client.post(export_url, headers=ctx.student_headers, json={}).status_code == 403
        client.portal.call(ctx.http.aclose)


def _unit(
    version_id: UUID,
    unit_id: str = "ku-cache-1",
    text: str = "Một hình vuông có bốn cạnh bằng nhau và bốn góc vuông.",
) -> KnowledgeUnit:
    return KnowledgeUnit(
        id=unit_id,
        document_version_id=str(version_id),
        source_id="textbook",
        section_path=("Chương 2", "Bài 3"),
        text=text,
        record={"source_id": "textbook"},
        token_count=12,
    )


def test_persistent_fact_cache_upsert_is_idempotent_and_key_checked(sqlite_db):
    version_id = uuid4()
    unit = _unit(version_id)
    key = quiz_service._fact_key(unit, use_sentence_ids=False)
    facts = [
        {"id": "f1", "statement": "Hình vuông có bốn cạnh bằng nhau", "level_hint": "biet",
         "task_version": "quiz-fact-extract-1"},
        {"id": "f2", "statement": "Hình vuông có bốn góc vuông", "level_hint": "hieu",
         "task_version": "quiz-fact-extract-1"},
    ]
    with sqlite_db.SessionLocal.begin() as session:
        written = quiz_service._upsert_persistent_fact_cache(
            session, {key: unit}, {key: facts}, use_sentence_ids=False
        )
        assert written == 1
    with sqlite_db.SessionLocal.begin() as session:
        assert (
            quiz_service._upsert_persistent_fact_cache(
                session, {key: unit}, {key: facts}, use_sentence_ids=False
            )
            == 0
        )
        # Facts filed under a key of another extractor family are refused.
        sentence_key = quiz_service._fact_key(unit, use_sentence_ids=True)
        assert sentence_key != key
        assert (
            quiz_service._upsert_persistent_fact_cache(
                session, {sentence_key: unit}, {sentence_key: facts}, use_sentence_ids=False
            )
            == 0
        )
    with sqlite_db.SessionLocal.begin() as session:
        assert (
            quiz_service._upsert_persistent_fact_cache(
                session, {key: unit}, {key: facts[:1]}, use_sentence_ids=False
            )
            == 1
        )
    with sqlite_db.SessionLocal() as session:
        loaded = quiz_service._load_persistent_fact_cache(session, {key, "missing:key"})
        assert loaded == {key: facts[:1]}
        row = session.scalars(select(QuizUnitFactCache)).one()
        assert row.document_version_id == version_id
        assert row.level_counts_json == {"biet": 1, "hieu": 0, "van_dung": 0}
        assert row.section_path_json == ["Chương 2", "Bài 3"]

    # Empty results of short units are cached too, labelled by the key's extractor family.
    empty_unit = _unit(version_id, "ku-cache-2")
    empty_key = quiz_service._fact_key(empty_unit, use_sentence_ids=False)
    with sqlite_db.SessionLocal.begin() as session:
        quiz_service._upsert_persistent_fact_cache(
            session, {empty_key: empty_unit}, {empty_key: []}, use_sentence_ids=False
        )
    with sqlite_db.SessionLocal() as session:
        row = session.scalars(
            select(QuizUnitFactCache).where(QuizUnitFactCache.cache_key == empty_key)
        ).one()
        assert row.extractor_version == empty_key.split(":", 1)[0]
        assert row.facts_json == []


def test_empty_facts_of_a_content_rich_unit_are_never_shared(sqlite_db):
    """One weak extraction must not hide a prose unit from every later job."""
    version_id = uuid4()
    rich = _unit(version_id, "ku-rich", text="Hình vuông là tứ giác có bốn cạnh bằng nhau. " * 6)
    assert quiz_service.is_content_rich(rich)
    key = quiz_service._fact_key(rich, use_sentence_ids=False)
    with sqlite_db.SessionLocal.begin() as session:
        written = quiz_service._upsert_persistent_fact_cache(
            session, {key: rich}, {key: []}, use_sentence_ids=False
        )
        assert written == 0
    with sqlite_db.SessionLocal() as session:
        assert session.scalar(select(QuizUnitFactCache.id)) is None

    # A row stored before this rule, or an empty result held in this process, is a miss.
    with sqlite_db.SessionLocal.begin() as session:
        session.add(
            QuizUnitFactCache(
                cache_key=key,
                document_version_id=version_id,
                ku_id=rich.id,
                extractor_version=key.split(":", 1)[0],
                facts_json=[],
                level_counts_json={"biet": 0, "hieu": 0, "van_dung": 0},
                section_path_json=list(rich.section_path),
            )
        )
    runtime = SimpleNamespace(snapshot_quiz_facts=lambda keys: {k: [] for k in keys})
    assert quiz_service._cached_facts_for(sqlite_db, runtime, [rich], use_sentence_ids=False) == {}
    short = _unit(version_id, "ku-short")
    short_key = quiz_service._fact_key(short, use_sentence_ids=False)
    assert quiz_service._cached_facts_for(
        sqlite_db, runtime, [short], use_sentence_ids=False
    ) == {short_key: []}


def test_draft_view_defaults_layout_for_rows_saved_before_blueprints():
    scope = GrantSnapshot(class_id=uuid4(), school_id=uuid4(), grants=())
    legacy = QuizItemDraft(
        id=uuid4(),
        quiz_job_id=uuid4(),
        slot_id="r3-1",
        status=DraftStatus.PASSED,
        level="biet",
        item_json=None,
        slot_meta_json={"type": "single_choice", "flags": []},
    )
    view = quiz_service._draft_view(legacy, scope)
    assert view["row_index"] == 3
    assert view["section_key"] is None and view["points"] is None
    assert view["answer_format"] is None

    job = QuizJob(
        school_id=uuid4(),
        class_id=uuid4(),
        requested_by=uuid4(),
        spec_json={},
    )
    job.id = uuid4()
    job.status = "QUEUED"
    job.completed_items = 0
    job.total_items = 1
    job.created_at = job.updated_at = datetime.now(UTC)
    rendered = JobView.model_validate(job)
    assert rendered.job_mode == "QUICK_QUIZ"
    assert rendered.blueprint is None and rendered.exam_critic is None


def test_list_quiz_sources_returns_class_and_teacher_library_and_forbids_students(sqlite_db):
    ctx = _setup_app(sqlite_db)
    lib_doc_id, lib_ver_id = uuid4(), uuid4()

    def upstream_with_items(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == f"/internal/v1/classes/{ctx.class_id}/documents/active-grants":
            assert request.url.params.get("owner_user_id") == str(ctx.teacher_id)
            return httpx.Response(
                200,
                json={
                    "class_id": str(ctx.class_id),
                    "items": [
                        {
                            "document_id": str(uuid4()),
                            "school_id": str(ctx.school_id),
                            "title": "Sinh học 12",
                            "format": "PDF",
                            "serving_version_id": str(ctx.version_id),
                            "serving_version_number": 2,
                            "access_scope": "CLASS_GRANT",
                        },
                        {
                            "document_id": str(lib_doc_id),
                            "school_id": str(ctx.school_id),
                            "title": "Bộ đề riêng GV",
                            "format": "PDF",
                            "serving_version_id": str(lib_ver_id),
                            "serving_version_number": 1,
                            "access_scope": "TEACHER_LIBRARY",
                        },
                    ],
                },
            )
        if path == "/internal/v1/auth/introspect":
            uid = ctx.teacher_id if ctx.state["current_role"] == "LECTURER" else ctx.student_id
            return httpx.Response(
                200,
                json={
                    "active": True,
                    "user": {
                        "id": str(uid),
                        "school_id": str(ctx.school_id),
                        "roles": [ctx.state["current_role"]],
                        "status": "ACTIVE",
                    },
                },
            )
        if path == f"/internal/v1/classes/{ctx.class_id}/access":
            uid = request.url.params["user_id"]
            allowed = uid == str(ctx.teacher_id)
            return httpx.Response(
                200,
                json={
                    "allowed": allowed,
                    "class_id": str(ctx.class_id),
                    "user_id": uid,
                    "action": request.url.params["action"],
                    "school_id": str(ctx.school_id),
                    "class_status": "ACTIVE",
                    "teaching_role": "PRIMARY" if allowed else None,
                },
            )
        return httpx.Response(404)

    http = httpx.AsyncClient(transport=httpx.MockTransport(upstream_with_items))
    with TestClient(ctx.app) as client:
        ctx.app.state.database = sqlite_db
        ctx.app.state.core = CoreClient(http, ctx.settings)
        ctx.app.state.document = HttpDocumentClient(http, ctx.settings)
        res = client.get(
            f"/api/v1/classes/{ctx.class_id}/quiz/sources",
            headers=ctx.teacher_headers,
        )
        assert res.status_code == 200, res.text
        items = res.json()
        assert [row["title"] for row in items] == ["Sinh học 12", "Bộ đề riêng GV"]
        assert [row["version_number"] for row in items] == [2, 1]
        assert [row["access_scope"] for row in items] == ["CLASS_GRANT", "TEACHER_LIBRARY"]

        ctx.state["current_role"] = "STUDENT"
        denied = client.get(
            f"/api/v1/classes/{ctx.class_id}/quiz/sources",
            headers=ctx.student_headers,
        )
        assert denied.status_code == 403
        client.portal.call(http.aclose)
        client.portal.call(ctx.http.aclose)


def test_cell_regenerate_keeps_going_when_one_draft_fails_and_paper_keeps_bank_links(
    sqlite_db, monkeypatch
):
    from rag.generation.contracts.errors import GenerationUnavailable
    from rag.generation.pipeline import GroundedTaskPipeline
    from rag.generation.runtime.scheduler import SlotScheduler

    ctx = _setup_app(sqlite_db)
    units = _build_units(ctx.version_id)
    unit_loads: list[int] = []

    def load_units(*_args, **_kwargs):
        unit_loads.append(1)
        return units

    monkeypatch.setattr(quiz_service, "load_quiz_units", load_units)
    pipeline = GroundedTaskPipeline(_FactGenerator(), scheduler=SlotScheduler(4))
    monkeypatch.setattr(quiz_service.rag_job, "generate_item", _ItemStub())
    base = f"/api/v1/classes/{ctx.class_id}/quiz"
    real_regenerate = quiz_service._regenerate_in_thread
    failing: set[str] = set()

    def flaky_regenerate(*args, **kwargs):
        # (runtime, database, scope, spec, canonical_records, target, draft_id, ...)
        if str(args[6]) in failing:
            raise GenerationUnavailable("model busy")
        return real_regenerate(*args, **kwargs)

    monkeypatch.setattr(quiz_service, "_regenerate_in_thread", flaky_regenerate)

    with TestClient(ctx.app) as client:
        _attach(ctx, sqlite_db)
        monkeypatch.setattr(ctx.app.state.runtime, "pipeline", lambda: pipeline)
        headers = ctx.teacher_headers
        job = client.post(f"{base}/jobs", headers=headers, json=_job_request(ctx.version_id))
        assert job.status_code == 202, job.text
        job_id = job.json()["id"]
        drafts = client.get(f"{base}/jobs/{job_id}/items", headers=headers).json()
        by_slot = {d["slot_id"]: d for d in drafts}

        # One draft of the cell fails: the others are still regenerated and returned,
        # the cell's knowledge units are built once, and the failed draft keeps its
        # previous status and item instead of being stuck in REGENERATE.
        failing.add(by_slot["r0-0"]["id"])
        unit_loads.clear()
        regen = client.post(f"{base}/jobs/{job_id}/cells/0/regenerate", headers=headers)
        assert regen.status_code == 200, regen.text
        assert [d["slot_id"] for d in regen.json()] == ["r0-1"]
        assert len(unit_loads) == 1
        with sqlite_db.SessionLocal() as session:
            kept = session.get(QuizItemDraft, UUID(by_slot["r0-0"]["id"]))
            assert kept.status == DraftStatus(by_slot["r0-0"]["status"])
            assert kept.status != DraftStatus.REGENERATE
            assert kept.item_json == by_slot["r0-0"]["item"]

        # Every draft of a cell failing surfaces the error instead of an empty success.
        failing.add(by_slot["r1-0"]["id"])
        assert (
            client.post(f"{base}/jobs/{job_id}/cells/1/regenerate", headers=headers).status_code
            == 503
        )
        with sqlite_db.SessionLocal() as session:
            restored = session.get(QuizItemDraft, UUID(by_slot["r1-0"]["id"]))
            assert restored.status == DraftStatus(by_slot["r1-0"]["status"])

        # The teacher retries those drafts one by one.
        failing.clear()
        for slot in ("r0-0", "r1-0"):
            marked = client.post(
                f"{base}/items/{by_slot[slot]['id']}/review",
                headers=headers,
                json={"decision": "regenerate"},
            )
            assert marked.status_code == 200, marked.text
            single = client.post(f"{base}/items/{by_slot[slot]['id']}/regenerate", headers=headers)
            assert single.status_code == 200, single.text

        # A draft already exported to the class bank keeps that link after the paper export.
        others = [by_slot[s]["id"] for s in ("r0-1", "r1-0", "r2-0", "r3-0")]
        batch = client.post(
            f"{base}/jobs/{job_id}/review-batch",
            headers=headers,
            json={"draft_ids": [by_slot["r0-0"]["id"], *others], "decision": "accept"},
        )
        assert batch.status_code == 200 and batch.json()["updated"] == 5, batch.text
        bank_link = uuid4()
        with sqlite_db.SessionLocal.begin() as session:
            row = session.get(QuizItemDraft, UUID(by_slot["r0-0"]["id"]))
            row.status = DraftStatus.EXPORTED
            row.learning_item_id = bank_link
        exported = client.post(
            f"{base}/jobs/{job_id}/export-paper", headers=headers, json={"title": "Đề thử"}
        )
        assert exported.status_code == 200, exported.text
        receipt_ids = exported.json()["learning_item_ids"]
        assert len(receipt_ids) == 5
        with sqlite_db.SessionLocal() as session:
            kept = session.get(QuizItemDraft, UUID(by_slot["r0-0"]["id"]))
            assert kept.learning_item_id == bank_link
            for draft_id in others:
                row = session.get(QuizItemDraft, UUID(draft_id))
                assert row.status == DraftStatus.EXPORTED
                assert str(row.learning_item_id) in receipt_ids
        client.portal.call(ctx.http.aclose)


def test_generic_section_placeholder_matches_real_content_units():
    from rag.generation.tasks.quiz.blueprint import parse_quiz_spec
    from rag.generation.tasks.quiz.knowledge_units import KnowledgeUnit

    from app.modules.quiz.service import _match_matrix_rows

    def _unit(uid: str, path: tuple[str, ...], *, exercise: bool = False) -> KnowledgeUnit:
        return KnowledgeUnit(
            id=uid,
            source_id="src-1",
            document_version_id="ver-1",
            section_path=path,
            text=f"Nội dung {uid}",
            record={"source_id": "src-1", "section_path": list(path), "text": f"Nội dung {uid}"},
            token_count=40,
            exercise=exercise,
        )

    cover = _unit("ku-cover", ("Nội dung tài liệu",))
    ch1 = _unit("ku-ch1", ("Chương 1", "Đa thức"))
    ch2 = _unit("ku-ch2", ("Chương 2", "Hàm số"))
    ex1 = _unit("ku-ex1", ("Chương 1", "Bài tập"), exercise=True)

    spec_generic = parse_quiz_spec(
        {
            "class_id": "cls-1",
            "purpose": "ASSESSMENT_DRAFT",
            "grade": 10,
            "subject": "Toán",
            "language": "vi",
            "scope": [{"document_version_id": "ver-1", "section_paths": []}],
            "matrix": [
                {"section": "Nội dung tài liệu", "type": "single_choice", "level": "biet", "count": 2},
                {
                    "section": "Nội dung trọng tâm tài liệu",
                    "type": "single_choice",
                    "level": "hieu",
                    "count": 2,
                },
            ],
        }
    )
    by_row, union = _match_matrix_rows(spec_generic, [cover, ch1, ch2, ex1])
    assert [u.id for u in by_row[0]] == ["ku-ch1", "ku-ch2"]
    assert [u.id for u in by_row[1]] == ["ku-ch1", "ku-ch2"]
    assert [u.id for u in union] == ["ku-ch1", "ku-ch2"]

    # Plain document without headings falls back to all theory units cleanly.
    by_row_plain, _ = _match_matrix_rows(spec_generic, [cover])
    assert [u.id for u in by_row_plain[0]] == ["ku-cover"]

    # Explicit chapter name remains strictly scoped.
    spec_specific = parse_quiz_spec(
        {
            "class_id": "cls-1",
            "purpose": "ASSESSMENT_DRAFT",
            "grade": 10,
            "subject": "Toán",
            "language": "vi",
            "scope": [{"document_version_id": "ver-1", "section_paths": []}],
            "matrix": [{"section": "Hàm số", "type": "single_choice", "level": "biet", "count": 1}],
        }
    )
    by_row_spec, _ = _match_matrix_rows(spec_specific, [cover, ch1, ch2, ex1])
    assert [u.id for u in by_row_spec[0]] == ["ku-ch2"]


def test_visual_mode_flows_through_preflight_jobs_proposals_and_regenerate(
    sqlite_db, monkeypatch
):
    from rag.generation.pipeline import GroundedTaskPipeline
    from rag.generation.runtime.scheduler import SlotScheduler

    ctx = _setup_app(sqlite_db)
    units = _build_units(ctx.version_id)
    monkeypatch.setattr(quiz_service, "load_quiz_units", lambda *_a, **_kw: units)
    generator = _FactGenerator()
    pipeline = GroundedTaskPipeline(generator, scheduler=SlotScheduler(2))
    items = _ItemStub()
    monkeypatch.setattr(quiz_service.rag_job, "generate_item", items)
    base = f"/api/v1/classes/{ctx.class_id}/quiz"

    with TestClient(ctx.app) as client:
        _attach(ctx, sqlite_db)
        runtime = ctx.app.state.runtime
        monkeypatch.setattr(runtime, "pipeline", lambda: pipeline)
        headers = ctx.teacher_headers

        req_matrix = [
            {
                "section": "Chương 1",
                "type": "single_choice",
                "level": "biet",
                "count": 1,
                "section_key": "PART_1",
                "points": 0.25,
                "visual_mode": "required",
            },
            {
                "section": "Chương 1",
                "type": "short_essay",
                "level": "van_dung",
                "count": 1,
                "section_key": "PART_4",
                "points": 1.5,
                "visual_mode": "off",
            },
        ]

        # 1) Invalid visual_mode (like removed options_4) is rejected with 422.
        bad_job = client.post(
            f"{base}/jobs",
            headers=headers,
            json={
                "purpose": "ASSESSMENT_DRAFT",
                "subject": "Toán học",
                "scope": [{"document_version_id": str(ctx.version_id)}],
                "matrix": [{**req_matrix[0], "visual_mode": "options_4"}],
            },
        )
        assert bad_job.status_code == 422

        # 2) Preflight accepts visual_mode and estimates planner call for required Toán rows.
        pf = client.post(
            f"{base}/preflight",
            headers=headers,
            json={
                "purpose": "ASSESSMENT_DRAFT",
                "subject": "Toán học",
                "scope": [{"document_version_id": str(ctx.version_id)}],
                "matrix": req_matrix,
            },
        )
        assert pf.status_code == 200, pf.text
        pf_rows = pf.json()["rows"]
        assert [r["visual_mode"] for r in pf_rows] == ["required", "off"]

        # 3) Submit job, verify persisted visual_mode in QuizJob.spec_json and regenerated slots.
        job_resp = client.post(
            f"{base}/jobs",
            headers=headers,
            json={
                "purpose": "ASSESSMENT_DRAFT",
                "subject": "Toán học",
                "scope": [{"document_version_id": str(ctx.version_id)}],
                "matrix": req_matrix,
                "job_mode": "THPT_EXAM",
            },
        )
        assert job_resp.status_code == 202, job_resp.text
        job_id = job_resp.json()["id"]
        assert client.get(f"{base}/jobs/{job_id}", headers=headers).json()["status"] == "COMPLETED"
        assert items.calls[0]["slot"]["visual_mode"] == "required"
        assert items.calls[1]["slot"]["visual_mode"] == "off"

        # Proposals omit visual_mode when default ("auto") for strict backward compatibility.
        prop = client.post(
            f"{base}/proposals",
            headers=headers,
            json={
                "purpose": "PRACTICE",
                "subject": "Toán học",
                "scope": [{"document_version_id": str(ctx.version_id)}],
                "total": 2,
            },
        )
        assert prop.status_code == 200, prop.text
        assert all("visual_mode" not in cell for cell in prop.json())

        # Regenerating cell 0 keeps visual_mode="required" on the slot.
        regen = client.post(f"{base}/jobs/{job_id}/cells/0/regenerate", headers=headers)
        assert regen.status_code == 200, regen.text
        assert items.calls[-1]["slot"]["visual_mode"] == "required"

        client.portal.call(ctx.http.aclose)
