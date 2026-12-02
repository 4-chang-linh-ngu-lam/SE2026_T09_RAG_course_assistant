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

    fixture = build_load_fixture(
        core,
        system,
        base_url="http://127.0.0.1:8080",
        web_origin="http://127.0.0.1:8080",
    )

    counts = distribute_users(358)
    assert len(fixture["users"]) == 358
    assert [user["role"] for user in fixture["users"]].count("LECTURER") == counts["document"]
    assert [user["role"] for user in fixture["users"]].count("ADMIN") == 1
    assert [user["role"] for user in fixture["users"]].count("STUDENT") == 285
    assert fixture["controlled_ai_ready"] is False
    assert fixture["teardown"]["classroom"][0]["method"] == "DELETE"
    assert fixture["workflows"]["tutor"][-1]["slo_class"] == "ai"
