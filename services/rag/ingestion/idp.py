"""Adapter around the existing IDP entry point with optional NIM VLM enrichment."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

RAG_ROOT = Path(__file__).resolve().parents[1]
if str(RAG_ROOT) not in sys.path:
    sys.path.insert(0, str(RAG_ROOT))


def _check_pdf_page_limit(source: Path, *, max_pages: int | None = None) -> None:
    """Fail fast before OCR/IDP when a PDF exceeds the configured page limit."""
    if source.suffix.lower() != ".pdf" or not source.is_file():
        return
    limit = (
        max_pages
        if max_pages is not None
        else int(os.environ.get("RAG_MAX_PDF_PAGES", "250"))
    )
    if limit <= 0:
        return
    import fitz

    with fitz.open(source) as doc:
        page_count = len(doc)
    if page_count > limit:
        raise ValueError(
            f"PDF has {page_count} pages, exceeding the limit of {limit} pages"
        )


def _is_likely_scanned_pdf(source: Path, *, sample_pages: int = 8) -> bool:
    """Fast O(1) text-layer probe so large scanned PDFs skip full digital scanning."""
    if source.suffix.lower() != ".pdf" or not source.is_file():
        return False
    try:
        import fitz

        with fitz.open(source) as doc:
            if len(doc) == 0:
                return False
            step = max(1, len(doc) // sample_pages)
            indices = list(range(0, len(doc), step))[:sample_pages]
            return all(len(doc[i].get_text().strip()) < 20 for i in indices)
    except Exception:
        return False


def run_idp(
    source: str | Path,
    output_directory: str | Path,
    *,
    profile: str = "general",
    language: str | None = None,
    describe_figures_vlm: bool = False,
    ocr_fallback_vlm: bool = False,
    ocr_fallback_local: bool | None = None,
    vlm_generator=None,
    max_figures: int = 12,
    max_ocr_pages: int = 20,
    max_pdf_pages: int | None = None,
    ocr_page_indices: list[int] | None = None,
) -> tuple[dict, bool]:
    from idp.ingest import ingest_file

    src = Path(source)
    out = Path(output_directory)
    _check_pdf_page_limit(src, max_pages=max_pdf_pages)
    if ocr_fallback_local is None:
        ocr_fallback_local = (
            os.environ.get("RAG_ENABLE_LOCAL_OCR", "false").lower()
            in {"1", "true", "yes"}
        )
    result = None
    if (ocr_fallback_vlm or ocr_fallback_local) and _is_likely_scanned_pdf(src):
        needs_ocr = True
    else:
        needs_ocr = False
        try:
            result = ingest_file(
                src,
                out,
                profile=profile,
                language=language,
            )
        except Exception as exc:
            if getattr(exc, "code", None) != "NEEDS_OCR_ENGINE":
                raise
            needs_ocr = True

    if needs_ocr:
        if ocr_fallback_vlm and vlm_generator is not None:
            try:
                from ..idp.vlm_enricher import ingest_scanned_pdf_vlm

                result = ingest_scanned_pdf_vlm(
                    src,
                    out,
                    generator=vlm_generator,
                    language=language or "vie",
                    max_pages=max_ocr_pages,
                )
            except Exception:
                if not ocr_fallback_local:
                    raise
        if result is None and ocr_fallback_local:
            from ..idp.local_ocr import ingest_scanned_pdf_local_ocr

            result = ingest_scanned_pdf_local_ocr(
                src,
                out,
                language=language or "vie",
                max_pages=max_ocr_pages,
                page_indices=ocr_page_indices,
                vlm_generator=vlm_generator,
            )
        if result is None:
            raise RuntimeError("NEEDS_OCR_ENGINE")

    report = result.get("report", result)
    canonical_path = out / "canonical.json"
    if describe_figures_vlm and vlm_generator is not None and canonical_path.is_file():
        from ..idp.vlm_enricher import enrich_canonical_figures_vlm

        canonical = json.loads(canonical_path.read_text(encoding="utf-8"))
        enriched, vlm_stats = enrich_canonical_figures_vlm(
            canonical,
            base_dir=out,
            generator=vlm_generator,
            language=language or "vie",
            max_figures=max_figures,
        )
        tmp = canonical_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(enriched, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(canonical_path)
        if isinstance(report, dict):
            report["vlm_figure_enrichment"] = vlm_stats

    ingestion = result.get("ingestion", report)
    passed = report.get("ingestion_auto_publish_pass")
    if passed is None:
        passed = ingestion.get("auto_publish_pass", ingestion.get("production_pass"))
    return report, passed is True
