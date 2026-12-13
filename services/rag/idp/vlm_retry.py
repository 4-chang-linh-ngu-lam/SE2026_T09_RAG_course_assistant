"""Periodic background retry sweeper for IDP figure blocks tagged ``needs_vlm_retry``.

When the VLM gateway is temporarily unavailable (e.g. HTTP 503) during ingestion,
``enrich_canonical_figures_vlm`` degrades safely to text and marks failed figure
blocks with ``needs_vlm_retry=True``. This module recovers those blocks later with
bounded attempts, exponential backoff, atomic canonical updates, and optional
re-indexing callbacks.
"""

from __future__ import annotations

import copy
import json
import logging
import os
import tempfile
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Callable, Iterable

from .vlm_enricher import enrich_canonical_figures_vlm

LOGGER = logging.getLogger(__name__)


def _parse_iso(value: str | None) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
    except ValueError:
        return None


def _iter_blocks(canonical: dict):
    for page in canonical.get("pages") or ():
        for block in page.get("blocks") or ():
            if isinstance(block, dict):
                yield block


def count_pending_vlm_retries(canonical: dict) -> int:
    """Count figure blocks still awaiting VLM retry (not exhausted)."""
    return sum(
        1
        for block in _iter_blocks(canonical)
        if block.get("needs_vlm_retry") is True and not block.get("vlm_retry_exhausted")
    )


def _atomic_write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def retry_canonical_vlm_blocks(
    canonical_path: str | Path,
    *,
    generator,
    fallback_generator=None,
    language: str = "vie",
    max_retries: int = 3,
    base_backoff_seconds: float = 300.0,
    max_figures: int = 12,
    now: datetime | None = None,
) -> dict:
    """Retry eligible ``needs_vlm_retry`` blocks in a single ``canonical.json`` file.

    Returns a summary dict with ``changed``, ``recovered``, ``failed``,
    ``exhausted``, ``deferred``, and ``pending_after``.
    """
    path = Path(canonical_path)
    if not path.is_file():
        return {
            "path": str(path),
            "changed": False,
            "recovered": 0,
            "failed": 0,
            "exhausted": 0,
            "deferred": 0,
            "pending_after": 0,
        }

    current_time = now or datetime.now(UTC)
    canonical = json.loads(path.read_text(encoding="utf-8"))
    working = copy.deepcopy(canonical)

    eligible_indices: list[tuple[int, int]] = []
    deferred = 0
    exhausted_now = 0
    # Temporarily mask non-eligible blocks so enrich_canonical_figures_vlm
    # only touches due needs_vlm_retry blocks.
    temporarily_excluded: list[tuple[int, int, bool]] = []

    for p_idx, page in enumerate(working.get("pages") or ()):
        for b_idx, block in enumerate(page.get("blocks") or ()):
            if not isinstance(block, dict):
                continue
            if block.get("needs_vlm_retry") is not True:
                continue
            if block.get("vlm_retry_exhausted"):
                continue
            attempts = int(block.get("vlm_retry_attempts") or 0)
            if attempts >= max_retries:
                block["vlm_retry_exhausted"] = True
                block["needs_vlm_retry"] = False
                exhausted_now += 1
                continue
            next_at = _parse_iso(block.get("vlm_next_retry_at"))
            if next_at is not None and current_time < next_at:
                deferred += 1
                temporarily_excluded.append((p_idx, b_idx, bool(block.get("excluded"))))
                block["excluded"] = True
                continue
            eligible_indices.append((p_idx, b_idx))

    recovered = 0
    failed = 0
    if eligible_indices:
        enriched, _stats = enrich_canonical_figures_vlm(
            working,
            base_dir=path.parent,
            generator=generator,
            fallback_generator=fallback_generator,
            language=language,
            max_figures=max_figures,
        )
        working = enriched

    # Restore deferred blocks' excluded flag.
    for p_idx, b_idx, prev_excluded in temporarily_excluded:
        blk = working["pages"][p_idx]["blocks"][b_idx]
        if prev_excluded:
            blk["excluded"] = True
        else:
            blk.pop("excluded", None)

    # Update retry accounting on every eligible block that was attempted.
    for p_idx, b_idx in eligible_indices:
        blk = working["pages"][p_idx]["blocks"][b_idx]
        if blk.get("needs_vlm_retry") is True:
            failed += 1
            attempts = int(blk.get("vlm_retry_attempts") or 0) + 1
            blk["vlm_retry_attempts"] = attempts
            if attempts >= max_retries:
                blk["vlm_retry_exhausted"] = True
                blk["needs_vlm_retry"] = False
                blk.pop("vlm_next_retry_at", None)
                exhausted_now += 1
            else:
                delay = base_backoff_seconds * (2 ** (attempts - 1))
                blk["vlm_next_retry_at"] = (
                    current_time + timedelta(seconds=delay)
                ).isoformat()
        else:
            recovered += 1
            blk.pop("vlm_next_retry_at", None)

    changed = bool(recovered or failed or exhausted_now)
    if changed:
        _atomic_write_json(path, working)

    return {
        "path": str(path),
        "changed": changed,
        "recovered": recovered,
        "failed": failed,
        "exhausted": exhausted_now,
        "deferred": deferred,
        "pending_after": count_pending_vlm_retries(working),
    }


