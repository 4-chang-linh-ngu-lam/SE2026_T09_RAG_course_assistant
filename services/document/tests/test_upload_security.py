import asyncio
import hashlib
import json
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path

import pytest
from conftest import DOCUMENTS, bearer

from app.common.config import Settings
from app.common.errors import AppError


def write_signature_snapshot(root: Path, *, created_at: datetime | None = None) -> Path:
    snapshot_id = "a" * 32
    snapshot = root / "snapshots" / snapshot_id
    snapshot.mkdir(parents=True)
    built = (created_at or datetime.now(UTC)).isoformat()
    files = []
    for name, content in (("main.cvd", b"main signatures"), ("daily.cvd", b"daily signatures")):
        path = snapshot / name
        path.write_bytes(content)
        files.append(
            {"name": name, "size": len(content), "sha256": hashlib.sha256(content).hexdigest()}
        )
    (snapshot / "manifest.json").write_text(
        json.dumps(
            {
                "format": "lumi-clamav-signatures-v1",
                "snapshot": snapshot_id,
                "created_at": built,
                "source_build_at": built,
                "files": files,
            }
        ),
        encoding="utf-8",
    )
    (root / "active.json").write_text(json.dumps({"snapshot": snapshot_id}), encoding="utf-8")
    return snapshot
from app.common.upload_security import (
    ClamAVScanner,
    MalwareDetected,
    MalwareScannerUnavailable,
    OnDemandClamAVScanner,
    create_upload_scanner,
)


def test_first_and_version_uploads_are_scanned_before_storage(client):
    scanner = client.app.state.upload_scanner
    headers = bearer("primary")
    first = client.post(
        DOCUMENTS,
        data={"title": "Safe source"},
        files={"file": ("lesson.txt", b"safe source", "text/plain")},
        headers=headers,
    )
    assert first.status_code == 201
    document_id = first.json()["id"]

    second = client.post(
        f"{DOCUMENTS}/{document_id}/versions",
        files={"file": ("lesson-v2.txt", b"safe source v2", "text/plain")},
        headers=headers,
    )
    assert second.status_code == 201
    assert scanner.scanned == [
        ("lesson.txt", "text/plain", b"safe source"),
        ("lesson-v2.txt", "text/plain", b"safe source v2"),
    ]


@pytest.mark.parametrize(
    ("exception", "status", "code"),
    [
        (MalwareDetected("test signature"), 422, "MALWARE_DETECTED"),
        (MalwareScannerUnavailable("test unavailable"), 503, "UPLOAD_SECURITY_UNAVAILABLE"),
    ],
)
def test_upload_fails_closed_before_document_or_blob_creation(
    client, upload, exception, status, code
):
    class RejectingScanner:
        async def scan(self, *_args, **_kwargs):
            raise exception

    client.app.state.upload_scanner = RejectingScanner()
    response = upload(title="Rejected source")

    assert response.status_code == status
    assert response.json()["error"]["code"] == code
    assert client.get(DOCUMENTS, headers=bearer("primary")).json()["items"] == []


def test_on_demand_scanner_stages_bounded_bytes_and_handles_clamav_exit_codes(tmp_path, monkeypatch):
    signatures = tmp_path / "signatures"
    signatures.mkdir()
    snapshot = write_signature_snapshot(signatures)
    monkeypatch.setattr("app.common.upload_security.shutil.which", lambda _name: "/usr/bin/clamscan")
    staged = []

    class Process:
        def __init__(self, code):
            self.code = code
            self.returncode = None

        async def wait(self):
            self.returncode = self.code
            return self.code

        def kill(self):
            self.returncode = -9

    async def run_process(*args, **_kwargs):
        database_dir = args[args.index("--database") + 1]
        assert Path(database_dir) == snapshot
        staged.append((args[-1], Path(args[-1]).read_bytes()))
        return Process(0)

    from pathlib import Path

    monkeypatch.setattr("app.common.upload_security.asyncio.create_subprocess_exec", run_process)
    stream = BytesIO(b"safe document")
    scanner = OnDemandClamAVScanner(
        "clamscan", signatures, timeout=2, max_file_bytes=1024
    )
    asyncio.run(scanner.scan(stream, filename="safe.txt", mime_type="text/plain"))
    assert staged and staged[0][1] == b"safe document"
    assert stream.tell() == 0

    async def infected_process(*_args, **_kwargs):
        return Process(1)

    monkeypatch.setattr(
        "app.common.upload_security.asyncio.create_subprocess_exec", infected_process
    )
    with pytest.raises(MalwareDetected):
        asyncio.run(scanner.scan(BytesIO(b"infected"), filename="eicar.txt", mime_type="text/plain"))


def test_on_demand_scanner_rejects_stale_or_modified_signature_snapshots(tmp_path, monkeypatch):
    monkeypatch.setattr("app.common.upload_security.shutil.which", lambda _name: "/usr/bin/clamscan")
    stale_root = tmp_path / "stale"
    stale_root.mkdir()
    write_signature_snapshot(stale_root, created_at=datetime.now(UTC) - timedelta(days=4))
    stale = OnDemandClamAVScanner(
        "clamscan", stale_root, timeout=2, max_file_bytes=1024,
        max_signature_age_seconds=3 * 24 * 60 * 60,
    )
    with pytest.raises(MalwareScannerUnavailable, match="invalid or stale"):
        asyncio.run(stale.check_ready())

    damaged_root = tmp_path / "damaged"
    damaged_root.mkdir()
    snapshot = write_signature_snapshot(damaged_root)
    (snapshot / "daily.cvd").write_bytes(b"tampered")
    damaged = OnDemandClamAVScanner(
        "clamscan", damaged_root, timeout=2, max_file_bytes=1024
    )
    with pytest.raises(MalwareScannerUnavailable, match="invalid or stale"):
        asyncio.run(damaged.check_ready())


def test_clamd_instream_protocol_is_bounded_and_fails_on_infected_response(monkeypatch):
    writes = []

    class Writer:
        def write(self, value):
            writes.append(value)

        async def drain(self):
            return None

        def close(self):
            return None

        async def wait_closed(self):
            return None

    async def open_connection(_host, _port):
        reader = asyncio.StreamReader()
        reader.feed_data(b"stream: Eicar-Test-Signature FOUND\0")
        reader.feed_eof()
        return reader, Writer()

    monkeypatch.setattr("app.common.upload_security.asyncio.open_connection", open_connection)
    scanner = ClamAVScanner(
        "clamav.test", 3310, connect_timeout_seconds=1, read_timeout_seconds=1,
        max_file_bytes=1024,
    )
    stream = BytesIO(b"eicar")
    with pytest.raises(MalwareDetected):
        asyncio.run(scanner.scan(stream, filename="eicar.txt", mime_type="text/plain"))
    assert writes[0] == b"zINSTREAM\0"
    assert writes[1] == b"\0\0\0\x05"
    assert writes[2] == b"eicar"
    assert writes[3] == b"\0\0\0\0"
    assert stream.tell() == 0


def test_upload_scanner_factory_fails_closed_without_a_clamd_endpoint():
    with pytest.raises(AppError) as error:
        create_upload_scanner(Settings(document_malware_scanner_mode="clamd"))

    assert error.value.status_code == 503
    assert error.value.code == "UPLOAD_SECURITY_UNAVAILABLE"
