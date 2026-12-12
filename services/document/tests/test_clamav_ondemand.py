import asyncio
from io import BytesIO

import pytest

from document_service.clamav_ondemand import OnDemandClamAVScanner
from document_service.upload_security import MalwareDetected, MalwareScannerUnavailable


@pytest.fixture
def scanner(tmp_path, monkeypatch):
    (tmp_path / "daily.cvd").write_bytes(b"signatures")
    monkeypatch.setattr("document_service.clamav_ondemand.shutil.which", lambda _: "clamscan")
    return OnDemandClamAVScanner("clamscan", tmp_path, timeout=1, max_file_bytes=10)


@pytest.mark.anyio
@pytest.mark.parametrize("returncode", [0, 1, 2])
async def test_scanner_exit_status_is_fail_closed(scanner, monkeypatch, returncode):
    class Process:
        def __init__(self):
            self.returncode = None

        async def wait(self):
            self.returncode = returncode
            return returncode

    calls = []

    async def launch(*args, **kwargs):
        calls.append((args, kwargs))
        return Process()

    monkeypatch.setattr("document_service.clamav_ondemand.asyncio.create_subprocess_exec", launch)
    stream = BytesIO(b"content")
    expected = MalwareDetected if returncode == 1 else MalwareScannerUnavailable
    if returncode:
        with pytest.raises(expected):
            await scanner.scan(stream, filename="file.pdf", mime_type="application/pdf")
    else:
        await scanner.scan(stream, filename="file.pdf", mime_type="application/pdf")
    assert stream.tell() == 0
    assert "--alert-exceeds-max=yes" in calls[0][0]


@pytest.mark.anyio
async def test_scanner_rejects_missing_signature_and_oversize(scanner):
    with pytest.raises(MalwareScannerUnavailable, match="size limit"):
        await scanner.scan(BytesIO(b"x" * 11), filename="x", mime_type="application/pdf")
    (scanner.signatures / "daily.cvd").unlink()
    with pytest.raises(MalwareScannerUnavailable, match="signatures unavailable"):
        await scanner.check_ready()


@pytest.mark.anyio
async def test_scanner_timeout_kills_process_and_cleans_file(scanner, monkeypatch):
    scanner.timeout = 0.01
    paths = []

    class Process:
        returncode = None
        killed = False

        async def wait(self):
            if not self.killed:
                await asyncio.Event().wait()
            self.returncode = -1
            return -1

        def kill(self):
            self.killed = True

    process = Process()

    async def launch(*args, **kwargs):
        paths.append(args[-1])
        return process

    monkeypatch.setattr("document_service.clamav_ondemand.asyncio.create_subprocess_exec", launch)
    with pytest.raises(MalwareScannerUnavailable, match="timed out"):
        await scanner.scan(BytesIO(b"content"), filename="x", mime_type="application/pdf")
    assert process.killed
    from pathlib import Path

    assert not Path(paths[0]).exists()
