"""Learning waits long enough for AI's explain-mistake and grade-hint answers.

The shared dependency client times out after LEARNING_DEPENDENCY_TIMEOUT_SECONDS (3 s);
AI answers these two within AI_INTERNAL_DEADLINE_SECONDS (20 s), so with the shared
timeout explain-mistake always fell back and grade-hint always failed.
"""

import asyncio
from uuid import uuid4

import httpx

from app.config import Settings
from app.integrations.ai_client import HttpAiClient


def test_ai_calls_use_their_own_timeout_and_other_calls_keep_the_shared_one():
    settings = Settings(
        ai_mode="http",
        ai_api_url="http://ai.test",
        ai_service_key="ai-key",
        learning_dependency_timeout_seconds=3,
        learning_ai_timeout_seconds=25,
    )
    timeouts: dict[str, float | None] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        timeouts[request.url.path] = request.extensions["timeout"]["read"]
        if request.url.path.endswith("grade-hint"):
            return httpx.Response(200, json={"feedback": "Gợi ý.", "limitations": "Giới hạn."})
        return httpx.Response(200, json={"explanation": "Giải thích.", "evidence": []})

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            timeout=settings.learning_dependency_timeout_seconds,
        ) as http:
            client = HttpAiClient(http, settings)
            await client.explain_mistake(
                school_id=uuid4(),
                class_id=uuid4(),
                grade_level=8,
                question="Câu hỏi?",
                student_choice="A",
                correct_answer="B",
                misconception="",
                approved_explanation="Giải thích đã duyệt.",
                pinned_evidence=[],
                correlation_id="c1",
            )
            await client.grade_hint(
                school_id=uuid4(),
                class_id=uuid4(),
                assignment_title="Bài tập",
                instructions="",
                submission_note="",
                correlation_id="c2",
            )
            await http.get("http://core.test/other")

    asyncio.run(run())
    assert timeouts == {
        "/internal/v1/explain-mistake": 25,
        "/internal/v1/assignment/grade-hint": 25,
        "/other": 3,
    }
