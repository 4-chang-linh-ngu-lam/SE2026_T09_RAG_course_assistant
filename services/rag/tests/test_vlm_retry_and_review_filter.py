"""Unit tests for VLM retry sweeper and NEEDS_REVIEW job status filtering."""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from PIL import Image
import pytest

from services.rag.idp.vlm_retry import (
    VlmRetrySweeper,
    count_pending_vlm_retries,
    retry_canonical_vlm_blocks,
)
from services.rag.worker.job_repository import VALID_JOB_STATUSES
from services.rag.worker.scheduler import WorkerManager
from services.rag.worker.worker_metrics import WorkerMetrics


class _FakeVlmGenerator:
    def __init__(self, *, fail: bool = False):
        self.fail = fail
        self.calls = 0

    def generate(self, messages, schema=None):
        self.calls += 1
        if self.fail:
            raise RuntimeError("upstream 503")
        return {
            "finish_reason": "stop",
            "text": json.dumps(
                {
                    "figure_kind": "informative",
                    "label": "Hình 1.1",
                    "description": "Biểu đồ biểu diễn tốc độ phản ứng theo thời gian.",
                    "key_facts": ["Tốc độ giảm dần theo thời gian"],
                },
                ensure_ascii=False,
            ),
        }


def _write_canonical_with_failed_figure(tmp_path: Path) -> Path:
    crop = tmp_path / "fig1.png"
    Image.new("RGB", (32, 32), color=(240, 240, 240)).save(crop, format="PNG")
    canonical_path = tmp_path / "canonical.json"
    canonical = {
        "document_id": "doc-1",
        "pages": [
            {
                "page_number": 1,
                "blocks": [
                    {
                        "block_id": "b1",
                        "type": "Chart",
                        "block_crop_path": "fig1.png",
                        "caption": "Hình 1.1",
                        "needs_vlm_retry": True,
                    }
                ],
            }
        ],
    }
    canonical_path.write_text(json.dumps(canonical), encoding="utf-8")
    return canonical_path


def test_vlm_retry_backoff_exhaustion_and_recovery(tmp_path: Path) -> None:
    canonical_path = _write_canonical_with_failed_figure(tmp_path)
    t0 = datetime(2026, 12, 13, 0, 0, tzinfo=UTC)

    # Attempt 1 fails -> schedules backoff (+300s)
    failing_gen = _FakeVlmGenerator(fail=True)
    r1 = retry_canonical_vlm_blocks(
        canonical_path,
        generator=failing_gen,
        max_retries=2,
        base_backoff_seconds=300,
        now=t0,
    )
    assert r1["changed"] is True
    assert r1["failed"] == 1
    assert r1["recovered"] == 0
    assert r1["pending_after"] == 1
    assert failing_gen.calls == 1

    # Before backoff expires (+60s) -> deferred, generator NOT called
    r_deferred = retry_canonical_vlm_blocks(
        canonical_path,
        generator=failing_gen,
        max_retries=2,
        base_backoff_seconds=300,
        now=t0 + timedelta(seconds=60),
    )
    assert r_deferred["deferred"] == 1
    assert r_deferred["changed"] is False
    assert failing_gen.calls == 1

    # After backoff (+301s), VLM recovers!
    ok_gen = _FakeVlmGenerator(fail=False)
    r_ok = retry_canonical_vlm_blocks(
        canonical_path,
        generator=ok_gen,
        max_retries=2,
        base_backoff_seconds=300,
        now=t0 + timedelta(seconds=301),
    )
    assert r_ok["changed"] is True
    assert r_ok["recovered"] == 1
    assert r_ok["pending_after"] == 0
    updated = json.loads(canonical_path.read_text(encoding="utf-8"))
    blk = updated["pages"][0]["blocks"][0]
    assert "needs_vlm_retry" not in blk
    assert "Biểu đồ biểu diễn tốc độ phản ứng" in blk["description"]
    assert count_pending_vlm_retries(updated) == 0


def test_vlm_retry_marks_exhausted_after_max_retries(tmp_path: Path) -> None:
    canonical_path = _write_canonical_with_failed_figure(tmp_path)
    t0 = datetime(2026, 12, 13, 0, 0, tzinfo=UTC)
    failing_gen = _FakeVlmGenerator(fail=True)

    r1 = retry_canonical_vlm_blocks(
        canonical_path, generator=failing_gen, max_retries=2, base_backoff_seconds=10, now=t0
    )
    assert r1["exhausted"] == 0
    r2 = retry_canonical_vlm_blocks(
        canonical_path,
        generator=failing_gen,
        max_retries=2,
        base_backoff_seconds=10,
        now=t0 + timedelta(seconds=15),
    )
    assert r2["exhausted"] == 1
    assert r2["pending_after"] == 0
    updated = json.loads(canonical_path.read_text(encoding="utf-8"))
    blk = updated["pages"][0]["blocks"][0]
    assert blk["vlm_retry_exhausted"] is True
    assert blk["needs_vlm_retry"] is False


