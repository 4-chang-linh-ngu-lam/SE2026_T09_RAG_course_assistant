"""Adapter around the existing IDP entry point."""

from __future__ import annotations

import sys
from pathlib import Path

RAG_ROOT = Path(__file__).resolve().parents[1]
if str(RAG_ROOT) not in sys.path:
    sys.path.insert(0, str(RAG_ROOT))


def run_idp(source: str | Path, output_directory: str | Path) -> tuple[dict, bool]:
    from idp.ingest import ingest_file

    result = ingest_file(source, output_directory)
    report = result.get("report", result)
    ingestion = result.get("ingestion", report)
    passed = report.get("ingestion_auto_publish_pass")
    if passed is None:
        passed = ingestion.get("auto_publish_pass", ingestion.get("production_pass"))
    return report, passed is True
