import asyncio
import socket
import struct
from io import BytesIO

import pytest

from document_service.clamav_scanner import ClamAVScanner
from document_service.upload_security import MalwareDetected, MalwareScannerUnavailable

_EICAR = b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"


async def _scanner_server(*, scan_reply: bytes = b"stream: OK\0", delay_reply: bool = False):
    payloads = []

    async def handler(reader, writer):
        try:
            command = await reader.readuntil(b"\0")
            if command == b"zPING\0":
                writer.write(b"PONG\0")
            elif command == b"zVERSION\0":
                writer.write(b"ClamAV 1.4.7/12345/Mon Dec 1 00:00:00 2026\0")
            elif command == b"zINSTREAM\0":
                contents = bytearray()
                while True:
                    size = struct.unpack("!I", await reader.readexactly(4))[0]
                    if size == 0:
                        break
                    contents.extend(await reader.readexactly(size))
                payloads.append(bytes(contents))
                if delay_reply:
                    await asyncio.sleep(0.2)
                writer.write(scan_reply)
            await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    return server, port, payloads


def _scanner(port: int, *, read_timeout: float = 1) -> ClamAVScanner:
    return ClamAVScanner(
        "127.0.0.1",
        port,
        connect_timeout_seconds=0.2,
        read_timeout_seconds=read_timeout,
        max_file_bytes=128,
    )


def test_clamav_ready_requires_loaded_signature_database_and_clean_stream_scans():
    async def scenario():
        server, port, payloads = await _scanner_server()
        try:
            scanner = _scanner(port)
            await scanner.check_ready()
            await scanner.scan(
                BytesIO(b"safe"),
                filename="safe.txt",
                mime_type="text/plain",
            )
            assert payloads == [b"safe"]
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(scenario())


def test_clamav_rejects_eicar_signature():
    async def scenario():
        server, port, payloads = await _scanner_server(scan_reply=b"stream: Eicar-Test-Signature FOUND\0")
        try:
            with pytest.raises(MalwareDetected):
                await _scanner(port).scan(
                    BytesIO(_EICAR),
                    filename="eicar.txt",
                    mime_type="text/plain",
                )
            assert payloads == [_EICAR]
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "reply",
    [b"invalid\0", b"stream: ERROR\0"],
)
def test_clamav_invalid_or_error_responses_fail_closed(reply):
    async def scenario():
        server, port, _payloads = await _scanner_server(scan_reply=reply)
        try:
            with pytest.raises(MalwareScannerUnavailable):
                await _scanner(port).scan(
                    BytesIO(b"safe"),
                    filename="safe.txt",
                    mime_type="text/plain",
                )
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(scenario())


def test_clamav_timeout_and_missing_signature_database_fail_closed():
    async def timeout_scenario():
        server, port, _payloads = await _scanner_server(delay_reply=True)
        try:
            with pytest.raises(MalwareScannerUnavailable):
                await _scanner(port, read_timeout=0.02).scan(
                    BytesIO(b"safe"),
                    filename="safe.txt",
                    mime_type="text/plain",
                )
        finally:
            server.close()
            await server.wait_closed()

    async def missing_db_scenario():
        async def handler(reader, writer):
            command = await reader.readuntil(b"\0")
            writer.write(b"PONG\0" if command == b"zPING\0" else b"ClamAV 1.4.7\0")
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        server = await asyncio.start_server(handler, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        try:
            with pytest.raises(MalwareScannerUnavailable, match="signature database"):
                await _scanner(port).check_ready()
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(timeout_scenario())
    asyncio.run(missing_db_scenario())


def test_clamav_connection_refused_fails_closed():
    async def scenario():
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        with pytest.raises(MalwareScannerUnavailable, match="could not be reached"):
            await _scanner(port).check_ready()

    asyncio.run(scenario())




def test_testing_smoke_requires_clean_pass_and_eicar_rejection(monkeypatch):
    from document_service import clamav_smoke

    class FakeScanner:
        async def check_ready(self):
            return None

        async def scan(self, stream, *, filename, mime_type):
            contents = stream.read()
            if contents == _EICAR:
                raise MalwareDetected("test signature")

    monkeypatch.setattr(clamav_smoke, "ClamAVScanner", FakeScanner)
    monkeypatch.setattr(clamav_smoke, "create_upload_scanner", FakeScanner)

    assert asyncio.run(clamav_smoke.run()) == {
        "status": "PASS",
        "signature_database": "ready",
        "clean_sample": "accepted",
        "eicar_sample": "rejected",
    }
