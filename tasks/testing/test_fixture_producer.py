import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from tasks.testing.fixture_producer import (
    FixtureError,
    _load_user_assignment,
    build_load_fixture,
    validate_core_manifest,
)
from tasks.testing.load_test import distribute_users

ROOT = Path(__file__).resolve().parents[2]


def _core_manifest():
    users = []
    for index in range(1):
        users.append({"user_id": str(uuid.uuid4()), "role": "ADMIN", "email": f"admin{index}@synthetic.test", "password": "synthetic-only-password"})
    for index in range(72):
        users.append({"user_id": str(uuid.uuid4()), "role": "LECTURER", "email": f"teacher{index}@synthetic.test", "password": "synthetic-only-password"})
    for index in range(285):
        users.append({"user_id": str(uuid.uuid4()), "role": "STUDENT", "username": f"student{index:03d}", "password": "synthetic-only-password"})
    return {
        "schema_version": 1,
        "namespace": str(uuid.uuid4()),
        "roles": {"admins": 1, "teachers": 72, "students": 285},
        "users": users,
        "classrooms": {"grade_9_manual": str(uuid.uuid4()), "grade_6_manual": str(uuid.uuid4())},
        "student_classroom_id": str(uuid.uuid4()),
        "student_outside_classroom_id": str(uuid.uuid4()),
    }


def _system_manifest():
    return {
        "document_id": str(uuid.uuid4()),
        "document_version_ids": [str(uuid.uuid4()), str(uuid.uuid4())],
        "question_id": str(uuid.uuid4()),
        "assessment_id": str(uuid.uuid4()),
        "assignment_id": str(uuid.uuid4()),
        "practice_session_id": str(uuid.uuid4()),
        "practice_attempt_id": str(uuid.uuid4()),
        "assignment_attempt_id": str(uuid.uuid4()),
        "tutor_conversations": {user_id: str(uuid.uuid4()) for user_id in []},
    }


def test_core_fixture_manifest_uses_the_accepted_role_mix_and_unique_accounts():
    core = validate_core_manifest(_core_manifest())
    assert core["roles"] == {"admins": 1, "teachers": 72, "students": 285}
    assert len({user["user_id"] for user in core["users"]}) == 358


def test_fixture_producer_is_executable_outside_the_repository_working_directory(tmp_path):
    result = subprocess.run(
        [sys.executable, str(ROOT / "tasks/testing/fixture_producer.py"), "--help"],
        cwd=tmp_path,
        capture_output=True,
        timeout=10,
        check=False,
    )

    assert result.returncode == 0
    assert b"--users" in result.stdout


def test_fixture_manifest_rejects_missing_role_or_duplicate_identity():
    core = _core_manifest()
    core["users"][2]["user_id"] = core["users"][1]["user_id"]
    with pytest.raises(FixtureError, match="incomplete or duplicated"):
        validate_core_manifest(core)

    core = _core_manifest()
    core["roles"]["teachers"] = 71
    with pytest.raises(FixtureError, match="identity count"):
        validate_core_manifest(core)


def test_load_fixture_provisions_every_virtual_user_with_role_appropriate_credentials():
    core = validate_core_manifest(_core_manifest())
    system = _system_manifest()
    tutors = [
        entry["account"]
        for entry in _load_user_assignment(core, 358)
        if entry["category"] == "tutor"
    ]
    system["tutor_conversations"] = {user["user_id"]: str(uuid.uuid4()) for user in tutors}
    readiness = {
        "ready": True,
        "provider": "testing-controlled-grounded-generator-v1",
        "active_document_version_id": system["document_version_ids"][-1],
        "citation_source_ids": [system["document_version_ids"][-1]],
        "source_revalidation_verified": True,
    }

    fixture = build_load_fixture(
        core,
        system,
        base_url="http://127.0.0.1:8080",
        web_origin="http://127.0.0.1:8080",
        controlled_ai_readiness=readiness,
    )

    counts = distribute_users(358)
    assert len(fixture["users"]) == 358
    assert [user["role"] for user in fixture["users"]].count("LECTURER") == counts["document"]
    assert [user["role"] for user in fixture["users"]].count("ADMIN") == 1
    assert [user["role"] for user in fixture["users"]].count("STUDENT") == 285
    assert fixture["controlled_ai_ready"] is True
    assert fixture["controlled_ai_readiness"] == readiness
    assert fixture["teardown"]["classroom"][0]["method"] == "DELETE"
    assert fixture["workflows"]["tutor"][-1]["slo_class"] == "ai"


def test_real_ai_fixture_is_separate_openrouter_profile_and_bounded_to_one_tutor(tmp_path, monkeypatch):
    core = validate_core_manifest(_core_manifest())
    assignment = _load_user_assignment(core, 358)
    tutor_users = [entry["account"] for entry in assignment if entry["category"] == "tutor"]
    system = _system_manifest()
    system["tutor_conversations"] = {
        user["user_id"]: str(uuid.uuid4()) for user in tutor_users
    }
    system["real_ai_source_readiness"] = {
        "ready": True,
        "active_document_version_id": system["document_version_ids"][-1],
        "source_authorized": True,
        "paid_inference_invoked": False,
    }
    env_path = tmp_path / "testing.env"
    env_path.write_text(
        "AI_OPENROUTER_MAX_REQUESTS_PER_MINUTE=1\n"
        "AI_OPENROUTER_PROVIDER_RPM_LIMIT=1\n"
        "AI_OPENROUTER_PROVIDER_TPM_LIMIT=20000\n"
        "LLM_CONTEXT_TOKENS=16384\n"
        "LLAMA_OUTPUT_CEILING=768\n"
        "AI_OPENROUTER_PROVIDER_QUOTA_VERIFIED=true\n"
        "AI_OPENROUTER_BILLING_SAFETY_CONFIRMED=true\n"
        "LLM_MODEL=openai/gpt-5.5\n"
        "LLM_OPENROUTER_PROVIDER=openai/flex\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("tasks.testing.fixture_producer.CORE_SEED_PASSWORD_FILE", env_path)

    fixture = build_load_fixture(
        core,
        system,
        base_url="http://127.0.0.1:8080",
        web_origin="http://127.0.0.1:8080",
        user_count=1,
        ai_profile="real-ai",
    )

    assert fixture["ai_dependency_mode"] == "openrouter"
    assert fixture["controlled_ai_ready"] is False
    assert len(fixture["users"]) == 1
    assert fixture["real_ai"]["max_inference_requests"] == 32
    assert fixture["real_ai"]["estimated_cost_usd"] < 2.50
