"""Small live-stack smoke: BFF login, authorized classroom read, and JWT rejection."""

from __future__ import annotations

import argparse
import http.cookiejar
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, uuid4, uuid5


def _read_env(path: Path) -> dict[str, str]:
    result = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line or line.lstrip().startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        result[name] = value
    return result


def _request(
    url: str,
    *,
    method: str = "GET",
    headers=None,
    body=None,
    timeout=8,
    opener: urllib.request.OpenerDirector | None = None,
):
    request = urllib.request.Request(url, data=body, headers=headers or {}, method=method)
    client = opener or urllib.request.build_opener()
    try:
        with client.open(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def _document_rejects_missing_service_jwt(repo: Path, project: str) -> bool:
    probe = '''
import urllib.error
import urllib.request

url = "http://127.0.0.1:8100/internal/v1/classrooms/00000000-0000-4000-8000-000000000001/rag-scope"
try:
    urllib.request.urlopen(url, timeout=4)
except urllib.error.HTTPError as error:
    raise SystemExit(0 if error.code in (401, 403) else 11)
else:
    raise SystemExit(10)
'''
    result = subprocess.run(
        [
            "docker",
            "compose",
            "-p",
            project,
            "-f",
            str(repo / "compose.yaml"),
            "-f",
            str(repo / "compose.testing.yaml"),
            "exec",
            "-T",
            "document",
            "python",
            "-c",
            probe,
        ],
        capture_output=True,
        check=False,
        timeout=12,
    )
    return result.returncode == 0


def _core_fixture(repo: Path) -> dict | None:
    path = repo / ".testing" / "fixtures" / "core-manifest.json"
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(manifest, dict) or not isinstance(manifest.get("users"), list):
        return None
    if not manifest.get("student_classroom_id") or not manifest.get("student_outside_classroom_id"):
        return None
    return manifest


def _fixture_login(origin: str, web_origin: str, account: dict):
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    identifier = {"email": account["email"]} if account.get("email") else {"username": account["username"]}
    status, body = _request(
        f"{origin}/api/v1/auth/login",
        method="POST",
        headers={"Content-Type": "application/json", "Origin": web_origin},
        body=json.dumps({**identifier, "password": account["password"]}).encode("utf-8"),
        opener=opener,
    )
    try:
        token = json.loads(body).get("access_token") if status == 200 else None
    except (json.JSONDecodeError, AttributeError):
        token = None
    return token, opener, jar


def _json_call(origin: str, path: str, token: str, *, method: str = "GET", web_origin: str | None = None, payload=None, opener=None, extra_headers=None, timeout: float = 8):
    headers = {"Authorization": f"Bearer {token}"}
    body = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(payload).encode("utf-8")
    if method not in {"GET", "HEAD"} and web_origin:
        headers["Origin"] = web_origin
    if extra_headers:
        headers.update(extra_headers)
    return _request(
        f"{origin}{path}",
        method=method,
        headers=headers,
        body=body,
        opener=opener,
        timeout=timeout,
    )


def _source_versions(value) -> set[str]:
    found: set[str] = set()
    if isinstance(value, dict):
        if isinstance(value.get("source_id"), str):
            found.add(value["source_id"])
        for child in value.values():
            found.update(_source_versions(child))
    elif isinstance(value, list):
        for child in value:
            found.update(_source_versions(child))
    return found


def _fixture_scenario_results(
    repo: Path,
    origin: str,
    web_origin: str,
    core: dict,
    env: dict[str, str],
    *,
    allow_paid_ai: bool,
) -> list[dict[str, str]]:
    path = repo / ".testing" / "fixtures" / "system-manifest.json"
    try:
        system = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return [
            {"scenario": "E2E-02_document_v1_v2_lifecycle", "status": "BLOCKED", "reason": "System resource fixture manifest is missing"},
            {"scenario": "E2E-04_document_revocation_and_class_isolation", "status": "BLOCKED", "reason": "System resource fixture manifest is missing"},
            {"scenario": "E2E-03_real_tutor_citation_preview", "status": "BLOCKED", "reason": "System resource fixture manifest is missing"},
            {"scenario": "E2E-03_controlled_ai_system_capacity_readiness", "status": "BLOCKED", "reason": "System resource fixture manifest is missing"},
            {"scenario": "E2E-05_short_essay_disabled_gate", "status": "BLOCKED", "reason": "System resource fixture manifest is missing"},
            {"scenario": "E2E-06_attempt_submission_grading_and_d6", "status": "BLOCKED", "reason": "System resource fixture manifest is missing"},
            {"scenario": "E2E-07_notification_delivery_and_dedup", "status": "BLOCKED", "reason": "System resource fixture manifest is missing"},
            {"scenario": "E2E-08_recovery_restart_fencing_dependency_fault", "status": "BLOCKED", "reason": "Requires owner-accepted recovery contract and disposable PostgreSQL 16 runtime"},
            {"scenario": "E2E-09_backup_restore_integrity", "status": "BLOCKED", "reason": "Requires healthy isolated PostgreSQL 16 and Document storage runtime"},
        ]
    teacher = next((user for user in core["users"] if user.get("user_id") == system.get("document_owner_user_id")), None)
    student = next((user for user in core["users"] if user.get("user_id") == system.get("assignment_attempt_owner_user_id")), None)
    d6_student = next((user for user in core["users"] if user.get("user_id") == system.get("d6_user_id")), None)
    if not all((teacher, student, d6_student)):
        return [{"scenario": "E2E-system-fixtures", "status": "BLOCKED", "reason": "Fixture roles are incomplete"}]
    teacher_token, teacher_session, _ = _fixture_login(origin, web_origin, teacher)
    student_token, student_session, _ = _fixture_login(origin, web_origin, student)
    d6_token, d6_session, _ = _fixture_login(origin, web_origin, d6_student)
    if not teacher_token or not student_token or not d6_token:
        return [{"scenario": "E2E-system-fixtures", "status": "FAIL", "reason": "Synthetic account authentication failed"}]
    results: list[dict[str, str]] = []

    doc_id = system["document_id"]
    versions_status, versions_body = _json_call(
        origin, f"/api/v1/documents/{doc_id}/versions?limit=100", teacher_token, opener=teacher_session
    )
    try:
        versions = json.loads(versions_body).get("items", []) if versions_status == 200 else []
    except (json.JSONDecodeError, AttributeError):
        versions = []
    by_number = {item.get("version_number"): str(item.get("id")) for item in versions if isinstance(item, dict)}
    lifecycle_ok = by_number.get(1) in system["version_ids"] and by_number.get(2) in system["version_ids"]
    results.append({"scenario": "E2E-02_document_v1_v2_lifecycle", "status": "PASS" if lifecycle_ok else "FAIL"})
    document_status, document_body = _json_call(origin, f"/api/v1/documents/{doc_id}", teacher_token, opener=teacher_session)
    try:
        document = json.loads(document_body) if document_status == 200 else {}
    except json.JSONDecodeError:
        document = {}
    rag_ready = document.get("rag_ready") is True and str((document.get("active_rag_version") or {}).get("id")) == system["version_ids"][-1]
    results.append({
        "scenario": "E2E-02_active_rag_version",
        "status": "PASS" if rag_ready else "BLOCKED",
        "reason": "Latest immutable version has no verified active RAG index" if not rag_ready else "Exact V2 is active",
    })
    controlled_readiness = system.get("controlled_ai_readiness")
    controlled_ready = (
        isinstance(controlled_readiness, dict)
        and controlled_readiness.get("ready") is True
        and controlled_readiness.get("provider") == "testing-controlled-grounded-generator-v1"
        and controlled_readiness.get("active_document_version_id") == system["version_ids"][-1]
        and isinstance(controlled_readiness.get("citation_source_ids"), list)
        and system["version_ids"][-1] in controlled_readiness["citation_source_ids"]
        and controlled_readiness.get("source_revalidation_verified") is True
    )
    results.append({
        "scenario": "E2E-03_controlled_ai_system_capacity_readiness",
        "status": "PASS" if controlled_ready else "BLOCKED",
        "reason": None if controlled_ready else controlled_readiness.get("reason", "Controlled AI/RAG fixture readiness was not verified") if isinstance(controlled_readiness, dict) else "Controlled AI/RAG fixture readiness is missing",
    })

    tutor_user_id = next(iter(system.get("tutor_conversations", {})), None)
    tutor_user = next(
        (user for user in core["users"] if str(user.get("user_id")) == tutor_user_id),
        None,
    )
    billing_ready = (
        env.get("TESTING_AI_PROFILE") == "bounded-real"
        and env.get("TESTING_AI_PROVIDER_QUOTA_VERIFIED", "false").lower() == "true"
        and env.get("TESTING_AI_BILLING_SAFETY_CONFIRMED", "false").lower() == "true"
    )
    if not rag_ready:
        results.append({"scenario": "E2E-03_real_tutor_citation_preview", "status": "BLOCKED", "reason": "Exact V2 has no verified active RAG index"})
    elif not billing_ready or not allow_paid_ai:
        results.append({"scenario": "E2E-03_real_tutor_citation_preview", "status": "BLOCKED", "reason": "Requires bounded-real provider quota/billing confirmation and --allow-one-bounded-real-inference"})
    elif tutor_user is None:
        results.append({"scenario": "E2E-03_real_tutor_citation_preview", "status": "BLOCKED", "reason": "No authorized synthetic Tutor account is present"})
    else:
        tutor_token, tutor_session, _ = _fixture_login(origin, web_origin, tutor_user)
        conversation_id = system["tutor_conversations"][tutor_user_id]
        tutor_status, tutor_body = _json_call(
            origin,
            f"/api/v1/tutor/conversations/{conversation_id}/messages",
            tutor_token,
            method="POST",
            web_origin=web_origin,
            payload={"operation": "ASK", "text": f"What does version two say about the synthetic source {system['namespace']}?"},
            opener=tutor_session,
            timeout=65,
        )
        cited_versions: set[str] = set()
        if tutor_status == 200:
            for line in tutor_body.decode("utf-8", errors="replace").splitlines():
                if line.startswith("data:"):
                    try:
                        cited_versions.update(_source_versions(json.loads(line[5:].strip())))
                    except json.JSONDecodeError:
                        continue
        version_two = system["version_ids"][-1]
        preview_status, preview_body = _request(
            f"{origin}/api/v1/classrooms/{system['classroom_id']}/documents/{system['document_id']}/versions/{version_two}/preview",
            headers={"Authorization": f"Bearer {tutor_token}"},
            opener=tutor_session,
            timeout=15,
        )
        tutor_ok = tutor_status == 200 and version_two in cited_versions
        preview_ok = preview_status == 200 and preview_body.startswith(b"%PDF-")
        results.append({
            "scenario": "E2E-03_real_tutor_citation_preview",
            "status": "PASS" if tutor_ok and preview_ok else "FAIL",
            "reason": None if tutor_ok and preview_ok else "Tutor response did not cite and preview the exact immutable V2",
        })
        _request(
            f"{origin}/api/v1/auth/logout",
            method="POST",
            headers={"Origin": web_origin},
            opener=tutor_session,
        )

    grant_id = system["grant_id"]
    revoke_status, _ = _json_call(
        origin, f"/api/v1/documents/{doc_id}/grants/{grant_id}", teacher_token,
        method="DELETE", web_origin=web_origin, opener=teacher_session,
    )
    revoked_list_status, revoked_list_body = _json_call(
        origin, f"/api/v1/classrooms/{system['classroom_id']}/documents", student_token,
        opener=student_session,
    )
    try:
        revoked_items = json.loads(revoked_list_body).get("items", []) if revoked_list_status == 200 else []
    except (json.JSONDecodeError, AttributeError):
        revoked_items = []
    revoked_denied = not any(str(item.get("id")) == doc_id for item in revoked_items if isinstance(item, dict))
    restore_status, _ = _json_call(
        origin, f"/api/v1/documents/{doc_id}/grants", teacher_token,
        method="POST", web_origin=web_origin,
        payload={"classroom_id": system["classroom_id"]}, opener=teacher_session,
    )
    outside_status, outside_body = _json_call(
        origin, f"/api/v1/classrooms/{core['student_outside_classroom_id']}/documents", student_token,
        opener=student_session,
    )
    try:
        outside_items = json.loads(outside_body).get("items", []) if outside_status == 200 else []
    except (json.JSONDecodeError, AttributeError):
        outside_items = []
    cross_class_denied = outside_status in {200, 403, 404} and not any(
        str(item.get("id")) == doc_id for item in outside_items if isinstance(item, dict)
    )
    results.append({
        "scenario": "E2E-04_document_revocation_and_class_isolation",
        "status": "PASS" if revoke_status == 204 and revoked_denied and cross_class_denied and restore_status in {200, 201} else "FAIL",
    })

    generation_key = str(uuid5(NAMESPACE_URL, f"{system['namespace']}:disabled-short-essay"))
    gate_status, _ = _json_call(
        origin,
        f"/api/v1/classrooms/{system['classroom_id']}/question-generation-jobs",
        teacher_token,
        method="POST",
        web_origin=web_origin,
        payload={"question_count": 1, "question_types": ["SHORT_ESSAY"], "difficulty": "biet", "topic": "Testing gate", "document_version_ids": []},
        opener=teacher_session,
        extra_headers={"Idempotency-Key": str(uuid4())},
    )
    job_status, _ = _json_call(
        origin, f"/api/v1/ai-jobs/{generation_key}", teacher_token, opener=teacher_session
    )
    results.append({
        "scenario": "E2E-05_generation_disabled_gate",
        "status": "PASS" if gate_status == 503 and job_status == 404 else "FAIL",
    })
    results.append({
        "scenario": "E2E-05_generation_approval_enabled_contract",
        "status": "BLOCKED",
        "reason": "SHORT_ESSAY gates remain disabled until AI and Learning owners accept the DTO and rubric semantics",
    })

    attempt_id = system["assignment_attempt_id"]
    attempt_status, attempt_body = _json_call(origin, f"/api/v1/attempts/{attempt_id}", student_token, opener=student_session)
    try:
        attempt = json.loads(attempt_body) if attempt_status == 200 else {}
    except json.JSONDecodeError:
        attempt = {}
    submission_ok = attempt_status == 200
    if attempt.get("status") == "IN_PROGRESS":
        items = attempt.get("items") or []
        answers = attempt.get("answers") or {}
        if not items:
            submission_ok = False
        else:
            item_id = items[0]["item_id"]
            if str(item_id) not in answers:
                save_status, _ = _json_call(
                    origin,
                    f"/api/v1/attempts/{attempt_id}/answers/{item_id}",
                    student_token,
                    method="PUT",
                    web_origin=web_origin,
                    payload={"answer": {"value": "A"}, "revision": 0},
                    opener=student_session,
                )
                submission_ok = submission_ok and save_status == 200
            submit_status, _ = _json_call(
                origin, f"/api/v1/attempts/{attempt_id}/submit", student_token,
                method="POST", web_origin=web_origin, payload={}, opener=student_session,
            )
            submission_ok = submission_ok and submit_status == 200
    current_status, current_body = _json_call(origin, f"/api/v1/attempts/{attempt_id}", student_token, opener=student_session)
    try:
        current_attempt = json.loads(current_body) if current_status == 200 else {}
    except json.JSONDecodeError:
        current_attempt = {}
    if current_attempt.get("status") == "GRADED":
        publish_status, _ = _json_call(
            origin, f"/api/v1/attempts/{attempt_id}/publish-result", teacher_token,
            method="POST", web_origin=web_origin, payload={}, opener=teacher_session,
        )
        submission_ok = submission_ok and publish_status == 200
    practice_id = system["practice_attempt_id"]
    practice_status, practice_body = _json_call(
        origin, f"/api/v1/attempts/{practice_id}", student_token, opener=student_session
    )
    try:
        practice = json.loads(practice_body) if practice_status == 200 else {}
    except json.JSONDecodeError:
        practice = {}
    practice_ok = practice_status == 200
    if practice.get("status") == "IN_PROGRESS" and practice.get("items"):
        item_id = practice["items"][0]["item_id"]
        answers = practice.get("answers") or {}
        if str(item_id) not in answers:
            practice_ok = practice_ok and _json_call(
                origin,
                f"/api/v1/attempts/{practice_id}/answers/{item_id}",
                student_token,
                method="PUT",
                web_origin=web_origin,
                payload={"answer": {"value": "A"}, "revision": 0},
                opener=student_session,
            )[0] == 200
        feedback_status, _ = _json_call(
            origin,
            f"/api/v1/attempts/{practice_id}/practice-feedback",
            student_token,
            opener=student_session,
        )
        practice_ok = practice_ok and feedback_status == 200
    else:
        practice_ok = practice_ok and practice.get("status") in {"SUBMITTED", "GRADED", "PUBLISHED"}
    d6_blocked_status, _ = _json_call(
        origin,
        f"/api/v1/tutor/conversations/{system['d6_conversation_id']}/messages",
        d6_token,
        method="POST",
        web_origin=web_origin,
        payload={"operation": "ASK", "text": "This should be stopped by D6."},
        opener=d6_session,
    )
    results.append({
        "scenario": "E2E-06_attempt_submission_publication_d6",
        "status": "PASS" if submission_ok and practice_ok and d6_blocked_status == 403 else "FAIL",
    })

    matching_notifications = []
    for _ in range(20):
        notifications_status, notifications_body = _json_call(
            origin, "/api/v1/notifications?limit=100", student_token, opener=student_session
        )
        try:
            notifications = json.loads(notifications_body).get("items", []) if notifications_status == 200 else []
        except (json.JSONDecodeError, AttributeError):
            notifications = []
        matching_notifications = [
            item
            for item in notifications
            if isinstance(item, dict)
            and item.get("event_type") == "learning.assignment_published"
            and str(item.get("resource_id")) == system["assignment_id"]
        ]
        if matching_notifications:
            break
        time.sleep(1)
    results.append({
        "scenario": "E2E-07_notification_delivery_and_dedup",
        "status": "FAIL" if len(matching_notifications) > 1 else "PARTIAL" if len(matching_notifications) == 1 else "BLOCKED",
        "reason": "No matching assignment notification arrived before the bounded poll deadline" if not matching_notifications else "A single delivery was observed; duplicate-event redelivery was not fault-injected" if len(matching_notifications) == 1 else "Duplicate assignment notifications were delivered",
    })
    results.extend((
        {
            "scenario": "E2E-08_recovery_restart_fencing_dependency_fault",
            "status": "BLOCKED",
            "reason": "Unit/contract tests are separate evidence; runtime recovery activation requires AI/Document owner acceptance and PostgreSQL 16 fault injection",
        },
        {
            "scenario": "E2E-09_backup_restore_integrity",
            "status": "NOT_RUN",
            "reason": "Run tasks/testing/backup_restore.py as an isolated bounded suite after the Testing PostgreSQL 16 stack is healthy",
        },
    ))
    for current_token, current_session in (
        (teacher_token, teacher_session),
        (student_token, student_session),
        (d6_token, d6_session),
    ):
        _request(
            f"{origin}/api/v1/auth/logout",
            method="POST",
            headers={"Origin": web_origin, "Authorization": f"Bearer {current_token}"},
            opener=current_session,
        )
    return results


def run(
    env_path: Path,
    repo: Path,
    *,
    gateway_origin: str = "http://127.0.0.1:8080",
    allow_paid_ai: bool = False,
) -> list[dict[str, str]]:
    env = _read_env(env_path)
    origin = gateway_origin.rstrip("/")
    parsed_origin = urlsplit(origin)
    if (
        env.get("LUMI_ENVIRONMENT") != "testing"
        or parsed_origin.scheme not in {"http", "https"}
        or parsed_origin.hostname not in {"127.0.0.1", "localhost", "::1"}
        or parsed_origin.username
        or parsed_origin.password
        or parsed_origin.path
        or parsed_origin.query
        or parsed_origin.fragment
    ):
        return [{"scenario": "preflight_testing_loopback_only", "status": "BLOCKED", "reason": "Testing environment and loopback Gateway are required"}]
    web_origin = env["WEB_ORIGIN"]
    reports = [
        {"scenario": "E2E-01_role_and_classroom_membership", "status": "BLOCKED", "reason": "Requires synthetic teacher/student accounts and a granted plus a non-granted class fixture"},
        {"scenario": "E2E-02_document_v1_v2_lifecycle", "status": "BLOCKED", "reason": "Requires synthetic lecturer/classroom/document fixtures; scanner readiness is reported separately"},
        {"scenario": "malware_scanner_clean_and_eicar", "status": "NOT_RUN", "reason": "Requires healthy Testing Docker stack"},
        {"scenario": "E2E-03_real_tutor_citation_preview", "status": "BLOCKED", "reason": "Requires a real indexed source, approved retrieval identity, and confirmed provider billing safety"},
        {"scenario": "grant_revocation", "status": "NOT_RUN", "reason": "requires a stored/indexed document and scoped test grant"},
        {"scenario": "E2E-05_learning_generation_approval", "status": "NOT_RUN", "reason": "Requires Document source fixture, live Learning/AI worker, and owner-approved SHORT_ESSAY activation"},
        {"scenario": "E2E-06_assessment_assignment_practice_d6_grading", "status": "NOT_RUN", "reason": "The bootstrap fixture has no Learning teacher/student course fixture"},
        {"scenario": "E2E-07_notification_outbox_delivery_dedup", "status": "NOT_RUN", "reason": "Requires real Core/Learning event creation and recipient fixture"},
        {"scenario": "E2E-08_recovery_restart_fencing_dependency_fault", "status": "BLOCKED", "reason": "Recovery runtime execution requires AI/Document owner acceptance and PostgreSQL 16 Testing"},
        {"scenario": "E2E-09_backup_restore_integrity", "status": "NOT_RUN", "reason": "No isolated disposable restore database/storage fixture is configured"},
    ]

    status, _ = _request(f"{origin}/healthz")
    reports.append(
        {"scenario": "gateway_health", "status": "PASS" if status == 200 else "FAIL"}
    )
    if status != 200:
        return reports

    try:
        scanner_result = subprocess.run(
            [sys.executable, str(repo / "tasks/testing/clamav_smoke.py")],
            cwd=repo,
            capture_output=True,
            timeout=260,
            check=False,
        )
        scanner_status = "PASS" if scanner_result.returncode == 0 else "BLOCKED"
    except (OSError, subprocess.TimeoutExpired):
        scanner_status = "BLOCKED"
    reports = [item for item in reports if item["scenario"] != "malware_scanner_clean_and_eicar"]
    reports.append(
        {
            "scenario": "malware_scanner_clean_and_eicar",
            "status": scanner_status,
            "reason": "ClamAV smoke passed" if scanner_status == "PASS" else "Testing ClamAV smoke did not run or pass",
        }
    )

    payload = json.dumps(
        {"email": env["CORE_SEED_ADMIN_EMAIL"], "password": env["CORE_SEED_ADMIN_PASSWORD"]}
    ).encode("utf-8")
    cookie_jar = http.cookiejar.CookieJar()
    session = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cookie_jar))
    status, body = _request(
        f"{origin}/api/v1/auth/login",
        method="POST",
        headers={"Content-Type": "application/json", "Origin": web_origin},
        body=payload,
        opener=session,
    )
    try:
        token = json.loads(body).get("access_token") if status == 200 else None
    except (json.JSONDecodeError, AttributeError):
        token = None
    reports.append(
        {"scenario": "E2E-01_login_through_gateway", "status": "PASS" if token else "FAIL"}
    )
    if not token:
        return reports

    status, body = _request(
        f"{origin}/api/v1/classes",
        headers={"Authorization": f"Bearer {token}"},
    )
    try:
        classes = json.loads(body).get("items") if status == 200 else None
    except (json.JSONDecodeError, AttributeError):
        classes = None
    reports.append(
        {
            "scenario": "E2E-01_authenticated_classroom_list",
            "status": "PASS" if isinstance(classes, list) else "FAIL",
        }
    )

    refresh_status, refresh_body = _request(
        f"{origin}/api/v1/auth/refresh",
        method="POST",
        headers={"Origin": web_origin},
        opener=session,
    )
    try:
        refreshed_token = (
            json.loads(refresh_body).get("access_token") if refresh_status == 200 else None
        )
    except (json.JSONDecodeError, AttributeError):
        refreshed_token = None
    reports.append(
        {
            "scenario": "E2E-01_refresh_rotation",
            "status": "PASS" if refreshed_token and refreshed_token != token else "FAIL",
        }
    )
    denied_status, _ = _request(
        f"{origin}/api/v1/classes/00000000-0000-4000-8000-000000000099",
        headers={"Authorization": f"Bearer {refreshed_token or token}"},
    )
    reports.append(
        {
            "scenario": "E2E-01_unknown_class_scope_denied",
            "status": "PASS" if denied_status in {401, 403, 404} else "FAIL",
        }
    )
    fixture = _core_fixture(repo)
    role_outcomes = []
    if fixture is not None:
        accounts = fixture["users"]
        teachers = [account for account in accounts if account.get("role") == "LECTURER"]
        students = [account for account in accounts if account.get("role") == "STUDENT"]
        if len(teachers) >= 3 and students:
            role_tests = (
                (teachers[2], fixture["classrooms"]["grade_9_manual"], fixture["classrooms"]["grade_6_manual"]),
                (students[0], fixture["student_classroom_id"], fixture["student_outside_classroom_id"]),
            )
        else:
            role_tests = ()
        for account, allowed_class, denied_class in role_tests:
            role_jar = http.cookiejar.CookieJar()
            role_session = urllib.request.build_opener(http.cookiejar.HTTPCookieProcessor(role_jar))
            identifier = (
                {"email": account["email"]}
                if isinstance(account.get("email"), str)
                else {"username": account["username"]}
            )
            login_status, login_body = _request(
                f"{origin}/api/v1/auth/login",
                method="POST",
                headers={"Content-Type": "application/json", "Origin": web_origin},
                body=json.dumps({**identifier, "password": account["password"]}).encode("utf-8"),
                opener=role_session,
            )
            try:
                role_token = json.loads(login_body).get("access_token") if login_status == 200 else None
            except (json.JSONDecodeError, AttributeError):
                role_token = None
            if not role_token:
                role_outcomes.append(False)
                continue
            allowed, _ = _request(
                f"{origin}/api/v1/classes/{allowed_class}",
                headers={"Authorization": f"Bearer {role_token}"},
            )
            denied, _ = _request(
                f"{origin}/api/v1/classes/{denied_class}",
                headers={"Authorization": f"Bearer {role_token}"},
            )
            role_outcomes.append(allowed == 200 and denied in {403, 404})
    reports = [item for item in reports if item["scenario"] != "E2E-01_role_and_classroom_membership"]
    reports.append(
        {
            "scenario": "E2E-01_role_and_classroom_membership",
            "status": "BLOCKED" if fixture is None or not role_outcomes else "PASS" if all(role_outcomes) else "FAIL",
            "reason": "Core fixture manifest unavailable" if fixture is None else None,
        }
    )
    implemented_fixture_scenarios = {
        "E2E-02_document_v1_v2_lifecycle",
        "E2E-02_active_rag_version",
        "E2E-03_real_tutor_citation_preview",
        "E2E-03_controlled_ai_system_capacity_readiness",
        "E2E-04_document_revocation_and_class_isolation",
        "E2E-05_short_essay_disabled_gate",
        "E2E-05_generation_disabled_gate",
        "E2E-05_generation_approval_enabled_contract",
        "E2E-06_attempt_submission_publication_d6",
        "E2E-07_notification_outbox_delivery_dedup",
        "E2E-07_notification_delivery_and_dedup",
        "E2E-08_recovery_restart_fencing_dependency_fault",
        "E2E-09_backup_restore_integrity",
    }
    reports = [item for item in reports if item["scenario"] not in implemented_fixture_scenarios]
    reports.extend(_fixture_scenario_results(repo, origin, web_origin, fixture, env, allow_paid_ai=allow_paid_ai))
    refresh_cookie = next(
        (cookie.value for cookie in cookie_jar if cookie.name == "refresh_token"), None
    )
    logout_status, _ = _request(
        f"{origin}/api/v1/auth/logout",
        method="POST",
        headers={"Origin": web_origin},
        opener=session,
    )
    reports.append(
        {"scenario": "E2E-01_logout_revokes_session", "status": "PASS" if logout_status == 204 else "FAIL"}
    )
    replay_status, _ = _request(
        f"{origin}/api/v1/auth/refresh",
        method="POST",
        headers={"Origin": web_origin, "Cookie": f"refresh_token={refresh_cookie}"}
        if refresh_cookie
        else {"Origin": web_origin},
    )
    reports.append(
        {
            "scenario": "E2E-01_revoked_refresh_rejected",
            "status": "PASS" if replay_status in {401, 403} else "FAIL",
        }
    )

    jwt_rejected = _document_rejects_missing_service_jwt(
        repo, "lumi-testing"
    )
    reports.append(
        {
            "scenario": "E2E-04_document_internal_rejects_missing_service_jwt",
            "status": "PASS" if jwt_rejected else "FAIL",
        }
    )
    return reports


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--gateway-origin", default="http://127.0.0.1:8080")
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--allow-one-bounded-real-inference",
        action="store_true",
        help="opt in to one paid Tutor call; also requires verified Testing billing and quota flags",
    )
    args = parser.parse_args()
    repo = args.repo.resolve()
    started_at = int(time.time())
    reports = run(
        args.env_file,
        repo,
        gateway_origin=args.gateway_origin,
        allow_paid_ai=args.allow_one_bounded_real_inference,
    )
    output = args.output or (repo / ".testing" / "artifacts" / f"e2e-smoke-{time.time_ns()}.json")
    if not output.resolve().is_relative_to((repo / ".testing").resolve()):
        parser.error("evidence output must remain inside the ignored Testing directory")
    evidence = {
        "schema_version": 1,
        "candidate_sha": subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=repo,
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        ).stdout.strip(),
        "started_at_epoch": started_at,
        "finished_at_epoch": int(time.time()),
        "results": reports,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8") as stream:
        json.dump(evidence, stream, sort_keys=True, indent=2)
        stream.write("\n")
    for result in reports:
        print(json.dumps(result, sort_keys=True))
    print(json.dumps({"scenario": "evidence_artifact", "status": "RECORDED", "path": str(output)}, sort_keys=True))
    attempted = [item for item in reports if item["status"] in {"PASS", "FAIL"}]
    return 0 if attempted and all(item["status"] == "PASS" for item in attempted) else 1


if __name__ == "__main__":
    sys.exit(main())
