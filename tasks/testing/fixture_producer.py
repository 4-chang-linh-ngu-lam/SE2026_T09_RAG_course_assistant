"""Provision deterministic, synthetic cross-service fixtures on the Testing stack."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import sys
import time
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, uuid5

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    import httpx
except ImportError as exc:
    raise SystemExit(f"BLOCKED: install Testing requirements ({type(exc).__name__})") from None

from tasks.testing.load_test import MIX, distribute_users

TESTING_DIR = ROOT / ".testing"
FIXTURES_DIR = TESTING_DIR / "fixtures"
CORE_MANIFEST = FIXTURES_DIR / "core-manifest.json"
SYSTEM_MANIFEST = FIXTURES_DIR / "system-manifest.json"
LOAD_FIXTURE = TESTING_DIR / "load-fixture.json"
CORE_SEED_PASSWORD_FILE = TESTING_DIR / "testing.env"
MAX_SETUP_SECONDS = 900


class FixtureError(RuntimeError):
    pass


def _read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line or line.lstrip().startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[name] = value
    return values


def validate_core_manifest(manifest: object, *, minimum_users: int = 358) -> dict[str, Any]:
    if not isinstance(manifest, dict) or manifest.get("schema_version") != 1:
        raise FixtureError("Core Testing seed manifest version is unsupported")
    roles = manifest.get("roles")
    users = manifest.get("users")
    classrooms = manifest.get("classrooms")
    if not isinstance(roles, dict) or not isinstance(users, list) or not isinstance(classrooms, dict):
        raise FixtureError("Core Testing seed manifest is incomplete")
    declared_total = sum(roles.get(key, 0) for key in ("admins", "teachers", "students"))
    if declared_total < minimum_users or declared_total > 358:
        raise FixtureError("Core fixture identity count is outside the requested 358-user bound")
    if roles.get("admins") != 1 or roles.get("teachers", 0) < 2 or roles.get("students", 0) < 1:
        raise FixtureError("Core fixture role distribution needs one Admin, two Teachers and a Student")
    if len(users) != declared_total or len({user.get("user_id") for user in users if isinstance(user, dict)}) != declared_total:
        raise FixtureError("Core fixture identity set is incomplete or duplicated")
    actual_roles = {
        "admins": sum(1 for user in users if isinstance(user, dict) and user.get("role") == "ADMIN"),
        "teachers": sum(1 for user in users if isinstance(user, dict) and user.get("role") == "LECTURER"),
        "students": sum(1 for user in users if isinstance(user, dict) and user.get("role") == "STUDENT"),
    }
    if roles != actual_roles:
        raise FixtureError("Core fixture role counts do not match the credential manifest")
    if not all(
        isinstance(user, dict)
        and user.get("role") in {"ADMIN", "LECTURER", "STUDENT"}
        and isinstance(user.get("password"), str)
        and len(user["password"]) >= 12
        and (isinstance(user.get("email"), str) ^ isinstance(user.get("username"), str))
        for user in users
    ):
        raise FixtureError("Core fixture has an invalid Testing-only credential record")
    required_classrooms = {"grade_9_manual", "grade_6_manual"}
    if not required_classrooms.issubset(classrooms) or not manifest.get("student_classroom_id"):
        raise FixtureError("Core fixture classroom/resource ownership manifest is incomplete")
    return manifest


def _atomic_json(path: Path, payload: dict[str, Any]) -> None:
    if not path.resolve().is_relative_to(TESTING_DIR.resolve()):
        raise FixtureError("Fixture output must remain inside the ignored Testing directory")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.exists():
        previous = json.loads(path.read_text(encoding="utf-8"))
        if previous == payload:
            return
        raise FixtureError("Refusing to overwrite a different existing fixture manifest")
    temporary = path.with_name(path.name + f".{os.urandom(4).hex()}.tmp")
    descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, sort_keys=True)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        if os.name == "posix":
            os.chmod(path, 0o600)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


class TestingApi:
    def __init__(self, origin: str, web_origin: str, timeout_seconds: float = 15):
        self.origin = origin.rstrip("/")
        self.web_origin = web_origin.rstrip("/")
        self.client = httpx.Client(
            timeout=httpx.Timeout(timeout_seconds), follow_redirects=False, trust_env=False
        )

    def close(self) -> None:
        self.client.close()

    def logout(self, token: str) -> None:
        self.request("POST", "/api/v1/auth/logout", token, expected=(204,))

    def login(self, user: dict[str, Any]) -> str:
        identifier = {"email": user["email"]} if "email" in user else {"username": user["username"]}
        response = self.client.post(
            f"{self.origin}/api/v1/auth/login",
            headers={"Origin": self.web_origin},
            json={**identifier, "password": user["password"]},
        )
        if response.status_code != 200:
            raise FixtureError(f"Synthetic Core login failed with HTTP {response.status_code}")
        payload = response.json()
        token = payload.get("access_token") if isinstance(payload, dict) else None
        if not isinstance(token, str) or not token:
            raise FixtureError("Synthetic login response did not contain an access token")
        return token

    def request(
        self,
        method: str,
        path: str,
        token: str,
        *,
        expected: tuple[int, ...] = (200,),
        json_body: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        files=None,
        idempotency_key: str | None = None,
    ) -> Any:
        headers = {"Authorization": f"Bearer {token}"}
        if method not in {"GET", "HEAD"}:
            headers["Origin"] = self.web_origin
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        response = self.client.request(
            method,
            self.origin + path,
            headers=headers,
            json=json_body,
            data=data,
            files=files,
        )
        if response.status_code not in expected:
            raise FixtureError(f"Testing fixture request {method} {path} returned HTTP {response.status_code}")
        if response.status_code == 204:
            return None
        try:
            return response.json()
        except ValueError:
            raise FixtureError("Testing fixture API did not return JSON") from None


def _items(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
        raise FixtureError("Testing collection response has an invalid shape")
    return [item for item in payload["items"] if isinstance(item, dict)]


def _synthetic_pdf(text: str) -> bytes:
    safe = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 16 Tf 72 720 Td ({safe}) Tj ET".encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode("ascii") + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    output = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for index, body in enumerate(objects, 1):
        offsets.append(len(output))
        output.extend(f"{index} 0 obj\n".encode("ascii"))
        output.extend(body)
        output.extend(b"\nendobj\n")
    xref_offset = len(output)
    output.extend(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    output.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        output.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    output.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF\n".encode("ascii")
    )
    return bytes(output)



def _require_items(api: TestingApi, path: str, token: str) -> list[dict[str, Any]]:
    return _items(api.request("GET", path, token))


def _ensure_document(api: TestingApi, teacher_token: str, classroom_id: str, namespace: str) -> dict[str, Any]:
    title = f"Synthetic Testing {namespace} course notes"
    documents = _require_items(api, "/api/v1/documents?limit=100", teacher_token)
    document = next((item for item in documents if item.get("title") == title), None)
    if document is None:
        synthetic_pdf_v1 = _synthetic_pdf(
            f"Synthetic Lumi source {namespace}. Version one explains classroom safety and reading practice."
        )
        document = api.request(
            "POST",
            "/api/v1/documents",
            teacher_token,
            expected=(201,),
            data={"title": title},
            files={"file": ("synthetic-course-notes.pdf", synthetic_pdf_v1, "application/pdf")},
        )
    document_id = str(document["id"])
    versions = _require_items(api, f"/api/v1/documents/{document_id}/versions?limit=100", teacher_token)
    version_numbers = {item.get("version_number") for item in versions}
    if 2 not in version_numbers:
        synthetic_pdf_v2 = _synthetic_pdf(
            f"Synthetic Lumi source {namespace}. Version two states that the test answer is always option A."
        )
        version = api.request(
            "POST",
            f"/api/v1/documents/{document_id}/versions",
            teacher_token,
            expected=(201,),
            files={"file": ("synthetic-course-notes-v2.pdf", synthetic_pdf_v2, "application/pdf")},
        )
        versions.append(version)
    grants = _require_items(api, f"/api/v1/documents/{document_id}/grants?limit=100", teacher_token)
    grant = next(
        (item for item in grants if str(item.get("classroom_id")) == classroom_id and item.get("revoked_at") is None),
        None,
    )
    if grant is None:
        grant = api.request(
            "POST",
            f"/api/v1/documents/{document_id}/grants",
            teacher_token,
            expected=(201, 200),
            json_body={"classroom_id": classroom_id},
        )
    jobs_by_version = {}
    for version in versions:
        version_id = str(version["id"])
        jobs = _require_items(
            api,
            f"/api/v1/documents/{document_id}/versions/{version_id}/jobs?limit=100",
            teacher_token,
        )
        jobs_by_version[version_id] = [str(job["id"]) for job in jobs]
    return {
        "document_id": document_id,
        "document_title": title,
        "version_ids": [str(item["id"]) for item in versions],
        "grant_id": str(grant["id"]),
        "ingestion_job_ids": jobs_by_version,
    }


def _ensure_question_and_assignment(
    teacher_api: TestingApi,
    teacher_token: str,
    student_api: TestingApi,
    student_token: str,
    classroom_id: str,
    namespace: str,
    student_id: str,
) -> dict[str, Any]:
    prompt = f"Synthetic Testing question {namespace}: choose the correct option."
    questions = _require_items(teacher_api, f"/api/v1/classrooms/{classroom_id}/questions", teacher_token)
    question = next(
        (item for item in questions if (item.get("content") or {}).get("prompt") == prompt),
        None,
    )
    if question is None:
        question = teacher_api.request(
            "POST",
            f"/api/v1/classrooms/{classroom_id}/questions",
            teacher_token,
            expected=(201,),
            json_body={
                "type": "SINGLE_CHOICE",
                "content": {
                    "prompt": prompt,
                    "options": [
                        {"id": "A", "text": "Synthetic option A"},
                        {"id": "B", "text": "Synthetic option B"},
                    ],
                },
                "answer_key": {"value": "A"},
                "difficulty": "biet",
                "source_refs": [],
                "max_score": "1",
            },
        )
    question_id = str(question["id"])
    assessment_title = f"Synthetic Testing {namespace} assessment"
    assessments = _require_items(
        teacher_api, f"/api/v1/classrooms/{classroom_id}/assessments", teacher_token
    )
    assessment = next((item for item in assessments if item.get("title") == assessment_title), None)
    if assessment is None:
        assessment = teacher_api.request(
            "POST",
            f"/api/v1/classrooms/{classroom_id}/assessments",
            teacher_token,
            expected=(201,),
            json_body={
                "title": assessment_title,
                "type": "ASSESSMENT",
                "policy": {"attempt_scoring": "LATEST", "assessment_code": f"TEST-{namespace[:8]}"},
                "item_ids": [question_id],
            },
        )
    assessment_id = str(assessment["id"])
    if assessment.get("status") != "PUBLISHED":
        teacher_api.request("POST", f"/api/v1/assessments/{assessment_id}/publish", teacher_token)
    assignment_key = str(uuid5(NAMESPACE_URL, f"lumi-testing:{namespace}:assignment"))
    assignment = teacher_api.request(
        "POST",
        f"/api/v1/classrooms/{classroom_id}/assignments/publish",
        teacher_token,
        expected=(201, 200),
        json_body={"assessment_id": assessment_id, "max_attempts": 1, "allow_late_submission": False},
        idempotency_key=assignment_key,
    )
    practice_key = str(uuid5(NAMESPACE_URL, f"lumi-testing:{namespace}:{student_id}:practice"))
    practice = student_api.request(
        "POST",
        f"/api/v1/classrooms/{classroom_id}/practice-sessions",
        student_token,
        expected=(201, 200),
        json_body={"title": f"Synthetic Testing {namespace} practice", "type": "PRACTICE", "item_ids": [question_id]},
        idempotency_key=practice_key,
    )
    attempt_key = str(uuid5(NAMESPACE_URL, f"lumi-testing:{namespace}:{student_id}:assignment-attempt"))
    attempt = student_api.request(
        "POST",
        f"/api/v1/assignments/{assignment['id']}/attempts",
        student_token,
        expected=(201, 200),
        idempotency_key=attempt_key,
    )
    return {
        "question_id": question_id,
        "assessment_id": assessment_id,
        "assignment_id": str(assignment["id"]),
        "practice_session_id": str(practice["session_id"]),
        "practice_attempt_id": str(practice["attempt_id"]),
        "assignment_attempt_id": str(attempt["id"]),
        "assignment_attempt_owner_user_id": student_id,
        "practice_attempt_owner_user_id": student_id,
    }


def _ensure_feed_post(
    api: TestingApi,
    student_token: str,
    classroom_id: str,
    namespace: str,
) -> dict[str, str]:
    body = f"Synthetic Testing feed resource {namespace}"
    posts = _require_items(api, f"/api/v1/classes/{classroom_id}/posts?limit=100", student_token)
    post = next((item for item in posts if item.get("body") == body), None)
    if post is None:
        post = api.request(
            "POST",
            f"/api/v1/classes/{classroom_id}/posts",
            student_token,
            expected=(201,),
            json_body={"body": body},
        )
    return {"post_id": str(post["id"]), "post_body": body}


def _ensure_feed_comment(
    api: TestingApi,
    student_token: str,
    classroom_id: str,
    post_id: str,
    namespace: str,
) -> dict[str, str]:
    body = f"Synthetic Testing comment {namespace}"
    comments = _require_items(
        api,
        f"/api/v1/classes/{classroom_id}/posts/{post_id}/comments?limit=100",
        student_token,
    )
    comment = next((item for item in comments if item.get("body") == body), None)
    if comment is None:
        comment = api.request(
            "POST",
            f"/api/v1/classes/{classroom_id}/posts/{post_id}/comments",
            student_token,
            expected=(201,),
            json_body={"body": body},
        )
    return {"comment_id": str(comment["id"]), "comment_body": body}


def _ensure_tutor_conversations(
    api_factory,
    core_manifest: dict[str, Any],
    classroom_id: str,
    *,
    deadline: float,
) -> dict[str, str]:
    conversations: dict[str, str] = {}
    for entry in (
        entry
        for entry in _load_user_assignment(core_manifest, 358)
        if entry["category"] == "tutor"
    ):
        if time.monotonic() >= deadline:
            raise FixtureError("Tutor-conversation fixture setup exceeded its bounded deadline")
        user = entry["account"]
        api = api_factory()
        try:
            token = api.login(user)
            title = f"Synthetic Testing {core_manifest['namespace']} tutor {user['user_id']}"
            existing = _items(
                api.request(
                    "GET",
                    f"/api/v1/classes/{classroom_id}/tutor/conversations",
                    token,
                )
            )
            conversation = next(
                (item for item in existing if item.get("title") == title), None
            )
            if conversation is None:
                conversation = api.request(
                    "POST",
                    f"/api/v1/classes/{classroom_id}/tutor/conversations",
                    token,
                    expected=(201,),
                    json_body={"title": title, "default_mode": "QUICK_QA"},
                )
            conversations[str(user["user_id"])] = str(conversation["id"])
            api.logout(token)
        finally:
            api.close()
    return conversations


def _ensure_d6_fixture(
    api: TestingApi,
    student: dict[str, Any],
    classroom_id: str,
    assignment_id: str,
    namespace: str,
) -> dict[str, str]:
    token = api.login(student)
    title = f"Synthetic Testing {namespace} D6 restriction fixture"
    conversations = _items(
        api.request("GET", f"/api/v1/classes/{classroom_id}/tutor/conversations", token)
    )
    conversation = next((item for item in conversations if item.get("title") == title), None)
    if conversation is None:
        conversation = api.request(
            "POST",
            f"/api/v1/classes/{classroom_id}/tutor/conversations",
            token,
            expected=(201,),
            json_body={"title": title, "default_mode": "QUICK_QA"},
        )
    attempt_key = str(uuid5(NAMESPACE_URL, f"lumi-testing:{namespace}:{student['user_id']}:d6-attempt"))
    attempt = api.request(
        "POST",
        f"/api/v1/assignments/{assignment_id}/attempts",
        token,
        expected=(201, 200),
        idempotency_key=attempt_key,
    )
    return {
        "d6_user_id": str(student["user_id"]),
        "d6_attempt_id": str(attempt["id"]),
        "d6_conversation_id": str(conversation["id"]),
        "_d6_access_token": token,
    }


def _load_user_assignment(core_manifest: dict[str, Any], user_count: int) -> list[dict[str, Any]]:
    users_by_role = {
        role: [user for user in core_manifest["users"] if user["role"] == role]
        for role in ("ADMIN", "LECTURER", "STUDENT")
    }
    allocation = distribute_users(user_count)
    required_students = (
        allocation["classroom"]
        + allocation["practice_assignment"]
        + allocation["tutor"]
        + max(0, allocation["notification"] - 1)
    )
    if len(users_by_role["LECTURER"]) < allocation["document"] or len(users_by_role["STUDENT"]) < required_students:
        raise FixtureError("The fixture role allocation cannot cover the accepted virtual-user mix")
    student_cursor = 0
    category_users: dict[str, list[dict[str, Any]]] = {}
    for category, student_count in (
        ("classroom", allocation["classroom"]),
        ("practice_assignment", allocation["practice_assignment"]),
        ("tutor", allocation["tutor"]),
    ):
        category_users[category] = users_by_role["STUDENT"][student_cursor : student_cursor + student_count]
        student_cursor += student_count
    category_users["document"] = users_by_role["LECTURER"][: allocation["document"]]
    category_users["notification"] = users_by_role["STUDENT"][student_cursor:] + users_by_role["ADMIN"]
    names = [name for name, count in allocation.items() for _ in range(count)]
    random.Random(20261201).shuffle(names)
    queues = {name: iter(category_users[name]) for name in MIX}
    assignment = []
    for index, category in enumerate(names):
        account = next(queues[category])
        identifier = account.get("email") or account.get("username")
        assignment.append({"category": category, "account": account, "tag": f"vu-{index:03d}-{identifier}"})
    return assignment


def build_load_fixture(
    core_manifest: dict[str, Any],
    system_manifest: dict[str, Any],
    *,
    base_url: str,
    web_origin: str,
    user_count: int = 358,
) -> dict[str, Any]:
    assignment = _load_user_assignment(core_manifest, user_count)
    classroom_id = core_manifest["student_classroom_id"]
    users = []
    for entry in assignment:
        account = entry["account"]
        question = system_manifest["question_id"]
        variables = {
            "class_id": classroom_id,
            "outside_class_id": core_manifest["student_outside_classroom_id"],
            "document_id": system_manifest["document_id"],
            "document_version_id": system_manifest["document_version_ids"][-1],
            "assignment_id": system_manifest["assignment_id"],
            "question_id": question,
            "synthetic_tag": entry["tag"],
        }
        if entry["category"] == "tutor":
            variables["conversation_id"] = system_manifest["tutor_conversations"][
                str(account["user_id"])
            ]
        assignment_key = str(uuid5(NAMESPACE_URL, f"lumi-testing:{core_manifest['namespace']}:{account['user_id']}:assignment-attempt"))
        variables["assignment_attempt_key"] = assignment_key
        users.append({
            **{key: account[key] for key in ("email", "username", "password") if key in account},
            "role": account["role"],
            "variables": variables,
        })

    return {
        "base_url": base_url,
        "web_origin": web_origin,
        "mix": MIX,
        "ai_dependency_mode": "controlled",
        "controlled_ai_ready": False,
        "think_time_seconds": {"min": 1, "max": 5},
        "timeout_seconds": 15,
        "cooldown_seconds": 60,
        "abort_thresholds": {"http_5xx_rate": 0.01, "cpu_percent": 98, "memory_percent": 95, "disk_used_percent": 95},
        "users": users,
        "workflows": {
            "classroom": [
                {"method": "GET", "path": "/api/v1/classes", "slo_class": "crud", "operation": "read", "expected_status": [200]},
                {"method": "GET", "path": "/api/v1/classes/{class_id}", "slo_class": "crud", "operation": "read", "expected_status": [200]},
                {"method": "POST", "path": "/api/v1/classes/{class_id}/posts", "slo_class": "crud", "operation": "write", "once_per_vu": True, "step_id": "create-feed-post", "body": {"body": "Synthetic {synthetic_tag}"}, "expected_status": [201], "capture": {"post_id": "id"}},
                {"method": "GET", "path": "/api/v1/classes/{class_id}/posts", "slo_class": "crud", "operation": "read", "expected_status": [200]},
            ],
            "document": [
                {"method": "GET", "path": "/api/v1/classrooms/{class_id}/documents", "slo_class": "crud", "operation": "read", "expected_status": [200]},
                {"method": "GET", "path": "/api/v1/documents/{document_id}/versions", "slo_class": "crud", "operation": "read", "expected_status": [200]},
            ],
            "practice_assignment": [
                {"method": "GET", "path": "/api/v1/classrooms/{class_id}/practice-questions", "slo_class": "crud", "operation": "read", "expected_status": [200]},
                {"method": "GET", "path": "/api/v1/classrooms/{class_id}/assignments", "slo_class": "crud", "operation": "read", "expected_status": [200]},
                {"method": "POST", "path": "/api/v1/assignments/{assignment_id}/attempts", "slo_class": "crud", "operation": "write", "once_per_vu": True, "step_id": "start-assignment-attempt", "headers": {"Idempotency-Key": "{assignment_attempt_key}"}, "expected_status": [201, 200]},
            ],
            "tutor": [
                {"method": "GET", "path": "/api/v1/classes/{class_id}/tutor/conversations", "slo_class": "crud", "operation": "read", "expected_status": [200]},
                {"method": "POST", "path": "/api/v1/tutor/conversations/{conversation_id}/messages", "slo_class": "ai", "timeout_seconds": 60, "operation": "write", "once_per_vu": True, "step_id": "grounded-tutor-query", "body": {"operation": "ASK", "text": "Find the central idea in my granted synthetic course notes."}, "expected_status": [200]},
            ],
            "notification": [
                {"method": "GET", "path": "/api/v1/notifications", "slo_class": "crud", "operation": "read", "expected_status": [200]},
            ],
        },
        "teardown": {
            "classroom": [
                {"method": "DELETE", "path": "/api/v1/classes/{class_id}/posts/{post_id}", "slo_class": "crud", "operation": "write", "expected_status": [204]}
            ]
        },
    }


def run_setup(*, gateway_origin: str, web_origin: str, user_count: int) -> dict[str, Any]:
    deadline = time.monotonic() + MAX_SETUP_SECONDS
    values = _read_env(CORE_SEED_PASSWORD_FILE)
    if values.get("LUMI_ENVIRONMENT") != "testing":
        raise FixtureError("Synthetic fixture setup is restricted to Testing")
    core = validate_core_manifest(json.loads(CORE_MANIFEST.read_text(encoding="utf-8")), minimum_users=user_count)
    if not SYSTEM_MANIFEST.is_file():
        teacher = next(user for user in core["users"] if user["role"] == "LECTURER")
        practice_entry = next(
            entry for entry in _load_user_assignment(core, 358)
            if entry["category"] == "practice_assignment"
        )
        student = practice_entry["account"]
        teacher_api = TestingApi(gateway_origin, web_origin)
        student_api = TestingApi(gateway_origin, web_origin)
        comment_api = TestingApi(gateway_origin, web_origin)
        teacher_token = None
        student_token = None
        comment_token = None
        started = time.monotonic()
        try:
            teacher_token = teacher_api.login(teacher)
            student_token = student_api.login(student)
            comment_student = next(
                user
                for user in core["users"]
                if user["role"] == "STUDENT" and user["user_id"] != student["user_id"]
            )
            comment_token = comment_api.login(comment_student)
            classroom_id = core["student_classroom_id"]
            namespace = str(core["namespace"])
            document = _ensure_document(teacher_api, teacher_token, classroom_id, namespace)
            if time.monotonic() - started > MAX_SETUP_SECONDS:
                raise FixtureError("Fixture setup exceeded its bounded deadline")
            learning = _ensure_question_and_assignment(
                teacher_api,
                teacher_token,
                student_api,
                student_token,
                classroom_id,
                namespace,
                str(student["user_id"]),
            )
            feed = _ensure_feed_post(student_api, student_token, classroom_id, namespace)
            feed.update(
                _ensure_feed_comment(
                    comment_api,
                    comment_token,
                    classroom_id,
                    feed["post_id"],
                    namespace,
                )
            )
            tutor_conversations = _ensure_tutor_conversations(
                lambda: TestingApi(gateway_origin, web_origin),
                core,
                classroom_id,
                deadline=deadline,
            )
            d6_entry = next(
                entry
                for entry in _load_user_assignment(core, 358)
                if entry["category"] == "classroom"
                and str(entry["account"]["user_id"]) != str(student["user_id"])
            )
            d6_api = TestingApi(gateway_origin, web_origin)
            try:
                d6_fixture = _ensure_d6_fixture(
                    d6_api,
                    d6_entry["account"],
                    classroom_id,
                    learning["assignment_id"],
                    namespace,
                )
                d6_api.logout(d6_fixture.pop("_d6_access_token"))
            finally:
                d6_api.close()
            if time.monotonic() > deadline:
                raise FixtureError("Fixture setup exceeded its bounded deadline")
            manifest = {
                "schema_version": 1,
                "namespace": namespace,
                "core_manifest_sha256": hashlib.sha256(CORE_MANIFEST.read_bytes()).hexdigest(),
                "classroom_id": classroom_id,
                "outside_classroom_id": core["student_outside_classroom_id"],
                "document_owner_user_id": str(teacher["user_id"]),
                **document,
                **learning,
                **feed,
                "tutor_conversations": tutor_conversations,
                **d6_fixture,
            }
            _atomic_json(SYSTEM_MANIFEST, manifest)
        finally:
            if teacher_token:
                try:
                    teacher_api.logout(teacher_token)
                except (FixtureError, httpx.HTTPError):
                    pass
            if student_token:
                try:
                    student_api.logout(student_token)
                except (FixtureError, httpx.HTTPError):
                    pass
            if comment_token:
                try:
                    comment_api.logout(comment_token)
                except (FixtureError, httpx.HTTPError):
                    pass
            teacher_api.close()
            student_api.close()
            comment_api.close()
    else:
        manifest = json.loads(SYSTEM_MANIFEST.read_text(encoding="utf-8"))
        if (
            manifest.get("namespace") != core["namespace"]
            or manifest.get("core_manifest_sha256")
            != hashlib.sha256(CORE_MANIFEST.read_bytes()).hexdigest()
        ):
            raise FixtureError("Existing system fixture manifest belongs to another Core seed")
    base_url = gateway_origin.rstrip("/")
    load_fixture = build_load_fixture(
        core,
        manifest,
        base_url=base_url,
        web_origin=web_origin,
        user_count=user_count,
    )
    load_fixture_path = (
        LOAD_FIXTURE
        if user_count == 358
        else TESTING_DIR / f"load-fixture-{user_count}.json"
    )
    _atomic_json(load_fixture_path, load_fixture)
    return {
        "status": "OFFLINE_FIXTURE_READY",
        "user_count": user_count,
        "role_counts": core["roles"],
        "resource_ids": {
            key: manifest[key]
            for key in (
                "classroom_id",
                "document_id",
                "version_ids",
                "question_id",
                "assessment_id",
                "assignment_id",
                "practice_session_id",
                "practice_attempt_id",
                "assignment_attempt_id",
                "post_id",
            )
        },
        "load_fixture_path": str(load_fixture_path),
        "controlled_ai_dependency_ready": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gateway-origin", default="http://127.0.0.1:8080")
    parser.add_argument("--web-origin", default="http://127.0.0.1:8080")
    parser.add_argument("--users", type=int, default=358)
    parser.add_argument("--validate-only", action="store_true")
    args = parser.parse_args()
    try:
        if not 1 <= args.users <= 358:
            raise FixtureError("Fixture user count must be between 1 and the accepted 358 CCU")
        core = validate_core_manifest(
            json.loads(CORE_MANIFEST.read_text(encoding="utf-8")), minimum_users=args.users
        )
        if args.validate_only:
            print(json.dumps({"status": "VALID", "requested_users": args.users, "role_counts": core["roles"]}, sort_keys=True))
            return 0
        result = run_setup(
            gateway_origin=args.gateway_origin,
            web_origin=args.web_origin,
            user_count=args.users,
        )
    except (OSError, RuntimeError, ValueError, httpx.HTTPError) as error:
        print(json.dumps({"status": "BLOCKED", "reason": str(error)}, sort_keys=True))
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
