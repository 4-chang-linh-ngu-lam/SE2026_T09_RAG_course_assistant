import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

from tasks.testing import e2e_smoke


def test_identity_smoke_exercises_login_refresh_logout_scope_and_jwt_denial(tmp_path, monkeypatch):
    sessions = {"refresh-1": True, "refresh-2": True}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, _format, *_args):
            return

        def _json(self, status, body, *, cookie=None, clear=False):
            payload = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            if cookie:
                self.send_header("Set-Cookie", f"refresh_token={cookie}; Path=/api/v1/auth; HttpOnly")
            if clear:
                self.send_header("Set-Cookie", "refresh_token=; Path=/api/v1/auth; Max-Age=0")
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self):
            if self.path == "/healthz":
                self._json(200, {"status": "ok"})
            elif self.path == "/api/v1/classes" and self.headers.get("Authorization"):
                self._json(200, {"items": [{"id": "class-test"}]})
            elif self.path.startswith("/api/v1/classes/"):
                self._json(404, {"detail": "NOT_FOUND"})
            else:
                self._json(404, {"detail": "NOT_FOUND"})

        def do_POST(self):
            if self.path == "/api/v1/auth/login":
                payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
                if payload != {"email": "seed@example.test", "password": "synthetic-only"}:
                    self._json(401, {"detail": "UNAUTHENTICATED"})
                else:
                    self._json(200, {"access_token": "access-1"}, cookie="refresh-1")
            elif self.path == "/api/v1/auth/refresh":
                cookie = self.headers.get("Cookie", "")
                token = next((part.split("=", 1)[1] for part in cookie.split(";") if part.strip().startswith("refresh_token=")), "")
                if not sessions.get(token):
                    self._json(401, {"detail": "UNAUTHENTICATED"})
                else:
                    sessions[token] = False
                    sessions["refresh-2"] = True
                    self._json(200, {"access_token": "access-2"}, cookie="refresh-2")
            elif self.path == "/api/v1/auth/logout":
                cookie = self.headers.get("Cookie", "")
                token = next((part.split("=", 1)[1] for part in cookie.split(";") if part.strip().startswith("refresh_token=")), "")
                sessions[token] = False
                self.send_response(204)
                self.send_header("Set-Cookie", "refresh_token=; Path=/api/v1/auth; Max-Age=0")
                self.end_headers()
            else:
                self._json(404, {"detail": "NOT_FOUND"})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    monkeypatch.setattr(e2e_smoke, "_document_rejects_missing_service_jwt", lambda *_args: True)
    monkeypatch.setattr(
        e2e_smoke.subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(returncode=2),
    )
    env_file = tmp_path / "testing.env"
    env_file.write_text(
        "LUMI_ENVIRONMENT=testing\n"
        "CORE_SEED_ADMIN_EMAIL=seed@example.test\n"
        "CORE_SEED_ADMIN_PASSWORD=synthetic-only\n"
        "WEB_ORIGIN=http://127.0.0.1:8080\n",
        encoding="utf-8",
    )
    try:
        reports = e2e_smoke.run(
            env_file,
            Path.cwd(),
            gateway_origin=f"http://127.0.0.1:{server.server_port}",
        )
    finally:
        server.shutdown()
        server_thread.join(timeout=3)
        server.server_close()

    observed = {entry["scenario"]: entry["status"] for entry in reports}
    assert observed["E2E-01_login_through_gateway"] == "PASS"
    assert observed["E2E-01_authenticated_classroom_list"] == "PASS"
    assert observed["E2E-01_refresh_rotation"] == "PASS"
    assert observed["E2E-01_logout_revokes_session"] == "PASS"
    assert observed["E2E-01_revoked_refresh_rejected"] == "PASS"
    assert observed["E2E-01_unknown_class_scope_denied"] == "PASS"
    assert observed["E2E-04_document_internal_rejects_missing_service_jwt"] == "PASS"
    assert observed["malware_scanner_clean_and_eicar"] == "BLOCKED"


def test_identity_smoke_blocks_non_testing_or_non_loopback_targets(tmp_path):
    env_file = tmp_path / "testing.env"
    env_file.write_text("LUMI_ENVIRONMENT=testing\nWEB_ORIGIN=http://127.0.0.1:8080\n", encoding="utf-8")

    result = e2e_smoke.run(env_file, Path.cwd(), gateway_origin="https://example.com")

    assert result == [{
        "scenario": "preflight_testing_loopback_only",
        "status": "BLOCKED",
        "reason": "Testing environment and loopback Gateway are required",
    }]


def test_missing_system_manifest_reports_recovery_and_backup_suites_as_blocked(tmp_path):
    reports = e2e_smoke._fixture_scenario_results(
        tmp_path,
        "http://127.0.0.1:8080",
        "http://127.0.0.1:8080",
        {"users": []},
        {"LUMI_ENVIRONMENT": "testing"},
        allow_paid_ai=False,
    )

    by_name = {item["scenario"]: item for item in reports}
    assert by_name["E2E-03_controlled_ai_system_capacity_readiness"]["status"] == "BLOCKED"
    assert by_name["E2E-08_recovery_restart_fencing_dependency_fault"]["status"] == "BLOCKED"
    assert by_name["E2E-09_backup_restore_integrity"]["status"] == "BLOCKED"
