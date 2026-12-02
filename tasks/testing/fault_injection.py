"""Owner-gated recovery fault tests for the isolated Testing Compose stack."""

from __future__ import annotations

import argparse
import base64
import concurrent.futures
import hashlib
import json
import os
import subprocess
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from tasks.testing.fixture_producer import (
    TestingApi,
    _items,
    _read_env,
    _source_ids,
    _synthetic_pdf,
)

ROOT = Path(__file__).resolve().parents[2]
TESTING_DIR = ROOT / ".testing"
ENV_FILE = TESTING_DIR / "testing.env"
ACCEPTANCE_ENV = TESTING_DIR / "acceptance.env"
SYSTEM_MANIFEST = TESTING_DIR / "fixtures" / "system-manifest.json"
CORE_MANIFEST = TESTING_DIR / "fixtures" / "core-manifest.json"
ARTIFACTS = TESTING_DIR / "artifacts"
PROJECT = "lumi-testing"
SCENARIOS = (
    "worker_restart_durable_recovery",
    "lease_expiry_and_reclaim",
    "stale_worker_fencing",
    "duplicate_recovery_deduplication",
    "source_revoke_revalidation",
    "source_supersede_revalidation",
)


def _compose() -> list[str]:
    command = [
        "docker", "compose", "--project-name", PROJECT, "--env-file", str(ENV_FILE),
        "-f", str(ROOT / "compose.yaml"), "-f", str(ROOT / "compose.testing.yaml"),
    ]
    for profile in ("ai", "document", "learning", "gateway", "testing"):
        command.extend(("--profile", profile))
    return command


def _docker(argv: list[str], *, timeout: int = 30, env: dict[str, str] | None = None) -> str:
    result = subprocess.run(
        argv, cwd=ROOT, env=env or os.environ.copy(), capture_output=True,
        timeout=timeout, check=False,
    )
    if result.returncode:
        raise RuntimeError("Testing fault-injection container command failed")
    return result.stdout.decode("utf-8", errors="replace")


def _ai_python(code: str, *, stdin: bytes | None = None, timeout: int = 30) -> str:
    command = _compose() + ["exec", "-T", "ai", "python", "-c", code]
    result = subprocess.run(
        command, cwd=ROOT, input=stdin, capture_output=True, timeout=timeout, check=False,
    )
    if result.returncode:
        raise RuntimeError("AI Testing inspection command failed")
    return result.stdout.decode("utf-8", errors="replace").strip()


def _recovery_rows(version_id: str) -> list[dict[str, Any]]:
    version_id = str(uuid.UUID(version_id))
    code = f'''import json
from sqlalchemy import select, text
from app.common.db import Database
from app.config import Settings
from app.modules.indexing.models import IndexedDocumentVersion
from app.modules.indexing.recovery_models import IndexRecoveryJob
db=Database(Settings())
try:
 with db.SessionLocal() as session:
  session.execute(text("SET TRANSACTION READ ONLY"))
  rows=session.scalars(select(IndexRecoveryJob).where(IndexRecoveryJob.document_version_id == "{version_id}").order_by(IndexRecoveryJob.created_at, IndexRecoveryJob.id)).all()
  index=session.get(IndexedDocumentVersion,"{version_id}")
  current_ref=str(index.corpus_generation_id) if index and index.corpus_generation_id else None
  print(json.dumps([{{"id":str(r.id),"recovery_key":str(r.recovery_key),"status":r.status.value,"run_id":str(r.run_id) if r.run_id else None,"lease_until":r.lease_until.isoformat() if r.lease_until else None,"attempts":r.attempts,"document_job_id":str(r.document_job_id) if r.document_job_id else None,"result_index_ref":r.result_index_ref,"current_index_ref":current_ref,"error_code":r.error_code}} for r in rows],sort_keys=True))
finally:
 db.close()
'''
    try:
        value = json.loads(_ai_python(code))
    except (json.JSONDecodeError, TypeError):
        raise RuntimeError("AI recovery read-only status response is invalid") from None
    if not isinstance(value, list) or any(not isinstance(row, dict) for row in value):
        raise RuntimeError("AI recovery status response has an invalid shape")
    return value


