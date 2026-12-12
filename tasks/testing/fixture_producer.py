"""Provision deterministic, synthetic cross-service fixtures on the Testing stack."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, uuid5

import httpx

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tasks.testing.load_test import (
    INPUT_PRICE_USD_PER_MILLION,
    MIX,
    OUTPUT_PRICE_USD_PER_MILLION,
    distribute_users,
)

TESTING_DIR = ROOT / ".testing"
FIXTURES_DIR = TESTING_DIR / "fixtures"
CORE_MANIFEST = FIXTURES_DIR / "core-manifest.json"
SYSTEM_MANIFEST = FIXTURES_DIR / "system-manifest.json"
LOAD_FIXTURE = TESTING_DIR / "load-fixture.json"
REAL_AI_LOAD_FIXTURE = TESTING_DIR / "load-fixture-real-ai.json"
CORE_SEED_PASSWORD_FILE = TESTING_DIR / "testing.env"
MAX_SETUP_SECONDS = 900
INDEX_READY_WAIT_SECONDS = 300
PROJECT = "lumi-testing"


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


def _atomic_json(
    path: Path, payload: dict[str, Any], *, replace_same_namespace: bool = False
) -> None:
    if not path.resolve().is_relative_to(TESTING_DIR.resolve()):
        raise FixtureError("Fixture output must remain inside the ignored Testing directory")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.exists():
        previous = json.loads(path.read_text(encoding="utf-8"))
        if previous == payload:
            return
        if (
            not replace_same_namespace
            or not isinstance(previous, dict)
            or previous.get("namespace") != payload.get("namespace")
        ):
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
    versions.sort(key=lambda item: item.get("version_number", 0))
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


def _testing_ai_provider_status() -> dict[str, Any]:
    code = (
        "import asyncio,json; from app.config import Settings; "
        "from app.runtime.rag_runtime import RagRuntime; s=Settings(); "
        "r=RagRuntime(s); p=r.pipeline() if s.ai_testing_controlled_generator_enabled else None; "
        "print(json.dumps({'lumi_environment':s.lumi_environment,'ai_environment':s.ai_environment,"
        "'enabled':s.ai_testing_controlled_generator_enabled,'llama_mode':s.llama_mode,"
        "'provider':(p.generator.identity.get('adapter') if p else None),"
        "'external_llm_configured':bool(s.llm_api_base or s.llm_api_key)})); "
        "asyncio.run(r.close())"
    )
    command = [
        "docker", "compose", "--project-name", PROJECT, "--env-file", str(TESTING_DIR / "testing.env"),
        "-f", str(ROOT / "compose.yaml"), "-f", str(ROOT / "compose.testing.yaml"),
        "--profile", "ai", "exec", "-T", "ai", "python", "-c", code,
    ]
    try:
        result = subprocess.run(
            command, cwd=ROOT, capture_output=True, timeout=25, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return {"ready": False, "reason": "AI Testing provider status could not be verified"}
    if result.returncode:
        return {"ready": False, "reason": "AI Testing provider is not active"}
    try:
        provider = json.loads(result.stdout.decode("utf-8").splitlines()[-1])
    except (UnicodeDecodeError, IndexError, json.JSONDecodeError):
        return {"ready": False, "reason": "AI Testing provider status response was invalid"}
    ready = (
        provider.get("lumi_environment") == "testing"
        and provider.get("ai_environment") == "testing"
        and provider.get("enabled") is True
        and provider.get("llama_mode") == "disabled"
        and provider.get("provider") == "testing-controlled-grounded-generator-v1"
        and provider.get("external_llm_configured") is False
    )
    return {
        "ready": ready,
        "provider": provider.get("provider"),
        "reason": None if ready else "AI provider is not the keyless Testing-only implementation",
    }


def _source_ids(value: Any) -> set[str]:
    found: set[str] = set()
    if isinstance(value, dict):
        if isinstance(value.get("source_id"), str):
            found.add(value["source_id"])
        for child in value.values():
            found.update(_source_ids(child))
    elif isinstance(value, list):
        for child in value:
            found.update(_source_ids(child))
    return found


def _controlled_tutor_probe(
    core: dict[str, Any], manifest: dict[str, Any], *, gateway_origin: str, web_origin: str
) -> dict[str, Any]:
    provider = _testing_ai_provider_status()
    if not provider.get("ready"):
        return {"ready": False, "provider": provider.get("provider"), "reason": provider.get("reason")}
    version_ids = manifest.get("version_ids")
    if not isinstance(version_ids, list) or not version_ids:
        return {"ready": False, "provider": provider["provider"], "reason": "Synthetic version identity is missing"}
    version_id = str(version_ids[-1])
    owner = next(
        (user for user in core["users"] if str(user.get("user_id")) == str(manifest.get("document_owner_user_id"))),
        None,
    )
    if owner is None:
        return {"ready": False, "provider": provider["provider"], "reason": "Synthetic document owner is missing"}
    owner_api = TestingApi(gateway_origin, web_origin)
    owner_token = None
    deadline = time.monotonic() + INDEX_READY_WAIT_SECONDS
    try:
        owner_token = owner_api.login(owner)
        active = None
        while time.monotonic() < deadline:
            document = owner_api.request(
                "GET", f"/api/v1/documents/{manifest['document_id']}", owner_token
            )
            rag_version = document.get("active_rag_version") if isinstance(document, dict) else None
            if document.get("rag_ready") is True and isinstance(rag_version, dict) and str(rag_version.get("id")) == version_id:
                active = version_id
                break
            time.sleep(2)
        if active is None:
            return {
                "ready": False,
                "provider": provider["provider"],
                "reason": "Exact synthetic V2 has no verified active RAG index",
            }
    except (FixtureError, httpx.HTTPError):
        return {"ready": False, "provider": provider["provider"], "reason": "Synthetic source readiness could not be verified"}
    finally:
        if owner_token:
            try:
                owner_api.logout(owner_token)
            except (FixtureError, httpx.HTTPError):
                pass
        owner_api.close()

    tutor_map = manifest.get("tutor_conversations")
    tutor_user_id = next(iter(tutor_map), None) if isinstance(tutor_map, dict) else None
    student = next(
        (user for user in core["users"] if str(user.get("user_id")) == str(tutor_user_id)),
        None,
    )
    if student is None:
        return {"ready": False, "provider": provider["provider"], "reason": "Synthetic Tutor identity is missing"}
    api = TestingApi(gateway_origin, web_origin, timeout_seconds=65)
    token = None
    cited_sources: set[str] = set()
    question = f"Controlled Testing readiness probe {manifest['namespace']}: find the central idea in the synthetic course notes."
    try:
        token = api.login(student)
        conversation_id = tutor_map[tutor_user_id]
        history = api.request(
            "GET", f"/api/v1/tutor/conversations/{conversation_id}/messages?limit=100", token
        )
        probe_index = next(
            (
                index for index, message in enumerate(history)
                if isinstance(message, dict)
                and message.get("role") == "USER"
                and message.get("content") == question
            ),
            None,
        ) if isinstance(history, list) else None
        if probe_index is not None:
            assistant = next(
                (
                    message for message in history[probe_index + 1:]
                    if isinstance(message, dict) and message.get("role") == "ASSISTANT"
                ),
                None,
            )
            if assistant is not None:
                cited_sources = _source_ids(assistant.get("rendered"))
        else:
            response = api.client.post(
                f"{api.origin}/api/v1/tutor/conversations/{conversation_id}/messages",
                headers={"Authorization": f"Bearer {token}", "Origin": api.web_origin, "Accept": "text/event-stream"},
                json={"operation": "ASK", "text": question},
            )
            if response.status_code != 200:
                return {"ready": False, "provider": provider["provider"], "reason": "Authorized controlled Tutor probe failed"}
            for line in response.text.splitlines():
                if not line.startswith("data:"):
                    continue
                try:
                    cited_sources.update(_source_ids(json.loads(line[5:].strip())))
                except json.JSONDecodeError:
                    continue
    except (FixtureError, httpx.HTTPError):
        return {"ready": False, "provider": provider["provider"], "reason": "Authorized controlled Tutor probe failed"}
    finally:
        if token:
            try:
                api.logout(token)
            except (FixtureError, httpx.HTTPError):
                pass
        api.close()
    ready = version_id in cited_sources
    return {
        "ready": ready,
        "provider": provider["provider"],
        "active_document_version_id": version_id,
        "citation_source_ids": sorted(cited_sources),
        "source_revalidation_verified": ready,
        "reason": None if ready else "Tutor response did not cite an authorized immutable synthetic version",
    }


def _real_ai_source_probe(
    core: dict[str, Any], manifest: dict[str, Any], *, gateway_origin: str, web_origin: str
) -> dict[str, Any]:
    versions = manifest.get("version_ids")
    owner = next(
        (user for user in core["users"] if str(user.get("user_id")) == str(manifest.get("document_owner_user_id"))),
        None,
    )
    if not isinstance(versions, list) or not versions or owner is None:
        return {"ready": False, "reason": "Synthetic source identity or owner is missing"}
    expected_version = str(versions[-1])
    api = TestingApi(gateway_origin, web_origin)
    token = None
    deadline = time.monotonic() + INDEX_READY_WAIT_SECONDS
    try:
        token = api.login(owner)
        grants = _items(api.request("GET", f"/api/v1/documents/{manifest['document_id']}/grants?limit=100", token))
        authorized = any(
            str(grant.get("classroom_id")) == str(manifest.get("classroom_id"))
            and grant.get("revoked_at") is None
            for grant in grants
        )
        if not authorized:
            return {"ready": False, "reason": "Synthetic course source has no current classroom grant"}
        while time.monotonic() < deadline:
            document = api.request("GET", f"/api/v1/documents/{manifest['document_id']}", token)
            active = document.get("active_rag_version") if isinstance(document, dict) else None
            if document.get("rag_ready") is True and isinstance(active, dict) and str(active.get("id")) == expected_version:
                return {
                    "ready": True,
                    "active_document_version_id": expected_version,
                    "source_authorized": True,
                    "paid_inference_invoked": False,
                }
            time.sleep(2)
    except (FixtureError, httpx.HTTPError):
        return {"ready": False, "reason": "Exact synthetic source readiness could not be verified"}
    finally:
        if token:
            try:
                api.logout(token)
            except (FixtureError, httpx.HTTPError):
                pass
        api.close()
    return {"ready": False, "reason": "Exact synthetic V2 has no verified active RAG index"}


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
    controlled_ai_readiness: dict[str, Any] | None = None,
    ai_profile: str = "controlled",
) -> dict[str, Any]:
    if ai_profile not in {"controlled", "real-ai"}:
        raise FixtureError("AI load profile must be controlled or real-ai")
    if ai_profile == "real-ai":
        if user_count != 1:
            raise FixtureError("Real-AI inference profile is a single bounded Tutor request")
        assignment = [
            entry
            for entry in _load_user_assignment(core_manifest, 358)
            if entry["category"] == "tutor"
        ][:1]
        if len(assignment) != 1:
            raise FixtureError("A synthetic Tutor fixture is required for real-AI inference")
    else:
        assignment = _load_user_assignment(core_manifest, user_count)
    version_ids = system_manifest.get("document_version_ids")
    verified_version = str(version_ids[-1]) if isinstance(version_ids, list) and version_ids else None
    readiness = controlled_ai_readiness or {"ready": False}
    controlled_ready = (
        ai_profile == "controlled"
        and isinstance(readiness, dict)
        and readiness.get("ready") is True
        and readiness.get("provider") == "testing-controlled-grounded-generator-v1"
        and readiness.get("active_document_version_id") == verified_version
        and isinstance(readiness.get("citation_source_ids"), list)
        and verified_version in readiness["citation_source_ids"]
        and readiness.get("source_revalidation_verified") is True
    )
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
        "namespace": core_manifest["namespace"],
        "base_url": base_url,
        "web_origin": web_origin,
        "mix": MIX,
        "ai_dependency_mode": "openrouter" if ai_profile == "real-ai" else "controlled",
        "controlled_ai_ready": controlled_ready,
        "controlled_ai_readiness": readiness,
        "real_ai_source_readiness": system_manifest.get("real_ai_source_readiness", {"ready": False}),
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
        **({"real_ai": _real_ai_budget_profile(user_count)} if ai_profile == "real-ai" else {}),
    }


def _real_ai_budget_profile(request_count: int) -> dict[str, Any]:
    values = _read_env(CORE_SEED_PASSWORD_FILE)
    try:
        local_rpm = int(values.get("AI_OPENROUTER_MAX_REQUESTS_PER_MINUTE", "1"))
        provider_rpm = int(values.get("AI_OPENROUTER_PROVIDER_RPM_LIMIT", "0"))
        provider_tpm = int(values.get("AI_OPENROUTER_PROVIDER_TPM_LIMIT", "0"))
        max_input = int(values.get("LLM_CONTEXT_TOKENS", "16384"))
        max_output = int(values.get("LLAMA_OUTPUT_CEILING", "768"))
    except ValueError:
        local_rpm, provider_rpm, provider_tpm, max_input, max_output = 0, 0, 0, 16384, 768
    estimate = request_count * (
        max_input * INPUT_PRICE_USD_PER_MILLION
        + max_output * OUTPUT_PRICE_USD_PER_MILLION
    ) / 1_000_000
    return {
        "billing_safety_confirmed": values.get("AI_OPENROUTER_BILLING_SAFETY_CONFIRMED", "false").lower() == "true",
        "model": values.get("LLM_MODEL", "openai/gpt-5.5"),
        "provider": values.get("LLM_OPENROUTER_PROVIDER", "openai/flex"),
        "provider_quota_verified": values.get("AI_OPENROUTER_PROVIDER_QUOTA_VERIFIED", "false").lower() == "true",
        "provider_rpm_limit": provider_rpm,
        "provider_tpm_limit": provider_tpm,
        "planned_requests_per_minute": min(local_rpm, provider_rpm) if provider_rpm > 0 else 1,
        "local_ledger_requests_per_minute": local_rpm,
        # One Tutor HTTP request can trigger a bounded retrieval expansion, retry,
        # and per-claim judge calls. Reserve against the full conservative call ceiling.
        "max_inference_requests": 32 * request_count,
        "max_input_tokens_per_request": max_input,
        "max_output_tokens_per_request": max_output,
        "estimated_cost_usd": estimate,
    }


def run_setup(*, gateway_origin: str, web_origin: str, user_count: int, ai_profile: str = "controlled") -> dict[str, Any]:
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
        owner = next(
            (user for user in core["users"] if str(user.get("user_id")) == str(manifest.get("document_owner_user_id"))),
            None,
        )
        if owner is None:
            raise FixtureError("Existing synthetic Document owner is missing")
        owner_api = TestingApi(gateway_origin, web_origin)
        owner_token = None
        try:
            owner_token = owner_api.login(owner)
            manifest.update(
                _ensure_document(
                    owner_api,
                    owner_token,
                    str(manifest["classroom_id"]),
                    str(manifest["namespace"]),
                )
            )
        finally:
            if owner_token:
                try:
                    owner_api.logout(owner_token)
                except (FixtureError, httpx.HTTPError):
                    pass
            owner_api.close()
    if ai_profile == "controlled":
        controlled_readiness = _controlled_tutor_probe(
            core, manifest, gateway_origin=gateway_origin, web_origin=web_origin
        )
        real_source_readiness = {"ready": False, "paid_inference_invoked": False}
    else:
        controlled_readiness = {"ready": False, "reason": "Real-AI is gated separately by OpenRouter budget and billing verification"}
        real_source_readiness = _real_ai_source_probe(
            core, manifest, gateway_origin=gateway_origin, web_origin=web_origin
        )
    manifest["controlled_ai_readiness"] = controlled_readiness
    manifest["controlled_ai_ready"] = controlled_readiness.get("ready") is True
    manifest["real_ai_source_readiness"] = real_source_readiness
    _atomic_json(SYSTEM_MANIFEST, manifest, replace_same_namespace=True)
    base_url = gateway_origin.rstrip("/")
    load_fixture = build_load_fixture(
        core,
        manifest,
        base_url=base_url,
        web_origin=web_origin,
        user_count=user_count,
        controlled_ai_readiness=controlled_readiness,
        ai_profile=ai_profile,
    )
    load_fixture_path = (
        REAL_AI_LOAD_FIXTURE
        if ai_profile == "real-ai"
        else LOAD_FIXTURE
        if user_count == 358
        else TESTING_DIR / f"load-fixture-{user_count}.json"
    )
    _atomic_json(load_fixture_path, load_fixture, replace_same_namespace=True)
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
        "controlled_ai_dependency_ready": controlled_readiness.get("ready") is True,
        "controlled_ai_readiness": controlled_readiness,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gateway-origin", default="http://127.0.0.1:8080")
    parser.add_argument("--web-origin", default="http://127.0.0.1:8080")
    parser.add_argument("--users", type=int)
    parser.add_argument("--ai-profile", choices=("controlled", "real-ai"), default="controlled")
    parser.add_argument("--validate-only", action="store_true")
    args = parser.parse_args()
    try:
        user_count = args.users if args.users is not None else (1 if args.ai_profile == "real-ai" else 358)
        if not 1 <= user_count <= 358:
            raise FixtureError("Fixture user count must be between 1 and the accepted 358 CCU")
        core = validate_core_manifest(
            json.loads(CORE_MANIFEST.read_text(encoding="utf-8")), minimum_users=user_count
        )
        if args.validate_only:
            print(json.dumps({"status": "VALID", "requested_users": user_count, "ai_profile": args.ai_profile, "role_counts": core["roles"]}, sort_keys=True))
            return 0
        result = run_setup(
            gateway_origin=args.gateway_origin,
            web_origin=args.web_origin,
            user_count=user_count,
            ai_profile=args.ai_profile,
        )
    except (OSError, RuntimeError, ValueError, httpx.HTTPError) as error:
        print(json.dumps({"status": "BLOCKED", "reason": str(error)}, sort_keys=True))
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
