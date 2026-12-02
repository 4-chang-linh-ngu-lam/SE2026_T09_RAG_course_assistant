"""Run bounded clean/EICAR checks against the configured Testing clamd service."""

from __future__ import annotations

import asyncio
import json
from io import BytesIO

from document_service.clamav_scanner import ClamAVScanner
from document_service.runtime import create_upload_scanner
from document_service.upload_security import MalwareDetected, MalwareScannerUnavailable

_EICAR_TEST_BYTES = b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"
_CLEAN_TEST_BYTES = b"%PDF-1.7\n1 0 obj<</Type/Catalog>>endobj\n%%EOF\n"


async def run() -> dict[str, str]:
    scanner = create_upload_scanner()
    if not isinstance(scanner, ClamAVScanner):
        raise OSError("Testing ClamAV scanner is not configured")
    await scanner.check_ready()
    await scanner.scan(BytesIO(_CLEAN_TEST_BYTES), filename="clamav-clean.pdf", mime_type="application/pdf")
    try:
        await scanner.scan(
            BytesIO(_EICAR_TEST_BYTES),
            filename="clamav-eicar.txt",
            mime_type="text/plain",
        )
    except MalwareDetected:
        return {"status": "PASS", "signature_database": "ready", "clean_sample": "accepted", "eicar_sample": "rejected"}
    raise RuntimeError("ClamAV did not reject the EICAR test signature")


def main() -> None:
    try:
        result = asyncio.run(run())
    except (MalwareScannerUnavailable, OSError, RuntimeError) as exc:
        print(json.dumps({"status": "BLOCKED", "reason": type(exc).__name__}, sort_keys=True))
        raise SystemExit(2) from None
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
