"""Small live-stack smoke: BFF login, authorized classroom read, and JWT rejection."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path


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


def _request(url: str, *, method: str = "GET", headers=None, body=None, timeout=8):
    request = urllib.request.Request(url, data=body, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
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


def run(env_path: Path, repo: Path) -> list[dict[str, str]]:
    env = _read_env(env_path)
    origin = "http://127.0.0.1:8080"
    web_origin = env["WEB_ORIGIN"]
    reports = [
        {"scenario": "document_upload_ingestion_indexing", "status": "BLOCKED", "reason": "Document fails closed without a malware scanner and accepted AI indexing configuration"},
        {"scenario": "tutor_grounded_citation", "status": "BLOCKED", "reason": "LLAMA_MODE is disabled and no approved model/provider is configured"},
        {"scenario": "grant_revocation", "status": "NOT_RUN", "reason": "requires a stored/indexed document and scoped test grant"},
        {"scenario": "learning_assignment_submission_grading", "status": "NOT_RUN", "reason": "the seeded Core fixture has no Learning teacher/student fixture"},
        {"scenario": "notification_delivery", "status": "NOT_RUN", "reason": "requires a live owner event and recipient fixture"},
        {"scenario": "dependency_failure_isolation", "status": "NOT_RUN", "reason": "requires runtime fault injection after service health"},
        {"scenario": "corpus_recovery", "status": "NOT_RUN", "reason": "requires a real indexed source and AI owner accepted recovery contract"},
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
    status, body = _request(
        f"{origin}/api/v1/auth/login",
        method="POST",
        headers={"Content-Type": "application/json", "Origin": web_origin},
        body=payload,
    )
    try:
        token = json.loads(body).get("access_token") if status == 200 else None
    except (json.JSONDecodeError, AttributeError):
        token = None
    reports.append(
        {"scenario": "login_through_gateway", "status": "PASS" if token else "FAIL"}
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
            "scenario": "authenticated_classroom_list",
            "status": "PASS" if isinstance(classes, list) else "FAIL",
        }
    )

    jwt_rejected = _document_rejects_missing_service_jwt(
        repo, "lumi-testing"
    )
    reports.append(
        {
            "scenario": "document_internal_rejects_missing_service_jwt",
            "status": "PASS" if jwt_rejected else "FAIL",
        }
    )
    return reports


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[2])
    args = parser.parse_args()
    reports = run(args.env_file, args.repo.resolve())
    for result in reports:
        print(json.dumps(result, sort_keys=True))
    attempted = [item for item in reports if item["status"] in {"PASS", "FAIL"}]
    return 0 if attempted and all(item["status"] == "PASS" for item in attempted) else 1


if __name__ == "__main__":
    sys.exit(main())