def _corrupt_synthetic_index(version_id: str, document_id: str) -> dict[str, str]:
    version_id = str(uuid.UUID(version_id))
    document_id = str(uuid.UUID(document_id))
    code = f'''import base64,json
from pathlib import Path
from sqlalchemy import select,text
from app.common.db import Database
from app.config import Settings
from app.modules.indexing.models import IndexedDocumentVersion,IndexStatus
from rag.indexing.rag_corpus import load_index_bundle
s=Settings();db=Database(s)
try:
 with db.SessionLocal() as session:
  session.execute(text("SET TRANSACTION READ ONLY"))
  row=session.scalar(select(IndexedDocumentVersion).where(IndexedDocumentVersion.document_version_id == "{version_id}"))
  if row is None or row.document_id is None or str(row.document_id) != "{document_id}" or row.status != IndexStatus.READY or not row.corpus_generation_id or not row.artifact_path:
   raise RuntimeError("Synthetic version has no ready owned corpus")
  root=s.ai_index_root.resolve(strict=True); path=root / str(row.corpus_generation_id)
  if path.resolve(strict=True) != path or str(path) != row.artifact_path:
   raise RuntimeError("Synthetic corpus path failed containment checks")
  bundle=load_index_bundle(path)
  if set(bundle["sources"]) != {{"{version_id}"}}:
   raise RuntimeError("Synthetic corpus source identity differs")
  manifest=path / "manifest.json"; original=manifest.read_bytes()
  if not original or len(original) > 2_000_000:
   raise RuntimeError("Synthetic corpus manifest size is invalid")
  import hashlib
  print(json.dumps({{"generation_id":str(row.corpus_generation_id),"manifest_b64":base64.b64encode(original).decode("ascii"),"manifest_sha256":hashlib.sha256(original).hexdigest()}}))
finally:
 db.close()
'''
    try:
        payload = json.loads(_ai_python(code))
    except (json.JSONDecodeError, TypeError, KeyError):
        raise RuntimeError("Synthetic corpus fault setup response is invalid") from None
    if not isinstance(payload, dict) or not isinstance(payload.get("manifest_b64"), str):
        raise TypeError("Synthetic corpus fault setup response is incomplete")
    backup_dir = ARTIFACTS / "recovery-fault-backups"
    backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    payload["version_id"] = version_id
    backup_path = backup_dir / f"{version_id}-{payload['generation_id']}.json"
    if backup_path.exists():
        raise RuntimeError("A prior synthetic corpus backup requires recovery before another fault")
    temporary = backup_path.with_suffix(".tmp")
    temporary.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
    if os.name == "posix":
        os.chmod(temporary, 0o600)
    temporary.replace(backup_path)
    payload["backup_path"] = str(backup_path)
    generation_id = str(uuid.UUID(payload["generation_id"]))
    expected_sha256 = str(payload["manifest_sha256"])
    mutate = f'''import hashlib,json
from pathlib import Path
from app.config import Settings
root=Settings().ai_index_root.resolve(strict=True); directory=root / "{generation_id}"
if directory.resolve(strict=True) != directory or not directory.is_dir():
 raise RuntimeError("Synthetic index fault path failed containment checks")
manifest=directory/"manifest.json"; original=manifest.read_bytes()
if hashlib.sha256(original).hexdigest() != "{expected_sha256}":
 raise RuntimeError("Synthetic index changed between backup and fault injection")
manifest.write_bytes(b"{{\\\"testing_fault_injection\\\":")
print(json.dumps({{"status":"fault_injected"}}))
'''
    try:
        result = _ai_python(mutate)
        if json.loads(result).get("status") != "fault_injected":
            raise RuntimeError("Synthetic index fault injection was not confirmed")
    except (OSError, RuntimeError, subprocess.SubprocessError, json.JSONDecodeError):
        _restore_synthetic_index(generation_id, payload["manifest_b64"])
        backup_path.unlink(missing_ok=True)
        raise
    return payload


def _restore_synthetic_index(generation_id: str, manifest_b64: str) -> None:
    generation_id = str(uuid.UUID(generation_id))
    backup = base64.b64decode(manifest_b64, validate=True)
    code = f'''import base64,sys
from pathlib import Path
from app.config import Settings
root=Settings().ai_index_root.resolve(strict=True); directory=root / "{generation_id}"
if directory.resolve(strict=True) != directory or not directory.is_dir():
 raise RuntimeError("Synthetic index restore path failed containment checks")
data=base64.b64decode(sys.stdin.buffer.read(),validate=True)
if not data or len(data)>2000000:
 raise RuntimeError("Synthetic manifest restore payload is invalid")
(directory/"manifest.json").write_bytes(data)
'''
    result = subprocess.run(
        _compose() + ["exec", "-T", "ai", "python", "-c", code],
        cwd=ROOT, input=backup, capture_output=True, timeout=30, check=False,
    )
    if result.returncode:
        raise RuntimeError("Synthetic index manifest restore failed")


