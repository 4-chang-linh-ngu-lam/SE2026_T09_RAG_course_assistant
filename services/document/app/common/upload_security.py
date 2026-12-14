"""Fail-closed malware scanning for every uploaded source version."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import struct
import tempfile
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import BinaryIO, Protocol

from anyio import from_thread
from fastapi import UploadFile

from app.common.config import Settings
from app.common.errors import AppError
from app.modules.library.validation import ValidatedFile

_CHUNK_BYTES = 64 * 1024
_SIGNATURE_DATABASE = re.compile(r"^ClamAV\s+\S+/\d+/")
_SNAPSHOT_ID = re.compile(r"^[0-9a-f]{32}$")
_SIGNATURE_NAME = re.compile(r"^(main|daily|bytecode)\.(?:cvd|cld)$")
_SIGNATURE_MAX_FILES = 8
_SIGNATURE_MAX_BYTES = 512 * 1024 * 1024


def _signature_time(value: object) -> datetime:
    if not isinstance(value, str):
        raise TypeError("signature timestamp is invalid")
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("signature timestamp must include a timezone")
    return parsed.astimezone(UTC)


class MalwareScanError(Exception):
    """Base class for upload scan outcomes that must fail closed."""


class MalwareDetected(MalwareScanError):
    """The upload contains known malware."""


class MalwareScannerUnavailable(MalwareScanError):
    """The scanner cannot make a safe decision."""


class MalwareScanner(Protocol):
    async def scan(self, stream: BinaryIO, *, filename: str, mime_type: str) -> None: ...


class GcsClamAVSignatureMirror:
    def __init__(self, bucket, *, prefix: str, directory: Path | str):
        self.bucket = bucket
        self.prefix = prefix.strip("/")
        self.directory = Path(directory)
        self._lock = threading.Lock()

    def _blob(self, name: str):
        object_name = f"{self.prefix}/{name}" if self.prefix else name
        return self.bucket.blob(object_name)

    @staticmethod
    def _matches(path: Path, *, size: int, expected_sha256: str) -> bool:
        try:
            if not path.is_file() or path.stat().st_size != size:
                return False
            digest = hashlib.sha256()
            with path.open("rb") as stream:
                while chunk := stream.read(_CHUNK_BYTES):
                    digest.update(chunk)
            return digest.hexdigest() == expected_sha256
        except OSError:
            return False

    @staticmethod
    def _atomic_write(path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(prefix=".lumi-signature-", dir=path.parent)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            Path(temporary).unlink(missing_ok=True)

    def sync(self) -> None:
        with self._lock:
            try:
                active_bytes = self._blob("active.json").download_as_bytes(timeout=30)
                pointer = json.loads(active_bytes)
                snapshot = pointer.get("snapshot") if isinstance(pointer, dict) else None
                if not isinstance(snapshot, str) or not _SNAPSHOT_ID.fullmatch(snapshot):
                    raise ValueError("invalid active ClamAV snapshot")
                manifest_bytes = self._blob(f"snapshots/{snapshot}/manifest.json").download_as_bytes(timeout=30)
                manifest = json.loads(manifest_bytes)
                files = manifest.get("files") if isinstance(manifest, dict) else None
                if (
                    manifest.get("format") != "lumi-clamav-signatures-v1"
                    or manifest.get("snapshot") != snapshot
                    or not isinstance(files, list)
                    or not 2 <= len(files) <= _SIGNATURE_MAX_FILES
                ):
                    raise ValueError("invalid ClamAV snapshot manifest")
                snapshot_dir = self.directory / "snapshots" / snapshot
                total_size = 0
                for item in files:
                    if not isinstance(item, dict):
                        raise TypeError("invalid ClamAV signature entry")
                    name, size, checksum = item.get("name"), item.get("size"), item.get("sha256")
                    if (
                        not isinstance(name, str)
                        or not _SIGNATURE_NAME.fullmatch(name)
                        or type(size) is not int
                        or size <= 0
                        or not isinstance(checksum, str)
                        or not re.fullmatch(r"[0-9a-f]{64}", checksum)
                    ):
                        raise ValueError("invalid ClamAV signature metadata")
                    total_size += size
                    if total_size > _SIGNATURE_MAX_BYTES:
                        raise ValueError("ClamAV signature snapshot is too large")
                    target = snapshot_dir / name
                    if self._matches(target, size=size, expected_sha256=checksum):
                        continue
                    target.parent.mkdir(parents=True, exist_ok=True)
                    descriptor, temporary = tempfile.mkstemp(prefix=".lumi-signature-", dir=target.parent)
                    os.close(descriptor)
                    try:
                        self._blob(f"snapshots/{snapshot}/{name}").download_to_filename(
                            temporary, timeout=120
                        )
                        if not self._matches(Path(temporary), size=size, expected_sha256=checksum):
                            raise ValueError("ClamAV signature checksum mismatch")
                        os.replace(temporary, target)
                    finally:
                        Path(temporary).unlink(missing_ok=True)
                self._atomic_write(snapshot_dir / "manifest.json", manifest_bytes)
                self._atomic_write(self.directory / "active.json", active_bytes)
            except MalwareScannerUnavailable:
                raise
            except Exception as exc:
                raise MalwareScannerUnavailable("GCS ClamAV signatures are unavailable or invalid") from exc


class OnDemandClamAVScanner:
    def __init__(
        self,
        executable: str,
        signatures: Path | str,
        *,
        timeout: float,
        max_file_bytes: int,
        max_signature_age_seconds: int = 259_200,
        signature_mirror: GcsClamAVSignatureMirror | None = None,
    ) -> None:
        self.executable = executable
        self.signatures = Path(signatures)
        self.timeout = timeout
        self.max_file_bytes = max_file_bytes
        self.max_signature_age_seconds = max_signature_age_seconds
        self.signature_mirror = signature_mirror

    def _signature_directory(self) -> Path:
        pointer_path = self.signatures / "active.json"
        try:
            pointer = json.loads(pointer_path.read_text(encoding="utf-8"))
            snapshot = pointer.get("snapshot") if isinstance(pointer, dict) else None
            if not isinstance(snapshot, str) or not _SNAPSHOT_ID.fullmatch(snapshot):
                raise ValueError("invalid active snapshot")
            snapshot_dir = self.signatures / "snapshots" / snapshot
            manifest = json.loads((snapshot_dir / "manifest.json").read_text(encoding="utf-8"))
            if (
                not isinstance(manifest, dict)
                or manifest.get("format") != "lumi-clamav-signatures-v1"
                or manifest.get("snapshot") != snapshot
            ):
                raise ValueError("invalid snapshot manifest")
            created_at = _signature_time(manifest.get("created_at"))
            source_build_at = _signature_time(manifest.get("source_build_at"))
            now = datetime.now(UTC)
            freshness = timedelta(seconds=self.max_signature_age_seconds)
            if (
                created_at > now + timedelta(minutes=5)
                or source_build_at > now + timedelta(minutes=5)
                or now - created_at > freshness
                or now - source_build_at > freshness
            ):
                raise ValueError("stale snapshot")
            files = manifest.get("files")
            if not isinstance(files, list) or not 2 <= len(files) <= _SIGNATURE_MAX_FILES:
                raise ValueError("invalid signature list")
            seen: set[str] = set()
            total_size = 0
            for item in files:
                if not isinstance(item, dict):
                    raise TypeError("invalid signature entry")
                name, size, expected = item.get("name"), item.get("size"), item.get("sha256")
                if (
                    not isinstance(name, str)
                    or not _SIGNATURE_NAME.fullmatch(name)
                    or name in seen
                    or type(size) is not int
                    or size <= 0
                    or not isinstance(expected, str)
                    or not re.fullmatch(r"[0-9a-f]{64}", expected)
                ):
                    raise ValueError("invalid signature metadata")
                seen.add(name)
                path = snapshot_dir / name
                if not path.is_file() or path.stat().st_size != size:
                    raise ValueError("signature file size differs from manifest")
                digest = hashlib.sha256()
                actual_size = 0
                with path.open("rb") as stream:
                    while chunk := stream.read(_CHUNK_BYTES):
                        actual_size += len(chunk)
                        total_size += len(chunk)
                        if total_size > _SIGNATURE_MAX_BYTES:
                            raise ValueError("signature set exceeds size limit")
                        digest.update(chunk)
                if actual_size != size or digest.hexdigest() != expected:
                    raise ValueError("signature checksum differs from manifest")
            if not ({"main.cvd", "main.cld"} & seen) or not ({"daily.cvd", "daily.cld"} & seen):
                raise ValueError("main and daily databases are required")
            return snapshot_dir
        except (OSError, TypeError, ValueError, json.JSONDecodeError):
            raise MalwareScannerUnavailable("ClamAV signature snapshot is invalid or stale") from None

    async def check_ready(self) -> Path:
        if self.signature_mirror is not None:
            await asyncio.to_thread(self.signature_mirror.sync)
        if shutil.which(self.executable) is None or not self.signatures.is_dir():
            raise MalwareScannerUnavailable("ClamAV executable or signatures unavailable")
        return self._signature_directory()

    def _stage(self, stream: BinaryIO, path: str) -> None:
        try:
            stream.seek(0)
            size = 0
            with open(path, "wb") as target:
                while chunk := stream.read(_CHUNK_BYTES):
                    if not isinstance(chunk, bytes):
                        raise MalwareScannerUnavailable("Invalid upload stream")
                    size += len(chunk)
                    if size > self.max_file_bytes:
                        raise MalwareScannerUnavailable("Upload exceeds scanner size limit")
                    target.write(chunk)
            if size == 0:
                raise MalwareScannerUnavailable("Empty upload cannot be scanned")
        except (OSError, ValueError, TypeError):
            raise MalwareScannerUnavailable("Upload stream cannot be scanned safely") from None

    async def scan(self, stream: BinaryIO, *, filename: str, mime_type: str) -> None:
        del filename, mime_type
        signature_directory = await self.check_ready()
        descriptor, path = tempfile.mkstemp(prefix="lumi-clamav-")
        os.close(descriptor)
        process = None
        try:
            staging = asyncio.create_task(asyncio.to_thread(self._stage, stream, path))
            try:
                await asyncio.shield(staging)
            except asyncio.CancelledError:
                await staging
                raise
            process = await asyncio.create_subprocess_exec(
                self.executable,
                "--no-summary",
                "--infected",
                "--database",
                str(signature_directory),
                "--alert-exceeds-max=yes",
                "--max-filesize",
                str(self.max_file_bytes),
                path,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                result = await asyncio.wait_for(process.wait(), timeout=self.timeout)
            except TimeoutError:
                raise MalwareScannerUnavailable("Malware scan timed out") from None
            if result == 1:
                raise MalwareDetected("Malware was detected in the upload")
            if result != 0:
                raise MalwareScannerUnavailable("ClamAV could not determine upload safety")
        except OSError:
            raise MalwareScannerUnavailable("ClamAV could not be started") from None
        finally:
            if process is not None and process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
                await process.wait()
            Path(path).unlink(missing_ok=True)
            try:
                stream.seek(0)
            except (OSError, ValueError):
                pass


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
            raise MalwareScannerUnavailable("ClamAV is unreachable") from None

    async def _read_reply(self, reader: asyncio.StreamReader) -> str:
        try:
            async with asyncio.timeout(self.read_timeout_seconds):
                raw = await reader.readuntil(b"\0")
            return raw[:-1].decode("ascii", errors="strict")
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, OSError, TimeoutError, UnicodeDecodeError):
            raise MalwareScannerUnavailable("ClamAV response is invalid") from None

    @staticmethod
    async def _close(writer: asyncio.StreamWriter) -> None:
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass

    async def _command_reply(self, command: bytes) -> str:
        reader, writer = await self._connect()
        try:
            writer.write(command)
            async with asyncio.timeout(min(self.read_timeout_seconds, 2.0)):
                await writer.drain()
            return await self._read_reply(reader)
        except (OSError, TimeoutError):
            raise MalwareScannerUnavailable("ClamAV readiness check failed") from None
        finally:
            await self._close(writer)

    async def check_ready(self) -> None:
        if await self._command_reply(b"zPING\0") != "PONG":
            raise MalwareScannerUnavailable("ClamAV did not answer PING")
        if not _SIGNATURE_DATABASE.match(await self._command_reply(b"zVERSION\0")):
            raise MalwareScannerUnavailable("ClamAV signatures are not loaded")

    async def scan(self, stream: BinaryIO, *, filename: str, mime_type: str) -> None:
        del filename, mime_type
        try:
            stream.seek(0)
        except (OSError, ValueError):
            raise MalwareScannerUnavailable("Upload stream cannot be scanned") from None
        reader, writer = await self._connect()
        try:
            try:
                async with asyncio.timeout(self.read_timeout_seconds):
                    await self._scan_stream(reader, writer, stream)
            except TimeoutError:
                raise MalwareScannerUnavailable("Malware scan timed out") from None
        finally:
            await self._close(writer)
            try:
                stream.seek(0)
            except (OSError, ValueError):
                pass

    async def _scan_stream(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, stream: BinaryIO
    ) -> None:
        scanned_bytes = 0
        try:
            writer.write(b"zINSTREAM\0")
            async with asyncio.timeout(self.read_timeout_seconds):
                await writer.drain()
            while chunk := stream.read(_CHUNK_BYTES):
                scanned_bytes += len(chunk)
                if scanned_bytes > self.max_file_bytes:
                    raise MalwareScannerUnavailable("Upload exceeds scanner size limit")
                writer.write(struct.pack("!I", len(chunk)))
                writer.write(chunk)
                async with asyncio.timeout(self.read_timeout_seconds):
                    await writer.drain()
            writer.write(b"\0\0\0\0")
            async with asyncio.timeout(self.read_timeout_seconds):
                await writer.drain()
        except (OSError, TimeoutError, ValueError):
            raise MalwareScannerUnavailable("ClamAV stream failed") from None
        result = await self._read_reply(reader)
        if not result.startswith("stream:"):
            raise MalwareScannerUnavailable("ClamAV scan response is invalid")
        if result.endswith(" FOUND"):
            raise MalwareDetected("Malware was detected in the upload")
        if result != "stream: OK":
            raise MalwareScannerUnavailable("ClamAV could not determine upload safety")


def create_upload_scanner(configuration: Settings) -> MalwareScanner:
    if configuration.document_malware_scanner_mode == "on_demand":
        signature_mirror = None
        if configuration.document_malware_signatures_bucket:
            from google.cloud import storage

            signature_mirror = GcsClamAVSignatureMirror(
                storage.Client().bucket(configuration.document_malware_signatures_bucket),
                prefix=configuration.document_malware_signatures_prefix,
                directory=configuration.document_malware_scanner_signatures,
            )
        return OnDemandClamAVScanner(
            configuration.document_malware_scanner_executable,
            configuration.document_malware_scanner_signatures,
            timeout=configuration.document_malware_scanner_read_timeout_seconds,
            max_file_bytes=configuration.document_max_size_bytes,
            max_signature_age_seconds=configuration.document_malware_signatures_max_age_seconds,
            signature_mirror=signature_mirror,
        )
    if configuration.document_malware_scanner_host is None:
        raise AppError(503, code="UPLOAD_SECURITY_UNAVAILABLE")
    return ClamAVScanner(
        configuration.document_malware_scanner_host,
        configuration.document_malware_scanner_port,
        connect_timeout_seconds=configuration.document_malware_scanner_connect_timeout_seconds,
        read_timeout_seconds=configuration.document_malware_scanner_read_timeout_seconds,
        max_file_bytes=configuration.document_max_size_bytes,
    )


def scan_upload(
    scanner: MalwareScanner, upload: UploadFile, validated: ValidatedFile
) -> None:
    async def run() -> None:
        await scanner.scan(
            upload.file,
            filename=validated.filename,
            mime_type=validated.mime_type,
        )

    try:
        from_thread.run(run)
    except MalwareDetected:
        raise AppError(422, code="MALWARE_DETECTED") from None
    except MalwareScannerUnavailable:
        raise AppError(503, code="UPLOAD_SECURITY_UNAVAILABLE") from None
    except (OSError, ValueError):
        raise AppError(503, code="UPLOAD_SECURITY_UNAVAILABLE") from None
    finally:
        try:
            upload.file.seek(0)
        except (OSError, ValueError):
            pass
