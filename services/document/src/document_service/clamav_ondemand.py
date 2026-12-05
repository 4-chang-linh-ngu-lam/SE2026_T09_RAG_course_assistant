"""Bounded worker-local ClamAV scans, with no persistent scanner process."""

import asyncio
import os
import shutil
import signal
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO

from document_service.upload_security import MalwareDetected, MalwareScannerUnavailable


class OnDemandClamAVScanner:
    def __init__(
        self,
        executable: str,
        signatures: Path,
        *,
        timeout: float,
        max_file_bytes: int,
        signature_valid_until: datetime | None = None,
    ):
        self.executable = executable
        self.signatures = Path(signatures)
        self.timeout = timeout
        self.max_file_bytes = max_file_bytes
        self.signature_valid_until = signature_valid_until

    async def check_ready(self) -> None:
        if shutil.which(self.executable) is None or not self.signatures.is_dir():
            raise MalwareScannerUnavailable("ClamAV executable or signatures unavailable")
        if self.signature_valid_until is not None:
            now = datetime.now(UTC)
            if (
                self.signature_valid_until.tzinfo is None
                or self.signature_valid_until.utcoffset() is None
                or now > self.signature_valid_until.astimezone(UTC)
            ):
                raise MalwareScannerUnavailable("ClamAV signatures exceeded freshness policy")
        if not any(self.signatures.glob("*.cvd")) and not any(self.signatures.glob("*.cld")):
            raise MalwareScannerUnavailable("ClamAV signatures unavailable")

    def _stage(self, stream: BinaryIO, path: str) -> None:
        try:
            stream.seek(0)
            size = 0
            with open(path, "wb") as target:
                while chunk := stream.read(64 * 1024):
                    if not isinstance(chunk, bytes):
                        raise MalwareScannerUnavailable("Invalid upload stream")
                    size += len(chunk)
                    if size > self.max_file_bytes:
                        raise MalwareScannerUnavailable("Upload exceeded the scanner size limit")
                    target.write(chunk)
            if size == 0:
                raise MalwareScannerUnavailable("Empty upload cannot be scanned")
        except (OSError, ValueError, TypeError):
            raise MalwareScannerUnavailable("Upload stream cannot be scanned safely") from None
        finally:
            try:
                stream.seek(0)
            except (OSError, ValueError):
                pass

    async def scan(self, stream: BinaryIO, *, filename: str, mime_type: str) -> None:
        del filename, mime_type
        await self.check_ready()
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
                self.executable, "--no-summary", "--infected", "--database", str(self.signatures),
                "--alert-exceeds-max=yes", "--max-filesize", str(self.max_file_bytes), path,
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                result = await asyncio.wait_for(process.wait(), timeout=self.timeout)
            except TimeoutError:
                send_signal = getattr(process, "send_signal", None)
                if callable(send_signal):
                    try:
                        send_signal(signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                    try:
                        await asyncio.wait_for(process.wait(), timeout=2)
                    except TimeoutError:
                        process.kill()
                        await process.wait()
                else:
                    process.kill()
                    await process.wait()
                raise MalwareScannerUnavailable("Malware scanner scan timed out") from None
            if result == 1:
                raise MalwareDetected("Upload rejected by malware scanner")
            if result != 0:
                raise MalwareScannerUnavailable("Malware scanner could not determine upload safety")
        except OSError:
            raise MalwareScannerUnavailable("Malware scanner could not be started") from None
        finally:
            if process is not None and process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
                await process.wait()
            os.unlink(path)
