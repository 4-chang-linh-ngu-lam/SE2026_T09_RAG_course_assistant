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


def run(env_path: Path, repo: Path, *, gateway_origin: str = "http://127.0.0.1:8080") -> list[dict[str, str]]:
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
        {"scenario": "E2E-02_document_v1_v2_lifecycle", "status": "BLOCKED", "reason": "Document upload remains fail-closed until a malware scanner and indexed document fixture are configured"},
        {"scenario": "E2E-03_real_tutor_citation_preview", "status": "BLOCKED", "reason": "Requires a real indexed source, approved retrieval identity, and confirmed provider billing safety"},
        {"scenario": "grant_revocation", "status": "NOT_RUN", "reason": "requires a stored/indexed document and scoped test grant"},
        {"scenario": "E2E-05_learning_generation_approval", "status": "NOT_RUN", "reason": "Requires Document source fixture, live Learning/AI worker, and owner-approved SHORT_ESSAY activation"},
        {"scenario": "E2E-06_assessment_assignment_practice_d6_grading", "status": "NOT_RUN", "reason": "The bootstrap fixture has no Learning teacher/student course fixture"},
        {"scenario": "E2E-07_notification_outbox_delivery_dedup", "status": "NOT_RUN", "reason": "Requires real Core/Learning event creation and recipient fixture"},
        {"scenario": "E2E-08_recovery_restart_fencing_dependency_fault", "status": "NOT_RUN", "reason": "Requires indexed source, restart/fault runtime and owner-accepted recovery contract"},
        {"scenario": "E2E-09_backup_restore_integrity", "status": "NOT_RUN", "reason": "No isolated disposable restore database/storage fixture is configured"},
    ]

    status, _ = _request(f"{origin}/healthz")
    reports.append(
        {"scenario": "gateway_health", "status": "PASS" if status == 200 else "FAIL"}
    )
    if status != 200:
        return reports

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
    role_fixture_names = (
        "E2E_TEACHER_EMAIL",
        "E2E_TEACHER_PASSWORD",
        "E2E_STUDENT_EMAIL",
        "E2E_STUDENT_PASSWORD",
        "E2E_CLASSROOM_ID",
        "E2E_OUTSIDE_CLASSROOM_ID",
    )
    if all(env.get(name) for name in role_fixture_names):
        role_outcomes = []
        for role in ("TEACHER", "STUDENT"):
            role_jar = http.cookiejar.CookieJar()
            role_session = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(role_jar))
            login_status, login_body = _request(
                f"{origin}/api/v1/auth/login",
                method="POST",
                headers={"Content-Type": "application/json", "Origin": web_origin},
                body=json.dumps({
                    "email": env[f"E2E_{role}_EMAIL"],
                    "password": env[f"E2E_{role}_PASSWORD"],
                }).encode("utf-8"),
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
                f"{origin}/api/v1/classes/{env['E2E_CLASSROOM_ID']}",
                headers={"Authorization": f"Bearer {role_token}"},
            )
            denied, _ = _request(
                f"{origin}/api/v1/classes/{env['E2E_OUTSIDE_CLASSROOM_ID']}",
                headers={"Authorization": f"Bearer {role_token}"},
            )
            role_outcomes.append(allowed == 200 and denied in {403, 404})
        reports = [item for item in reports if item["scenario"] != "E2E-01_role_and_classroom_membership"]
        reports.append({"scenario": "E2E-01_role_and_classroom_membership", "status": "PASS" if all(role_outcomes) else "FAIL"})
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
    args = parser.parse_args()
    repo = args.repo.resolve()
    started_at = int(time.time())
    reports = run(args.env_file, repo, gateway_origin=args.gateway_origin)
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
