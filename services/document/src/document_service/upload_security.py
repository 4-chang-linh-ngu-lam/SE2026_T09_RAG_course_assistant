from typing import BinaryIO, Protocol


class UploadSecurityError(Exception):
    """Base class for upload scanning failures safe to expose at the API boundary."""


class MalwareDetected(UploadSecurityError):
    """The configured scanner rejected the upload."""


class MalwareScannerUnavailable(UploadSecurityError):
    """No configured malware scanner can make a safe decision."""


class MalwareScanner(Protocol):
    async def scan(self, stream: BinaryIO, *, filename: str, mime_type: str) -> None: ...

    async def check_ready(self) -> None: ...