def _restore_pending_fault_backups() -> None:
    backup_dir = ARTIFACTS / "recovery-fault-backups"
    if not backup_dir.is_dir():
        return
    for path in sorted(backup_dir.glob("*.json")):
        payload = json.loads(path.read_text(encoding="utf-8"))
        generation_id = str(uuid.UUID(payload.get("generation_id", "")))
        version_id = str(uuid.UUID(payload.get("version_id", "")))
        if path.stem != f"{version_id}-{generation_id}" or not isinstance(payload.get("manifest_b64"), str):
            raise RuntimeError("Pending fault backup identity failed validation")
        _restore_synthetic_index(generation_id, payload["manifest_b64"])
        path.unlink()


def _teacher_student(core: dict[str, Any], system: dict[str, Any]) -> tuple[dict, dict]:
    teacher = next((item for item in core["users"] if str(item.get("user_id")) == str(system["document_owner_user_id"])), None)
    student = next((item for item in core["users"] if str(item.get("user_id")) == str(system["assignment_attempt_owner_user_id"])), None)
    if teacher is None or student is None:
        raise RuntimeError("Synthetic recovery owner/student fixture is missing")
    return teacher, student


def _api_pair(gateway: str, web_origin: str, teacher: dict, student: dict):
    teacher_api = TestingApi(gateway, web_origin, timeout_seconds=65)
    student_api = TestingApi(gateway, web_origin, timeout_seconds=65)
    return teacher_api, student_api, teacher_api.login(teacher), student_api.login(student)


def _trigger_recovery(api: TestingApi, token: str, system: dict, user_id: str) -> set[str]:
    conversation_id = system.get("tutor_conversations", {}).get(str(user_id))
    if not conversation_id:
        raise RuntimeError("Authorized synthetic Tutor conversation is missing")
    response = api.client.post(
        f"{api.origin}/api/v1/tutor/conversations/{conversation_id}/messages",
        headers={"Authorization": f"Bearer {token}", "Origin": api.web_origin, "Accept": "text/event-stream"},
        json={"operation": "ASK", "text": f"Quote the central idea in synthetic version {system['version_ids'][-1]}."},
    )
    if response.status_code != 200:
        raise RuntimeError("Authorized synthetic Tutor request failed during recovery trigger")
    found: set[str] = set()
    for line in response.text.splitlines():
        if line.startswith("data:"):
            try:
                found.update(_source_ids(json.loads(line[5:].strip())))
            except json.JSONDecodeError:
                continue
    return found


def _wait_row(version_id: str, *, known_ids: set[str], predicate, timeout: int = 120) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        rows = _recovery_rows(version_id)
        candidates = [row for row in rows if row["id"] not in known_ids]
        for row in reversed(candidates):
            if predicate(row):
                return row
        time.sleep(0.5)
    raise RuntimeError("Timed out waiting for the durable recovery job state")


def _worker_env(delay_seconds: int) -> dict[str, str]:
    env = os.environ.copy()
    env["AI_TESTING_RECOVERY_DELAY_SECONDS"] = str(delay_seconds)
    env["AI_STALE_OPERATION_SECONDS"] = "30"
    env["AI_TESTING_CONTROLLED_GENERATOR_ENABLED"] = "true"
    env["AI_TESTING_GENERATOR_FAULT_MODE"] = "none"
    env["AI_TESTING_LLAMA_MODE"] = "disabled"
    env["AI_TESTING_LLM_API_BASE"] = ""
    env["AI_TESTING_LLM_API_KEY"] = ""
    env["AI_TESTING_LLM_API_KEY_FILE"] = ""
    return env


def _owners_accepted(values: dict[str, str]) -> bool:
    return (
        values.get("AI_OWNER_RECOVERY_ACCEPTED", "").lower() == "true"
        and values.get("DOCUMENT_OWNER_RECOVERY_ACCEPTED", "").lower() == "true"
    )


def _public_environment(values: dict[str, str]) -> dict[str, str]:
    public = {}
    for name, value in values.items():
        if any(secret in name.upper() for secret in ("PASSWORD", "TOKEN", "SECRET", "KEY")):
            continue
        if "URL" in name.upper():
            parsed = urlsplit(value)
            value = f"{parsed.scheme}://{parsed.hostname or ''}:{parsed.port or ''}{parsed.path}"
        public[name] = value
    return public


