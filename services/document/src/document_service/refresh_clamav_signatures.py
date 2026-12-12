"""Run once as a bounded Cloud Run Job to refresh the persistent signature snapshot."""

from __future__ import annotations

import argparse
import json
import shutil
from datetime import timedelta
from pathlib import Path

from document_service.clamav_signature_cache import GcsClamAVSignatureCache
from document_service.config import settings


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--freshclam", default="freshclam")
    parser.add_argument("--timeout", type=int, default=300)
    args = parser.parse_args()
    if not settings.malware_signatures_bucket:
        parser.error("DOCUMENT_MALWARE_SIGNATURES_BUCKET must be configured")
    if shutil.which("sigtool") is None:
        parser.error("sigtool is required to verify database version and integrity")
    cache = GcsClamAVSignatureCache(
        settings.malware_signatures_bucket,
        Path(settings.malware_scanner_signatures),
        prefix=settings.malware_signatures_prefix,
        max_age=timedelta(seconds=settings.malware_signatures_max_age_seconds),
    )
    snapshot = cache.refresh_from_upstream(freshclam=args.freshclam, timeout=args.timeout)
    print(json.dumps({"published": True, "snapshot": snapshot}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