class VlmRetrySweeper:
    """Periodic sweeper that scans canonical artifacts and recovers failed VLM blocks."""

    def __init__(
        self,
        canonical_locator: Callable[[], Iterable[Path | str]],
        *,
        generator,
        fallback_generator=None,
        on_recovered: Callable[[Path, dict], None] | None = None,
        language: str = "vie",
        max_retries: int = 3,
        base_backoff_seconds: float = 300.0,
        max_documents_per_sweep: int = 20,
        max_figures_per_document: int = 12,
    ):
        if max_retries < 1:
            raise ValueError("max_retries must be positive")
        if base_backoff_seconds < 0:
            raise ValueError("base_backoff_seconds must be non-negative")
        self.canonical_locator = canonical_locator
        self.generator = generator
        self.fallback_generator = fallback_generator
        self.on_recovered = on_recovered
        self.language = language
        self.max_retries = max_retries
        self.base_backoff_seconds = base_backoff_seconds
        self.max_documents_per_sweep = max_documents_per_sweep
        self.max_figures_per_document = max_figures_per_document

    def sweep(self, *, now: datetime | None = None) -> dict:
        scanned = 0
        recovered_docs = 0
        recovered_blocks = 0
        failed_blocks = 0
        exhausted_blocks = 0
        pending_blocks = 0

        for raw_path in self.canonical_locator():
            if scanned >= self.max_documents_per_sweep:
                break
            path = Path(raw_path)
            if not path.is_file():
                continue
            scanned += 1
            report = retry_canonical_vlm_blocks(
                path,
                generator=self.generator,
                fallback_generator=self.fallback_generator,
                language=self.language,
                max_retries=self.max_retries,
                base_backoff_seconds=self.base_backoff_seconds,
                max_figures=self.max_figures_per_document,
                now=now,
            )
            recovered_blocks += report["recovered"]
            failed_blocks += report["failed"]
            exhausted_blocks += report["exhausted"]
            pending_blocks += report["pending_after"]
            if report["recovered"] > 0:
                recovered_docs += 1
                if self.on_recovered is not None:
                    self.on_recovered(path, report)

        return {
            "scanned_documents": scanned,
            "recovered_documents": recovered_docs,
            "recovered_blocks": recovered_blocks,
            "failed_blocks": failed_blocks,
            "exhausted_blocks": exhausted_blocks,
            "pending_blocks": pending_blocks,
        }