def test_vlm_retry_sweeper_triggers_callback_and_worker_metrics(tmp_path: Path) -> None:
    canonical_path = _write_canonical_with_failed_figure(tmp_path)
    recovered_paths: list[Path] = []
    sweeper = VlmRetrySweeper(
        lambda: [canonical_path],
        generator=_FakeVlmGenerator(fail=False),
        on_recovered=lambda p, _rep: recovered_paths.append(p),
    )

    class _IdleRepo:
        def claim(self, **kwargs):
            return None

        def requeue_expired(self):
            return []

        def status_counts(self):
            return {}

        def oldest_queued_seconds(self):
            return 0.0

    metrics = WorkerMetrics()
    manager = WorkerManager(
        _IdleRepo(),
        runner=None,
        poll_seconds=0.05,
        reaper_seconds=0.1,
        vlm_retry_sweeper=sweeper,
        vlm_retry_seconds=0.05,
        metrics=metrics,
    )
    manager.start()
    try:
        deadline = time.monotonic() + 2.0
        while not recovered_paths and time.monotonic() < deadline:
            time.sleep(0.02)
    finally:
        assert manager.stop() is True

    assert recovered_paths == [canonical_path]
    snap = metrics.snapshot()
    assert snap["events"].get("vlm_retry_recovered", 0) >= 1
    assert snap["gauges"].get("vlm_retry_pending_blocks") == 0


def test_valid_job_statuses_include_needs_review() -> None:
    assert "NEEDS_REVIEW" in VALID_JOB_STATUSES
    assert "QUEUED" in VALID_JOB_STATUSES
    assert "SUCCEEDED" in VALID_JOB_STATUSES


def test_bootstrap_vlm_retry_sweeper_env_wiring(tmp_path: Path, monkeypatch) -> None:
    from services.rag.worker.bootstrap import _build_vlm_retry_sweeper

    monkeypatch.delenv("RAG_ENABLE_VLM_RETRY_SWEEPER", raising=False)
    monkeypatch.delenv("RAG_VLM_API_KEY", raising=False)
    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
    assert _build_vlm_retry_sweeper(tmp_path) is None

    # Enabled without API key -> degrades gracefully to None instead of crashing
    monkeypatch.setenv("RAG_ENABLE_VLM_RETRY_SWEEPER", "true")
    assert _build_vlm_retry_sweeper(tmp_path) is None

    # Enabled with API key -> builds a live VlmRetrySweeper wired to work_root
    monkeypatch.setenv("RAG_VLM_API_KEY", "test-key-123")
    sweeper = _build_vlm_retry_sweeper(tmp_path)
    assert isinstance(sweeper, VlmRetrySweeper)
    assert sweeper.max_retries == 3


def test_sse_stream_redacts_internal_exception_details() -> None:
    from services.rag.serving.live_loader import LiveOnlineRagService
    from services.rag.serving.service import QueryRequestPayload

    svc = object.__new__(LiveOnlineRagService)

    def _boom(_req):
        raise RuntimeError("redis://internal-secret-host:6379/0 connection refused")

    svc.query = _boom  # type: ignore[method-assign]
    req = QueryRequestPayload(
        tenant_id="t1",
        user_id="u1",
        class_id="c1",
        query="test",
    )
    events = "".join(svc.stream_query(req))
    assert "RuntimeError" in events
    assert "internal-secret-host" not in events
    assert "6379" not in events


def test_s3_vlm_retry_sweeper_downloads_reuploads_and_enqueues_reindex(tmp_path: Path) -> None:
    import uuid
    from services.rag.idp.vlm_retry import S3VlmRetrySweeper

    doc_id = uuid.uuid4()
    ver_id = uuid.uuid4()
    uploaded_calls: list[dict] = []
    reindexed: list[tuple[dict, object]] = []

    class _FakeDocs:
        def list_published_versions(self):
            return [
                {
                    "id": ver_id,
                    "document_id": doc_id,
                    "source_sha256": "abc123",
                    "canonical_manifest_key": "documents/d/versions/v/canonical/manifest.json",
                    "canonical_manifest_sha256": "msha",
                },
                {
                    "id": uuid.uuid4(),
                    "document_id": uuid.uuid4(),
                    "source_sha256": "clean999",
                    "canonical_manifest_key": "documents/clean/manifest.json",
                    "canonical_manifest_sha256": "csha",
                },
            ]

    class _FakeArtifacts:
        def download_canonical(self, manifest_key, destination, *, expected_manifest_sha256=None):
            dest = Path(destination)
            dest.mkdir(parents=True, exist_ok=True)
            if "clean" in manifest_key:
                (dest / "canonical.json").write_text(
                    json.dumps({"document_id": "clean", "pages": [{"page_number": 1, "blocks": []}]}),
                    encoding="utf-8",
                )
                return {}, "clean text"
            _write_canonical_with_failed_figure(dest)
            return {}, "text"

        def upload_canonical(self, document_id, version_id, attempt_id, directory, *, expected_source_sha256):
            canonical = json.loads((Path(directory) / "canonical.json").read_text(encoding="utf-8"))
            uploaded_calls.append(
                {
                    "document_id": document_id,
                    "version_id": version_id,
                    "expected_source_sha256": expected_source_sha256,
                    "description": canonical["pages"][0]["blocks"][0].get("description", ""),
                }
            )
            return type(
                "_Upload",
                (),
                {"manifest_key": "documents/d/versions/v/new/manifest.json", "manifest_sha256": "newsha"},
            )()

    sweeper = S3VlmRetrySweeper(
        documents=_FakeDocs(),
        artifacts=_FakeArtifacts(),
        generator=_FakeVlmGenerator(fail=False),
        on_reupload=lambda ver, up: reindexed.append((ver, up)),
    )
    report = sweeper.sweep()
    assert report["scanned_documents"] == 2
    assert report["recovered_documents"] == 1
    assert report["recovered_blocks"] == 1
    assert report["reindexed_jobs"] == 1
    assert len(uploaded_calls) == 1
    assert "Biểu đồ biểu diễn tốc độ phản ứng" in uploaded_calls[0]["description"]
    assert len(reindexed) == 1
    assert reindexed[0][1].manifest_key.endswith("/new/manifest.json")