def _owner_blocked_results() -> list[dict[str, Any]]:
    return [
        {
            "scenario": name,
            "status": "BLOCKED",
            "reason": "AI and Document owner acceptance for the current recovery contract is required before runtime fault injection",
        }
        for name in SCENARIOS
    ]


def _start_workers(count: int, delay_seconds: int) -> None:
    _docker(
        _compose() + ["up", "--detach", "--no-deps", "--scale", f"ai-worker={count}", "ai-worker"],
        timeout=60,
        env=_worker_env(delay_seconds),
    )


def _stop_workers() -> None:
    _docker(_compose() + ["stop", "--timeout", "10", "ai-worker"], timeout=30)


def _active_detail(api: TestingApi, token: str, system: dict) -> dict[str, Any]:
    result = api.request("GET", f"/api/v1/documents/{system['document_id']}", token)
    return result if isinstance(result, dict) else {}


def _wait_active_version(api: TestingApi, token: str, system: dict, version_id: str, timeout: int = 360) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        document = _active_detail(api, token, system)
        active = document.get("active_rag_version")
        if document.get("rag_ready") is True and isinstance(active, dict) and str(active.get("id")) == version_id:
            return document
        time.sleep(2)
    raise RuntimeError("Synthetic Document version did not become the active RAG version")


def _active_grant_id(api: TestingApi, token: str, system: dict) -> str:
    grants = _items(api.request("GET", f"/api/v1/documents/{system['document_id']}/grants?limit=100", token))
    current = next(
        (
            item for item in grants
            if str(item.get("classroom_id")) == str(system["classroom_id"])
            and item.get("revoked_at") is None
        ),
        None,
    )
    if current is None:
        raise RuntimeError("Active synthetic Document grant is unavailable")
    return str(current["id"])