class S3VlmRetrySweeper:
    """Multi-pod-safe sweeper backed by S3/MinIO canonical bundles and durable re-indexing.

    Downloads each published version's canonical bundle into an ephemeral temp dir,
    retries any due ``needs_vlm_retry=True`` figure blocks, uploads the updated
    immutable canonical bundle back to S3, and invokes ``on_reupload(version, upload)``
    to enqueue a durable ``RETRY_INDEXING`` job.
    """

    def __init__(
        self,
        *,
        documents,
        artifacts,
        generator,
        fallback_generator=None,
        on_reupload: Callable[[dict, object], None] | None = None,
        language: str = "vie",
        max_retries: int = 3,
        base_backoff_seconds: float = 300.0,
        max_documents_per_sweep: int = 20,
        max_figures_per_document: int = 12,
    ):
        if max_retries < 1:
            raise ValueError("max_retries must be positive")
        if base_backoff_seconds < 0:
            raise ValueError("base_backoff_seconds must be non-negative")
        self.documents = documents
        self.artifacts = artifacts
        self.generator = generator
        self.fallback_generator = fallback_generator
        self.on_reupload = on_reupload
        self.language = language
        self.max_retries = max_retries
        self.base_backoff_seconds = base_backoff_seconds
        self.max_documents_per_sweep = max_documents_per_sweep
        self.max_figures_per_document = max_figures_per_document

    def sweep(self, *, now: datetime | None = None) -> dict:
        scanned = 0
        recovered_docs = 0
        recovered_blocks = 0
        failed_blocks = 0
        exhausted_blocks = 0
        pending_blocks = 0
        reindexed_jobs = 0

        versions = self.documents.list_published_versions()
        for version in versions:
            if scanned >= self.max_documents_per_sweep:
                break
            manifest_key = version.get("canonical_manifest_key")
            if not manifest_key:
                continue
            scanned += 1
            try:
                with tempfile.TemporaryDirectory(prefix="lumi-vlm-retry-") as tmp_root:
                    bundle_dir = Path(tmp_root) / "bundle"
                    self.artifacts.download_canonical(
                        manifest_key,
                        bundle_dir,
                        expected_manifest_sha256=version.get("canonical_manifest_sha256"),
                    )
                    canonical_path = bundle_dir / "canonical.json"
                    if not canonical_path.is_file():
                        continue
                    canonical = json.loads(canonical_path.read_text(encoding="utf-8"))
                    if count_pending_vlm_retries(canonical) == 0:
                        continue
                    report = retry_canonical_vlm_blocks(
                        canonical_path,
                        generator=self.generator,
                        fallback_generator=self.fallback_generator,
                        language=self.language,
                        max_retries=self.max_retries,
                        base_backoff_seconds=self.base_backoff_seconds,
                        max_figures=self.max_figures_per_document,
                        now=now,
                    )
                    recovered_blocks += report["recovered"]
                    failed_blocks += report["failed"]
                    exhausted_blocks += report["exhausted"]
                    pending_blocks += report["pending_after"]
                    if report["changed"]:
                        uploaded = self.artifacts.upload_canonical(
                            version["document_id"],
                            version["id"],
                            uuid.uuid4(),
                            bundle_dir,
                            expected_source_sha256=version["source_sha256"],
                        )
                        if report["recovered"] > 0:
                            recovered_docs += 1
                            if self.on_reupload is not None:
                                self.on_reupload(version, uploaded)
                                reindexed_jobs += 1
            except Exception as exc:
                LOGGER.warning(
                    "S3 VLM retry sweep failed for version %s (%s)",
                    version.get("id"),
                    type(exc).__name__,
                )

        return {
            "scanned_documents": scanned,
            "recovered_documents": recovered_docs,
            "recovered_blocks": recovered_blocks,
            "failed_blocks": failed_blocks,
            "exhausted_blocks": exhausted_blocks,
            "pending_blocks": pending_blocks,
            "reindexed_jobs": reindexed_jobs,
        }
