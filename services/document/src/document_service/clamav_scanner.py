"""Fail-closed ClamAV clamd adapter using the bounded INSTREAM protocol."""

from __future__ import annotations

import asyncio
import re
import struct
from typing import BinaryIO

from document_service.upload_security import MalwareDetected, MalwareScannerUnavailable

_CHUNK_BYTES = 64 * 1024
_SIGNATURE_DATABASE = re.compile(r"^ClamAV\s+\S+/\d+/")


class ClamAVScanner:
    def __init__(
        self,
        host: str,
        port: int,
        *,
        connect_timeout_seconds: float,
        read_timeout_seconds: float,
        max_file_bytes: int,
    ) -> None:
        if not host or not 1 <= port <= 65535:
            raise ValueError("ClamAV endpoint is invalid")
        if connect_timeout_seconds <= 0 or read_timeout_seconds <= 0 or max_file_bytes <= 0:
            raise ValueError("ClamAV limits must be positive")
        self.host = host
        self.port = port
        self.connect_timeout_seconds = connect_timeout_seconds
        self.read_timeout_seconds = read_timeout_seconds
        self.max_file_bytes = max_file_bytes

    async def _connect(self):
        try:
            async with asyncio.timeout(self.connect_timeout_seconds):
                return await asyncio.open_connection(self.host, self.port)
        except (OSError, TimeoutError):
            raise MalwareScannerUnavailable("Malware scanner could not be reached") from None

    async def _read_reply(
        self,
        reader: asyncio.StreamReader,
        *,
        timeout_seconds: float | None = None,
    ) -> str:
        try:
            async with asyncio.timeout(timeout_seconds or self.read_timeout_seconds):
                raw = await reader.readuntil(b"\0")
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, OSError, TimeoutError):
            raise MalwareScannerUnavailable("Malware scanner response is unavailable") from None
        try:
            return raw[:-1].decode("ascii", errors="strict")
        except UnicodeDecodeError:
            raise MalwareScannerUnavailable("Malware scanner response is invalid") from None

    @staticmethod
    async def _close(writer: asyncio.StreamWriter) -> None:
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass

    async def _command_reply(self, command: bytes, *, timeout_seconds: float) -> str:
        reader, writer = await self._connect()
        try:
            try:
                writer.write(command)
                async with asyncio.timeout(timeout_seconds):
                    await writer.drain()
            except (OSError, TimeoutError):
                raise MalwareScannerUnavailable("Malware scanner readiness check failed") from None
            return await self._read_reply(reader, timeout_seconds=timeout_seconds)
        finally:
            await self._close(writer)

    async def check_ready(self) -> None:
        timeout_seconds = min(self.read_timeout_seconds, 2.0)
        if await self._command_reply(b"zPING\0", timeout_seconds=timeout_seconds) != "PONG":
            raise MalwareScannerUnavailable("Malware scanner did not answer PING")
        version = await self._command_reply(b"zVERSION\0", timeout_seconds=timeout_seconds)
        if not _SIGNATURE_DATABASE.match(version):
            raise MalwareScannerUnavailable("Malware scanner signature database is not loaded")

    async def scan(self, stream: BinaryIO, *, filename: str, mime_type: str) -> None:
        del filename, mime_type
        try:
            stream.seek(0)
        except (OSError, ValueError):
            raise MalwareScannerUnavailable("Upload stream cannot be scanned safely") from None

        reader, writer = await self._connect()
        try:
            try:
                async with asyncio.timeout(self.read_timeout_seconds):
                    await self._scan_stream(reader, writer, stream)
            except TimeoutError:
                raise MalwareScannerUnavailable("Malware scanner scan timed out") from None
        finally:
            await self._close(writer)

    async def _scan_stream(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        stream: BinaryIO,
    ) -> None:
        scanned_bytes = 0
        try:
            writer.write(b"zINSTREAM\0")
            async with asyncio.timeout(self.read_timeout_seconds):
                await writer.drain()
            while chunk := stream.read(_CHUNK_BYTES):
                scanned_bytes += len(chunk)
                if scanned_bytes > self.max_file_bytes:
                    raise MalwareScannerUnavailable("Upload exceeded the scanner size limit")
                writer.write(struct.pack("!I", len(chunk)))
                writer.write(chunk)
                async with asyncio.timeout(self.read_timeout_seconds):
                    await writer.drain()
            writer.write(b"\0\0\0\0")
            async with asyncio.timeout(self.read_timeout_seconds):
                await writer.drain()
        except (OSError, TimeoutError, ValueError):
            raise MalwareScannerUnavailable("Malware scanner stream failed") from None

        result = await self._read_reply(reader)
        if not result.startswith("stream:"):
            raise MalwareScannerUnavailable("Malware scanner response is invalid")
        if result.endswith(" FOUND"):
            raise MalwareDetected("Malware was detected in the upload")
        if result != "stream: OK":
            raise MalwareScannerUnavailable("Malware scanner could not determine upload safety")