def _save_system_manifest(system: dict[str, Any]) -> None:
    temporary = SYSTEM_MANIFEST.with_suffix(".tmp")
    temporary.write_text(json.dumps(system, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    if os.name == "posix":
        os.chmod(temporary, 0o600)
    temporary.replace(SYSTEM_MANIFEST)


def _invalidate_controlled_readiness(system: dict[str, Any]) -> None:
    system["controlled_ai_ready"] = False
    system["controlled_ai_readiness"] = {
        "ready": False,
        "reason": "Fault-injection scenario changed the active source lifecycle; rerun the fixture producer",
    }
    _save_system_manifest(system)
    load_path = TESTING_DIR / "load-fixture.json"
    try:
        load_fixture = json.loads(load_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    if load_fixture.get("namespace") != system.get("namespace"):
        raise RuntimeError("Load fixture belongs to a different synthetic namespace")
    load_fixture["controlled_ai_ready"] = False
    load_fixture["controlled_ai_readiness"] = system["controlled_ai_readiness"]
    temporary = load_path.with_suffix(".tmp")
    temporary.write_text(json.dumps(load_fixture, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    if os.name == "posix":
        os.chmod(temporary, 0o600)
    temporary.replace(load_path)


def _record_for_version(core: dict[str, Any], system: dict, *, baseline: set[str]) -> dict[str, Any]:
    version_id = str(system["version_ids"][-1])
    deadline = time.monotonic() + 600
    row = None
    while time.monotonic() < deadline:
        rows = _recovery_rows(version_id)
        row = next(
            (item for item in reversed(rows) if item["id"] not in baseline and item["status"] == "SUCCEEDED"),
            None,
        )
        if row is not None:
            break
        time.sleep(0.5)
    if row is None:
        raise RuntimeError("Recovery did not reach durable SUCCEEDED state before timeout")
    active_count = sum(
        item["status"] in {"ACCEPTED", "PROCESSING", "WAITING_DOCUMENT"}
        for item in _recovery_rows(version_id)
    )
    if active_count:
        raise RuntimeError("Recovery left an unexpected duplicate active execution")
    if not row.get("result_index_ref"):
        raise RuntimeError("Successful recovery did not return a verified index reference")
    if row.get("current_index_ref") != row["result_index_ref"]:
        raise RuntimeError("Recovered index reference differs from the currently published AI index")
    return row


def _run_restart_scenario(api, token, core, system) -> dict[str, Any]:
    version_id = str(system["version_ids"][-1])
    previous = {row["id"] for row in _recovery_rows(version_id)}
    backup = _corrupt_synthetic_index(version_id, system["document_id"])
    try:
        _stop_workers()
        _trigger_recovery(api, token, system, system["assignment_attempt_owner_user_id"])
        accepted = _wait_row(version_id, known_ids=previous, predicate=lambda row: row["status"] == "ACCEPTED")
        _start_workers(1, 30)
        _wait_row(version_id, known_ids=previous, predicate=lambda row: row["status"] == "PROCESSING" and row.get("run_id"), timeout=60)
        _docker(_compose() + ["kill", "ai-worker"], timeout=30)
        _start_workers(1, 30)
        final = _record_for_version(core, system, baseline=previous)
        if final["id"] != accepted["id"] or final["recovery_key"] != accepted["recovery_key"] or final["attempts"] < 2 or final["run_id"] is not None or final["result_index_ref"] == backup["generation_id"]:
            raise RuntimeError("Worker restart changed the durable recovery identity or failed to reclaim")
        active = _wait_active_version(api, token, system, version_id)
        return {"scenario": SCENARIOS[0], "status": "PASS", "job_id": final["id"], "attempts": final["attempts"], "active_version_id": active["active_rag_version"]["id"]}
    finally:
        _restore_synthetic_index(backup["generation_id"], backup["manifest_b64"])
        Path(backup["backup_path"]).unlink(missing_ok=True)
        _start_workers(1, 0)


def _run_lease_scenario(api, token, core, system) -> dict[str, Any]:
    version_id = str(system["version_ids"][-1])
    previous = {row["id"] for row in _recovery_rows(version_id)}
    backup = _corrupt_synthetic_index(version_id, system["document_id"])
    try:
        _stop_workers()
        _trigger_recovery(api, token, system, system["assignment_attempt_owner_user_id"])
        accepted = _wait_row(version_id, known_ids=previous, predicate=lambda row: row["status"] == "ACCEPTED")
        _start_workers(1, 30)
        first = _wait_row(version_id, known_ids=previous, predicate=lambda row: row["status"] == "PROCESSING" and row.get("run_id"), timeout=60)
        first_run = first["run_id"]
        lease = first.get("lease_until")
        if not lease:
            raise RuntimeError("Claimed recovery has no durable lease expiry")
        _stop_workers()
        lease_deadline = datetime.fromisoformat(lease).timestamp()
        remaining = max(0, lease_deadline - time.time() + 1)
        if remaining > 45:
            raise RuntimeError("Testing recovery lease exceeds the bounded fault-injection window")
        time.sleep(remaining)
        _start_workers(1, 0)
        reclaimed = _wait_row(
            version_id,
            known_ids=previous,
            predicate=lambda row: row["status"] == "PROCESSING" and row.get("run_id") != first_run,
            timeout=60,
        )
        final = _record_for_version(core, system, baseline=previous)
        if final["id"] != accepted["id"] or final["recovery_key"] != accepted["recovery_key"] or final["attempts"] < 2 or final["run_id"] is not None or reclaimed["run_id"] == first_run or final["result_index_ref"] == backup["generation_id"]:
            raise RuntimeError("Expired recovery lease was not safely reclaimed")
        return {"scenario": SCENARIOS[1], "status": "PASS", "job_id": final["id"], "attempts": final["attempts"], "lease_expired": True}
    finally:
        _restore_synthetic_index(backup["generation_id"], backup["manifest_b64"])
        Path(backup["backup_path"]).unlink(missing_ok=True)
        _start_workers(1, 0)


def _run_stale_worker_scenario(api, token, core, system) -> dict[str, Any]:
    version_id = str(system["version_ids"][-1])
    previous = {row["id"] for row in _recovery_rows(version_id)}
    backup = _corrupt_synthetic_index(version_id, system["document_id"])
    paused_id = None
    try:
        _stop_workers()
        _trigger_recovery(api, token, system, system["assignment_attempt_owner_user_id"])
        _wait_row(version_id, known_ids=previous, predicate=lambda row: row["status"] == "ACCEPTED")
        _start_workers(1, 30)
        old = _wait_row(version_id, known_ids=previous, predicate=lambda row: row["status"] == "PROCESSING" and row.get("run_id"), timeout=60)
        paused_id = _docker(_compose() + ["ps", "-q", "ai-worker"], timeout=15).splitlines()[0]
        _docker(["docker", "pause", paused_id], timeout=15)
        _start_workers(2, 30)
        fresh = _wait_row(
            version_id,
            known_ids=previous,
            predicate=lambda row: row["status"] == "PROCESSING" and row.get("run_id") != old["run_id"],
            timeout=90,
        )
        final = _record_for_version(core, system, baseline=previous)
        if final["run_id"] is not None or not final.get("result_index_ref") or final["result_index_ref"] == backup["generation_id"]:
            raise RuntimeError("Fenced recovery result did not remain terminal")
        _docker(["docker", "unpause", paused_id], timeout=15)
        paused_id = None
        time.sleep(32)
        unchanged = next((row for row in _recovery_rows(version_id) if row["id"] == final["id"]), None)
        if unchanged is None or unchanged["status"] != "SUCCEEDED" or unchanged["run_id"] is not None or unchanged["result_index_ref"] != final["result_index_ref"]:
            raise RuntimeError("Stale worker completion changed fenced recovery state")
        return {"scenario": SCENARIOS[2], "status": "PASS", "job_id": final["id"], "stale_run_id": old["run_id"], "winning_run_id": fresh["run_id"]}
    finally:
        if paused_id:
            subprocess.run(["docker", "unpause", paused_id], cwd=ROOT, capture_output=True, timeout=15, check=False)
        _restore_synthetic_index(backup["generation_id"], backup["manifest_b64"])
        Path(backup["backup_path"]).unlink(missing_ok=True)
        _start_workers(1, 0)


def _run_duplicate_scenario(api_factory, token_factory, core, system) -> dict[str, Any]:
    version_id = str(system["version_ids"][-1])
    previous = {row["id"] for row in _recovery_rows(version_id)}
    backup = _corrupt_synthetic_index(version_id, system["document_id"])
    try:
        _stop_workers()
        def request_once(_index):
            api, token = api_factory(), token_factory()
            try:
                _trigger_recovery(api, token, system, system["assignment_attempt_owner_user_id"])
            finally:
                api.close()
        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
            list(pool.map(request_once, range(5)))
        rows = [row for row in _recovery_rows(version_id) if row["id"] not in previous]
        if len(rows) != 1 or rows[0]["status"] not in {"ACCEPTED", "PROCESSING", "WAITING_DOCUMENT"}:
            raise RuntimeError("Duplicate Tutor recovery requests created more than one logical execution")
        _start_workers(1, 0)
        final = _record_for_version(core, system, baseline=previous)
        return {"scenario": SCENARIOS[3], "status": "PASS", "job_id": final["id"], "recovery_key": final["recovery_key"]}
    finally:
        _restore_synthetic_index(backup["generation_id"], backup["manifest_b64"])
        Path(backup["backup_path"]).unlink(missing_ok=True)
        _start_workers(1, 0)


def _run_source_change_scenario(
    teacher_api,
    teacher_token,
    student_api,
    student_token,
    core,
    system,
    *,
    supersede: bool,
) -> dict[str, Any]:
    version_id = str(system["version_ids"][-1])
    previous = {row["id"] for row in _recovery_rows(version_id)}
    backup = _corrupt_synthetic_index(version_id, system["document_id"])
    new_grant_id = None
    try:
        active_grant_id = _active_grant_id(teacher_api, teacher_token, system)
        system["grant_id"] = active_grant_id
        _save_system_manifest(system)
        _stop_workers()
        _trigger_recovery(student_api, student_token, system, system["assignment_attempt_owner_user_id"])
        accepted = _wait_row(version_id, known_ids=previous, predicate=lambda row: row["status"] == "ACCEPTED")
        _start_workers(1, 120 if supersede else 30)
        _wait_row(version_id, known_ids=previous, predicate=lambda row: row["status"] == "PROCESSING" and row.get("run_id"), timeout=60)
        if supersede:
            versions = _items(teacher_api.request("GET", f"/api/v1/documents/{system['document_id']}/versions?limit=100", teacher_token))
            v3 = next((item for item in versions if item.get("version_number") == 3), None)
            if v3 is None:
                teacher_api.request(
                    "POST",
                    f"/api/v1/documents/{system['document_id']}/versions",
                    teacher_token,
                    expected=(201,),
                    files={"file": ("synthetic-course-notes-v3.pdf", _synthetic_pdf(f"Synthetic Lumi source {system['namespace']}. Version three supersedes prior notes."), "application/pdf")},
                )
                versions = _items(teacher_api.request("GET", f"/api/v1/documents/{system['document_id']}/versions?limit=100", teacher_token))
                v3 = next(item for item in versions if item.get("version_number") == 3)
            v3_id = str(v3["id"])
            _wait_active_version(teacher_api, teacher_token, system, v3_id, timeout=360)
            _invalidate_controlled_readiness(system)
        else:
            result = teacher_api.request(
                "DELETE",
                f"/api/v1/documents/{system['document_id']}/grants/{active_grant_id}",
                teacher_token,
                expected=(204,),
            )
            del result
        deadline = time.monotonic() + 120
        failed = None
        while time.monotonic() < deadline:
            current = next((row for row in _recovery_rows(version_id) if row["id"] == accepted["id"]), None)
            if current is not None and current["status"] == "FAILED":
                failed = current
                break
            time.sleep(0.5)
        if failed is None or failed.get("result_index_ref") is not None:
            raise RuntimeError("Recovery did not fail closed after source authorization/version changed")
        if supersede:
            active = _active_detail(teacher_api, teacher_token, system).get("active_rag_version") or {}
            if str(active.get("id")) != v3_id:
                raise RuntimeError("Recovery changed the active pointer away from the superseding version")
            return {"scenario": SCENARIOS[5], "status": "PASS", "job_id": failed["id"], "active_version_id": v3_id, "error_code": failed["error_code"]}
        active = _active_detail(teacher_api, teacher_token, system).get("active_rag_version") or {}
        if str(active.get("id")) != version_id:
            raise RuntimeError("Revoked-source recovery changed the Document active-version pointer")
        query_sources = _trigger_recovery(student_api, student_token, system, system["assignment_attempt_owner_user_id"])
        if version_id in query_sources:
            raise RuntimeError("Tutor returned a citation after the source grant was revoked")
        restored = teacher_api.request(
            "POST",
            f"/api/v1/documents/{system['document_id']}/grants",
            teacher_token,
            expected=(200, 201),
            json_body={"classroom_id": system["classroom_id"]},
        )
        new_grant_id = str(restored["id"]) if isinstance(restored, dict) and restored.get("id") else None
        if new_grant_id:
            system["grant_id"] = new_grant_id
            system["controlled_ai_ready"] = False
            system["controlled_ai_readiness"] = {
                "ready": False,
                "reason": "Source grant was restored after fault injection; rerun the controlled Tutor probe",
            }
            _save_system_manifest(system)
            _invalidate_controlled_readiness(system)
        return {"scenario": SCENARIOS[4], "status": "PASS", "job_id": failed["id"], "source_revoked": True, "error_code": failed["error_code"]}
    finally:
        _restore_synthetic_index(backup["generation_id"], backup["manifest_b64"])
        Path(backup["backup_path"]).unlink(missing_ok=True)
        _start_workers(1, 0)


def _run_contract_tests(test_python: str) -> list[dict[str, Any]]:
    commands = (
        ("ai_recovery_contracts", [test_python, "-m", "pytest", "tests/test_index_recovery.py", "-q", "-p", "no:cacheprovider"], ROOT / "services/ai"),
        ("document_recovery_contracts", [test_python, "-m", "pytest", "tests/test_internal_api.py", "tests/test_ingestion_worker.py", "-q", "-p", "no:cacheprovider"], ROOT / "services/document"),
    )
    results = []
    for name, command, cwd in commands:
        started = time.monotonic()
        try:
            result = subprocess.run(command, cwd=cwd, capture_output=True, timeout=300, check=False)
        except subprocess.TimeoutExpired:
            results.append({"scenario": name, "status": "TIMEOUT", "timeout_seconds": 300})
            continue
        output = result.stdout.decode("utf-8", errors="replace") + result.stderr.decode("utf-8", errors="replace")
        summary = next((line.strip() for line in reversed(output.splitlines()) if " passed" in line or " failed" in line), "")
        results.append({
            "scenario": name,
            "status": "PASS" if result.returncode == 0 else "FAIL",
            "exit_code": result.returncode,
            "summary": summary,
            "elapsed_seconds": round(time.monotonic() - started, 2),
        })
    return results


def _write_evidence(candidate: str, results: list[dict[str, Any]], output: Path) -> Path:
    ARTIFACTS.mkdir(mode=0o700, parents=True, exist_ok=True)
    if output.exists():
        raise RuntimeError("Refusing to overwrite existing fault-injection evidence")
    output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    testing_values = _public_environment(_read_env(ENV_FILE)) if ENV_FILE.is_file() else {}
    acceptance_values = _public_environment(_read_env(ACCEPTANCE_ENV)) if ACCEPTANCE_ENV.is_file() else {}
    output.write_text(json.dumps({
        "schema_version": 1,
        "candidate_sha": candidate,
        "environment_fingerprint": hashlib.sha256(
            json.dumps({"testing": testing_values, "acceptance": acceptance_values}, sort_keys=True).encode()
        ).hexdigest(),
        "fixture_fingerprint": hashlib.sha256(SYSTEM_MANIFEST.read_bytes()).hexdigest() if SYSTEM_MANIFEST.is_file() else None,
        "results": results,
    }, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    if os.name == "posix":
        os.chmod(output, 0o600)
    return output


def run(*, gateway_origin: str) -> tuple[int, list[dict[str, Any]]]:
    api_origin = urlsplit(gateway_origin)
    if api_origin.hostname not in {"127.0.0.1", "localhost", "::1"} or api_origin.scheme not in {"http", "https"}:
        raise RuntimeError("Recovery fault injection accepts only a loopback Testing Gateway")
    testing = _read_env(ENV_FILE)
    if testing.get("LUMI_ENVIRONMENT") != "testing":
        raise RuntimeError("Recovery fault injection is Testing-only")
    core = json.loads(CORE_MANIFEST.read_text(encoding="utf-8"))
    system = json.loads(SYSTEM_MANIFEST.read_text(encoding="utf-8"))
    _restore_pending_fault_backups()
    if system.get("namespace") != core.get("namespace"):
        raise RuntimeError("Recovery fixture namespace differs from its Core Testing seed")
    contract_python = str(TESTING_DIR / "provision-venv" / "bin/python")
    results = _run_contract_tests(contract_python)
    if system.get("controlled_ai_ready") is not True:
        results.extend({
            "scenario": name,
            "status": "BLOCKED",
            "reason": "Testing controlled provider and exact active synthetic RAG corpus have not passed readiness verification",
        } for name in SCENARIOS)
        return 2, results
    acceptance = _read_env(ACCEPTANCE_ENV)
    if not _owners_accepted(acceptance):
        results.extend(_owner_blocked_results())
        return 2, results

    teacher, student = _teacher_student(core, system)
    teacher_api, student_api, teacher_token, student_token = _api_pair(
        gateway_origin, testing["WEB_ORIGIN"], teacher, student
    )
    try:
        try:
            results.append(_run_restart_scenario(student_api, student_token, core, system))
            results.append(_run_lease_scenario(student_api, student_token, core, system))
            results.append(_run_stale_worker_scenario(student_api, student_token, core, system))
            def new_api():
                return TestingApi(gateway_origin, testing["WEB_ORIGIN"], timeout_seconds=65)
            def new_token():
                api = new_api()
                try:
                    return api.login(student)
                finally:
                    api.close()
            results.append(_run_duplicate_scenario(new_api, new_token, core, system))
            results.append(_run_source_change_scenario(teacher_api, teacher_token, student_api, student_token, core, system, supersede=False))
            results.append(_run_source_change_scenario(teacher_api, teacher_token, student_api, student_token, core, system, supersede=True))
        except (OSError, RuntimeError, subprocess.SubprocessError, httpx.HTTPError) as error:
            results.append({"scenario": "recovery_fault_campaign", "status": "FAIL", "reason": str(error)})
    finally:
        try:
            teacher_api.logout(teacher_token)
        except (RuntimeError, httpx.HTTPError):
            pass
        try:
            student_api.logout(student_token)
        except (RuntimeError, httpx.HTTPError):
            pass
        teacher_api.close()
        student_api.close()
        try:
            _start_workers(1, 0)
        except RuntimeError:
            pass
    return (0 if all(item.get("status") == "PASS" for item in results) else 1), results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gateway-origin", default="http://127.0.0.1:8080")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        code, results = run(gateway_origin=args.gateway_origin)
    except (OSError, RuntimeError, TypeError, subprocess.SubprocessError, httpx.HTTPError) as error:
        code, results = 2, [{"scenario": "preflight", "status": "BLOCKED", "reason": str(error)}]
    candidate_result = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True,
        text=True, timeout=5, check=False,
    )
    candidate = candidate_result.stdout.strip() if candidate_result.returncode == 0 else "unknown"
    output = args.output or (ARTIFACTS / f"recovery-fault-injection-{time.time_ns()}.json")
    if not output.resolve().is_relative_to(TESTING_DIR.resolve()):
        parser.error("evidence output must remain under ignored .testing/")
    try:
        _write_evidence(candidate, results, output)
    except (OSError, RuntimeError) as error:
        print(json.dumps({"scenario": "evidence_artifact", "status": "FAIL", "reason": str(error)}))
        return 1
    for result in results:
        print(json.dumps(result, sort_keys=True))
    print(json.dumps({"scenario": "evidence_artifact", "status": "RECORDED", "path": str(output)}, sort_keys=True))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
