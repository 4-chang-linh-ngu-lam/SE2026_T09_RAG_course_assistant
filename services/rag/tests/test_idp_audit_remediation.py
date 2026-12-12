"""Regression tests covering all 8 IDP audit remediation items."""

from __future__ import annotations

import ast
import io
import json
import threading
import tomllib
import urllib.error
import urllib.request
from pathlib import Path

import fitz
import numpy as np
from PIL import Image, ImageDraw
import pytest

from idp.backends.layout import detect_missed_ink_regions
from idp.backends.native.registry import NativeParseResult, NativeParserRegistry, default_native_parser_registry
from idp.backends.native.spreadsheets_slides import csv_pages, pptx_pages, xlsx_pages
from idp.backends.native.text_formats import (
    decode_txt,
    email_pages,
    html_pages,
    md_pages,
    txt_pages,
)
from idp.canonical import contract as canonical_contract
from idp.config import GENERAL, MATH_VI, ParseConfig, RenderConfig, detect_math_profile
from idp.evidence.vl_fusion import fuse_vl_regions, regions, vl_reread_page
from idp.evidence.recovery import RecoveryOptions
from idp.ingest import ingest_file
from idp.input.profiler import PageProfile, profile_pdf_page
from idp.input.validation import InputError
from idp.pipeline.native_escalation import vlm_read_native_blocks
from idp.pipeline.ocr_executor import execute_ruled_table_task, run_scan_page_with_retry, vlm_structured_ocr_tasks
from idp.pipeline.page_router import PageDecision, PageRoute, PageRouter
from idp.pipeline.region_router import RegionAction, RegionRouter, RegionTask
from idp.pipeline.reporting import enrichment_summary, maybe_upgrade_auto_profile
from idp.pipeline.scheduler import AdaptiveScheduler, ModelPool
from idp.processing.render import PageRenderCache
from idp.runtime.compatibility import probe_runtime, runtime_manifest
from idp.serving.client import CircuitOpenError, LocalRegionError, ModelOriginPolicy, ServingCircuitBreaker
from idp.validation.calibration import (
    CalibrationRegistry,
    IsotonicCalibrator,
    PlattCalibrator,
    build_confidence_meta,
    expected_calibration_error,
)
from idp.validation.quality_gate import audit_canonical

RAG_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = RAG_ROOT.parents[1]


# ---------------------------------------------------------------------------
# 1. VLM token logprobs confidence & structured region OCR
# ---------------------------------------------------------------------------


def test_vlm_read_native_blocks_extracts_token_logprob_confidence(tmp_path):
    pdf_path = tmp_path / "native.pdf"
    doc = fitz.open()
    page = doc.new_page(width=400, height=200)
    page.insert_text((40, 60), "Giai phuong trinh")
    doc.save(pdf_path)
    doc.close()

    cache = PageRenderCache(pdf_path, tmp_path / "render", RenderConfig(base_dpi=150))
    try:
        scheduler = AdaptiveScheduler()
        block = {
            "block_id": "p0001_b001",
            "block_type": "Text",
            "bbox": [30.0, 40.0, 260.0, 90.0],
            "text": "Giai phuong trinh",
            "source": "pymupdf",
            "confidence": None,
            "review_flags": [{"code": "TEXT_ENCODING_REVIEW", "severity": "warning"}],
        }
        page_dict = {"page_id": 1, "page_size": [400, 200], "blocks": [block], "review": []}

        class _LogprobVLReader:
            def __call__(self, image, kind):
                return [
                    ("Giải", 0.97, []),
                    (" phương", 0.96, []),
                    (" trình", 0.95, []),
                ]

        vlm_read_native_blocks(
            page_dict,
            [block],
            RegionAction.VLM_TEXT,
            tmp_path / "out",
            cache,
            scheduler,
            "general",
            vl_reader=_LogprobVLReader(),
            region_timeout_seconds=10.0,
        )
        assert block["text"] == "Giải phương trình"
        assert block["confidence"] == 0.95
        assert block["confidence_meta"]["score_kind"] == "vlm_min_token_prob"
        assert block["confidence_meta"]["is_calibrated"] is False
        assert not any(f["code"] == "VLM_UNSCORED_REVIEW" for f in block["review_flags"])
    finally:
        cache.close()


def test_vlm_structured_ocr_tasks_handles_text_table_and_formula_validation(tmp_path):
    img_path = tmp_path / "scan.png"
    Image.new("RGB", (600, 800), "white").save(img_path)
    cache = PageRenderCache(None, tmp_path / "render", precomputed_images={1: img_path})
    try:
        scheduler = AdaptiveScheduler()
        page_dict = {
            "page_id": 1,
            "page_size": [600, 800],
            "blocks": [
                {"block_id": "p0001_ocr1", "block_type": "Text", "bbox": [20, 20, 300, 80], "text": "old"}
            ],
            "review": [],
        }

        class _StructuredReader:
            def read_region_structured(self, crop_path, kind, timeout=10.0):
                if kind == "Text":
                    return {"text": "Đoạn văn bản đã đọc"}
                if kind == "Table":
                    return {"table_html": "<table><tr><th>A</th><th>B</th></tr><tr><td>1</td><td>2</td></tr></table>"}
                if kind == "Equation":
                    return {"latex": r"$\frac{1}{2$"}  # intentionally unbalanced brace
                return {}

        tasks = [
            RegionTask(
                region_id="r_text",
                kind="Text",
                bbox=[20, 20, 300, 80],
                action=RegionAction.VLM_TEXT,
                source_block_ids=["p0001_ocr1"],
            ),
            RegionTask(
                region_id="r_table",
                kind="Table",
                bbox=[20, 100, 300, 260],
                action=RegionAction.VLM_TABLE,
            ),
            RegionTask(
                region_id="r_eq",
                kind="Equation",
                bbox=[20, 280, 300, 360],
                action=RegionAction.VLM_FORMULA,
            ),
        ]
        vlm_structured_ocr_tasks(
            page_dict,
            tasks,
            tmp_path / "out",
            cache,
            scheduler,
            vl_reader=_StructuredReader(),
            region_timeout_seconds=10.0,
        )
        ids = {b["block_id"] for b in page_dict["blocks"]}
        assert "p0001_ocr1" not in ids
        assert {"p0001_r_text", "p0001_r_table", "p0001_r_eq"} <= ids

        eq = next(b for b in page_dict["blocks"] if b["block_id"] == "p0001_r_eq")
        assert eq["latex_validation"][0]["valid"] is False
        assert any(f["code"] == "LATEX_INVALID" for f in eq["review_flags"])

        tbl = next(b for b in page_dict["blocks"] if b["block_id"] == "p0001_r_table")
        assert tbl["table_shape"] == [2, 2]
        assert tbl["confidence"] is None
        assert tbl["confidence_meta"]["is_calibrated"] is False
    finally:
        cache.close()


def test_fuse_vl_regions_runs_real_latex_validation():
    page = {"page_id": 1, "page_size": [600, 800], "blocks": []}
    regs = [("Equation", (10.0, 10.0, 200.0, 80.0), [])]
    reads = [([("x", 0.99, []), ("^", 0.98, []), ("{", 0.97, []), ("2", 0.99, [])], None)]
    fuse_vl_regions(page, regs, reads)
    eq = page["blocks"][0]
    assert eq["latex_validation"][0]["valid"] is False
    assert any(f["code"] == "LATEX_INVALID" for f in eq["review_flags"])
    assert eq["confidence_meta"]["score_kind"] == "vlm_min_token_prob"


# ---------------------------------------------------------------------------
# 2. Canonical v1/v2 unification & idp.publish
# ---------------------------------------------------------------------------


def test_canonical_v1_and_v2_unification_preserves_bare_legacy_citations():
    sha = "a" * 64
    v1_doc = {
        "schema_version": "idp-canonical-1",
        "source_sha256": sha,
        "pages": [
            {
                "page_id": 1,
                "page_route": "SCAN_FAST_OCR",
                "blocks": [
                    {
                        "block_id": "p0001_b001",
                        "block_type": "Text",
                        "text": "Định lí Pytago",
                        "source": "pymupdf",
                        "confidence": None,
                    }
                ],
            }
        ],
    }
    normalized = canonical_contract.normalize_canonical(v1_doc)
    assert normalized["document_version"] == f"sha256:{sha}"
    blk = normalized["pages"][0]["blocks"][0]
    assert blk["provenance"]["version"] == canonical_contract.PROVENANCE_VERSION
    assert blk["provenance"]["region_id"] is None
    assert blk["provenance"]["evidence_refs"] == []
    assert normalized["pages"][0]["page_route"] == "SCAN_FAST_OCR"

    audit = audit_canonical(normalized)
    assert audit["quality"]["confidence_calibrated"] is False
    assert audit["quality"]["confidence_semantics"] == "deterministic_native_no_ocr_score"

    v2_ocr = {
        "schema_version": "idp-canonical-2",
        "source_sha256": sha,
        "pages": [
            {
                "page_id": 1,
                "blocks": [
                    {
                        "block_id": "p0001_b001",
                        "block_type": "Text",
                        "text": "Định lí Pytago",
                        "source": "tesseract",
                        "confidence": 0.88,
                    }
                ],
            }
        ],
    }
    norm_v2 = canonical_contract.normalize_canonical(v2_ocr)
    audit_v2 = audit_canonical(norm_v2)
    assert audit_v2["quality"]["confidence_calibrated"] is False
    assert audit_v2["quality"]["confidence_semantics"] == "uncalibrated_heuristic_routing_score"


def test_ingest_file_emits_runtime_manifest_and_unified_provenance(tmp_path):
    pdf_path = tmp_path / "clean.pdf"
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((50, 80), "Tai lieu mon Lich su Viet Nam danh cho hoc sinh pho thong nam 2026.")
    doc.save(pdf_path)
    doc.close()

    out_dir = tmp_path / "out"
    result = ingest_file(pdf_path, out_dir)
    canonical = json.loads((out_dir / "canonical.json").read_text(encoding="utf-8"))
    report = json.loads((out_dir / "report.json").read_text(encoding="utf-8"))
    assert canonical["schema_version"] == "idp-canonical-1"
    assert canonical["canonical_contract_version"] == canonical_contract.CANONICAL_CONTRACT_VERSION
    assert canonical["provenance_version"] == canonical_contract.PROVENANCE_VERSION
    assert canonical["document_version"].startswith("sha256:")
    assert canonical["runtime_manifest"]["schema_version"] == "idp-runtime-compat-1"
    assert report["runtime_manifest"]["schema_version"] == "idp-runtime-compat-1"
    assert result["ingestion_auto_publish_pass"] is True


# ---------------------------------------------------------------------------
# 3. Pluggable NativeParserRegistry & clean splits
# ---------------------------------------------------------------------------


def test_native_parser_registry_and_legacy_facade_exports(tmp_path):
    reg = default_native_parser_registry()
    for expected in ("docx", "text", "markdown", "html", "csv", "xlsx", "pptx", "email"):
        assert reg.has(expected)

    custom = NativeParserRegistry()
    custom.register(
        "custom_fmt",
        lambda src, assets, *, profile_name="general", options=None: NativeParseResult(
            pages=[{"page_id": 1, "blocks": [], "profile": profile_name}],
            source_type="custom",
        ),
    )
    sample = tmp_path / "x.custom"
    sample.write_text("hi", encoding="utf-8")
    parsed = custom.parse("custom_fmt", sample, tmp_path / "assets", profile_name="math_vi")
    assert parsed.source_type == "custom"
    assert parsed.pages[0]["profile"] == "math_vi"

    # Facade exports remain callable/importable without circular imports
    assert callable(txt_pages)
    assert callable(md_pages)
    assert callable(html_pages)
    assert callable(csv_pages)
    assert callable(xlsx_pages)
    assert callable(pptx_pages)
    assert callable(email_pages)
    assert callable(decode_txt)
    assert callable(regions) and callable(vl_reread_page) and callable(enrichment_summary)

    bench_ast = ast.parse((RAG_ROOT / "tools" / "benchmark_idp.py").read_text(encoding="utf-8"))
    imported = {
        node.module
        for node in ast.walk(bench_ast)
        if isinstance(node, ast.ImportFrom) and node.module
    }
    assert "idp.documents.digital" not in imported


# ---------------------------------------------------------------------------
# 4. Heuristic routing fixes, missed-ink recovery & retry DPI
# ---------------------------------------------------------------------------


def test_scan_with_header_trap_and_vector_risk_escalate_to_ocr(tmp_path):
    pdf_path = tmp_path / "scan_with_header.pdf"
    scan_img = Image.new("RGB", (600, 800), "white")
    buf = io.BytesIO()
    scan_img.save(buf, format="PNG")

    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    page.insert_image(fitz.Rect(10, 50, 590, 790), stream=buf.getvalue())
    page.insert_text((30, 30), "Truong THPT Nguyen Trai - De kiem tra Toan lop 12")
    doc.save(pdf_path)
    doc.close()

    with fitz.open(pdf_path) as opened:
        profile = profile_pdf_page(opened[0], 1)

    assert "scan_with_header_large_image" in profile.routing_signals
    decision = PageRouter().route_page(profile, has_layout=True, has_vlm=True)
    assert decision.route == PageRoute.SCAN_LAYOUT_HYBRID
    assert decision.ocr_required is True
    assert "scan_with_header_large_image" in decision.reasons
    assert decision.risk_score >= 0.70

    vector_profile = PageProfile(
        page_id=2,
        width=600,
        height=800,
        rotation=0,
        char_count=75,
        word_count=12,
        letter_ratio=0.80,
        text_block_count=1,
        garbled_block_count=0,
        garbled_block_ratio=0.0,
        has_encoding_issues=False,
        encoding_issue_codes=[],
        garbled=False,
        repeated_url_only=False,
        scan_noise=False,
        ocr_reason=None,
        math_font_spans=0,
        math_char_count=0,
        math_ratio=0.0,
        has_fragment_math=False,
        has_table_grid=False,
        drawing_count=320,
        image_count=0,
        image_area_ratio=0.0,
        max_single_image_ratio=0.0,
        is_multi_column_native=False,
        is_toc=False,
        blank=False,
        text_area_ratio=0.02,
        uncovered_image_ratio=0.0,
        vector_text_risk=True,
        routing_risk_score=0.5,
    )
    vec_decision = PageRouter().route_page(vector_profile, has_layout=False, has_vlm=False)
    assert vec_decision.route == PageRoute.SCAN_FAST_OCR
    assert "vector_outlined_text_risk" in vec_decision.reasons


def test_region_router_tightens_early_exit_on_degraded_preprocessing_and_column_split():
    router = RegionRouter()
    base_page = {
        "page_size": [1200, 1600],
        "blocks": [
            {"block_id": "b1", "block_type": "Text", "bbox": [50, 100, 480, 124], "text": "Dong van ban sach.", "confidence": 0.86},
            {"block_id": "b2", "block_type": "Text", "bbox": [700, 100, 1120, 124], "text": "Cot thu hai doc lap.", "confidence": 0.86},
        ],
    }
    clean_tasks = router.route_ocr_page_regions(base_page, None, has_vlm=True, image_size=(1200, 1600))
    assert len(clean_tasks) == 2
    assert all(t.action == RegionAction.NATIVE_KEEP for t in clean_tasks)

    blurry_page = {**base_page, "preprocessing": {"blurry": True}}
    degraded_tasks = router.route_ocr_page_regions(blurry_page, None, has_vlm=True, image_size=(1200, 1600))
    assert all(t.action == RegionAction.VLM_TEXT for t in degraded_tasks)
    assert all("degraded_scan_image" in t.reasons for t in degraded_tasks)


def test_detect_missed_ink_regions_finds_uncovered_ink_block(tmp_path):
    img = Image.new("RGB", (600, 400), "white")
    draw = ImageDraw.Draw(img)
    draw.rectangle([40, 40, 220, 75], fill="black")  # covered by existing OCR line
    draw.text((80, 220), "MISSED REGION CONTENT", fill="black")
    draw.rectangle([70, 215, 340, 250], fill="black")
    img_path = tmp_path / "ink.png"
    img.save(img_path)

    missed = detect_missed_ink_regions(
        img_path,
        [{"bbox": [35, 35, 225, 80], "text": "Covered"}],
    )
    assert any(box[1] >= 180 and box[3] <= 300 for item in missed for box in [item["bbox"]])


def test_run_scan_page_with_retry_rerenders_at_retry_dpi(tmp_path):
    pdf_path = tmp_path / "low_conf.pdf"
    doc = fitz.open()
    page = doc.new_page(width=400, height=500)
    page.insert_text((40, 100), "Noi dung can doc lai o DPI cao hon")
    doc.save(pdf_path)
    doc.close()

    out_dir = tmp_path / "out"
    cache = PageRenderCache(pdf_path, tmp_path / "render", RenderConfig(base_dpi=150))
    calls: list[int] = []

    def fake_ocr(image_path, ocr_dir, pid, *, lang, profile):
        with Image.open(image_path) as opened:
            calls.append(opened.width)
        conf = 42.0 if len(calls) == 1 else 94.0
        return [{"text": "Nội dung rõ nét", "confidence": conf, "bbox": [20, 40, 200, 60]}]

    try:
        cfg = ParseConfig()
        decision = PageDecision(
            page_id=1,
            route=PageRoute.SCAN_FAST_OCR,
            level=1,
            render_required=True,
            ocr_required=True,
        )
        result = run_scan_page_with_retry(
            decision,
            profile_width=400.0,
            profile_height=500.0,
            ocr_reason=None,
            out_dir=out_dir,
            assets_dir=out_dir / "assets",
            lang="vie",
            profile_name="general",
            render_cache=cache,
            scheduler=AdaptiveScheduler(),
            telemetry={"ocr_calls": 0, "region_actions": {}, "vlm_skipped_early_exit": 0, "vlm_budget_skipped": 0},
            config=cfg,
            detector=None,
            vl_reader=None,
            dual_reader=None,
            region_router=RegionRouter(cfg.router),
            recovery_options=RecoveryOptions(),
            has_vlm=False,
            record_task_telemetry=lambda *_a: None,
            inc_ocr_calls=lambda tel, n=1: tel.__setitem__("ocr_calls", tel["ocr_calls"] + n),
            ocr_page_image_fn=fake_ocr,
            detect_panels_fn=lambda *_a: [],
        )
        assert len(calls) == 2
        assert result["render_provenance"]["dpi"] == cfg.render.retry_dpi
    finally:
        cache.close()


# ---------------------------------------------------------------------------
# 5. Math profile default & SGK accuracy without false positives
# ---------------------------------------------------------------------------


def test_math_profile_defaults_to_auto_and_upgrades_sgk_math_post_ocr():
    assert ParseConfig().profile == "auto"
    assert detect_math_profile("a-b") is GENERAL
    assert detect_math_profile("2026-11-24 e-learning pre-commit") is GENERAL
    sgk = (
        "Cho tam giác ABC vuông tại A, chứng minh định lý với phân số 3/4 "
        "và tìm nghiệm đa thức phương trình bậc hai."
    )
    assert detect_math_profile(sgk) is MATH_VI

    pages = [
        {
            "page_id": 1,
            "profile": "general",
            "blocks": [
                {
                    "block_id": "p0001_b1",
                    "block_type": "Text",
                    "text": sgk,
                    "markdown": sgk,
                }
            ],
        }
    ]
    upgraded = maybe_upgrade_auto_profile(
        pages,
        requested_profile="auto",
        current_profile=GENERAL,
    )
    assert upgraded is MATH_VI
    assert pages[0]["profile"] == "math_vi"


# ---------------------------------------------------------------------------
# 6. Model serving isolation, allowlist, auth & circuit breaker
# ---------------------------------------------------------------------------


def test_serving_policy_circuit_breaker_and_remote_mode_guard(tmp_path):
    with pytest.raises(LocalRegionError, match="loopback"):
        ModelOriginPolicy().validate("http://vlm-serving:8081")

    ModelOriginPolicy(allowed_hosts=("vlm-serving",)).validate("http://vlm-serving:8081")
    with pytest.raises(LocalRegionError, match="outside loopback"):
        ModelOriginPolicy(allowed_hosts=("vlm-serving",)).validate("http://untrusted:8081")

    breaker = ServingCircuitBreaker(failure_threshold=2, cooldown_seconds=60.0)
    assert breaker.allow_request() is True
    breaker.record_failure("timeout")
    assert breaker.state()["status"] == "closed"
    breaker.record_failure("timeout")
    assert breaker.state()["status"] == "open"
    assert breaker.allow_request() is False
    assert breaker.state()["total_short_circuits"] == 1
    breaker.record_success()
    assert breaker.state()["status"] == "closed"

    with pytest.raises(InputError) as exc_info:
        ModelPool().get_layout_detector(tmp_path, serving_mode="remote")
    assert exc_info.value.code == "MODEL_SERVING_REMOTE_ONLY"


class _InMemorySocket:
    def __init__(self, raw_request: bytes) -> None:
        self._rfile = io.BytesIO(raw_request)
        self._wfile = io.BytesIO()

    def makefile(self, mode: str, *_args, **_kwargs):
        return self._rfile if "r" in mode else self._wfile

    def setsockopt(self, *_args) -> None:
        pass

    def sendall(self, data: bytes) -> None:
        self._wfile.write(data)

    def close(self) -> None:
        pass


def _dispatch_http(server, raw_request: bytes) -> tuple[int, dict]:
    sock = _InMemorySocket(raw_request)
    server.RequestHandlerClass(sock, ("127.0.0.1", 50000), server)
    raw_resp = sock._wfile.getvalue().decode("utf-8")
    head, _, body = raw_resp.partition("\r\n\r\n")
    status = int(head.splitlines()[0].split()[1])
    return status, json.loads(body)


def test_gpu_layout_server_enforces_service_key_and_exposes_metrics():
    from tools.gpu_layout_server import create_server

    class _FakeBackend:
        revision = "test-rev"
        identity = {"name": "FakeLayout", "revision": "test-rev"}

        def health(self):
            return {"status": "ok"}

        def predict_image_bytes(self, _raw):
            return [{"bbox": [1.0, 2.0, 30.0, 40.0], "kind": "text", "layout_score": 0.99}]

    server = create_server("127.0.0.1", 0, _FakeBackend(), service_key="top-secret-key")
    try:
        buf = io.BytesIO()
        Image.new("RGB", (64, 64), "white").save(buf, format="PNG")
        payload = json.dumps({"image_base64": __import__("base64").b64encode(buf.getvalue()).decode()}).encode()

        unauth_req = (
            b"POST /v1/layout HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\n"
            + f"Content-Length: {len(payload)}\r\nConnection: close\r\n\r\n".encode()
            + payload
        )
        status, _ = _dispatch_http(server, unauth_req)
        assert status == 401

        auth_req = (
            b"POST /v1/layout HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\n"
            + b"X-Model-Service-Key: top-secret-key\r\n"
            + f"Content-Length: {len(payload)}\r\nConnection: close\r\n\r\n".encode()
            + payload
        )
        status, body = _dispatch_http(server, auth_req)
        assert status == 200
        assert len(body["boxes"]) == 1

        metrics_req = b"GET /metrics HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n"
        status, metrics = _dispatch_http(server, metrics_req)
        assert status == 200
        assert metrics["requests"] == 1
        assert metrics["unauthorized"] == 1
    finally:
        server.server_close()


# ---------------------------------------------------------------------------
# 7. External runtime compatibility probe & bounded dependency versions
# ---------------------------------------------------------------------------


def test_runtime_compatibility_probe_detects_broken_tessdata_and_bounded_toml(monkeypatch):
    monkeypatch.setenv("TESSDATA_PREFIX", "/nonexistent/tessdata/dir")
    monkeypatch.setattr("shutil.which", lambda name: None if name != "tesseract" else "tesseract")
    report = probe_runtime(include_external_binaries=True, force_refresh=True)
    assert report["schema_version"] == "idp-runtime-compat-1"
    assert report["packages"]["pymupdf"]["compatible"] is True
    assert any("TESSDATA_PREFIX" in w for w in report["warnings"])

    manifest = runtime_manifest(include_external_binaries=False)
    assert manifest["schema_version"] == "idp-runtime-compat-1"
    assert "pymupdf" in manifest["packages"]


def test_document_service_bounds_idp_dependency_versions():
    # The Document service hosts the IDP worker; branches that ship the engine
    # without services/document cannot check its manifest.
    pyproject = REPO_ROOT / "services" / "document" / "pyproject.toml"
    if not pyproject.is_file():
        pytest.skip("services/document is not part of this checkout")
    doc_pyproject = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    deps = doc_pyproject["project"]["dependencies"]
    bounded_targets = ("pymupdf", "pillow", "pdfplumber", "numpy", "opencv-python-headless", "pypandoc-binary")
    for target in bounded_targets:
        matched = [d for d in deps if d.lower().startswith(target.lower())]
        assert matched and "<" in matched[0], f"{target} must have an upper version bound in dependencies"


# ---------------------------------------------------------------------------
# 8. Confidence semantics & calibration accuracy
# ---------------------------------------------------------------------------


def test_ruled_table_fallback_does_not_fabricate_numeric_confidence(tmp_path):
    img_path = tmp_path / "tbl.png"
    Image.new("RGB", (400, 300), "white").save(img_path)
    cache = PageRenderCache(None, tmp_path / "render", precomputed_images={1: img_path})
    try:
        page = {"page_id": 1, "page_size": [400, 300], "blocks": [], "review": []}

        class _VlmTableOnly:
            def read_region_structured(self, crop, kind, timeout=10.0):
                return {"table_html": "<table><tr><td>1</td><td>2</td></tr></table>"}

        execute_ruled_table_task(
            page,
            RegionTask(region_id="tbl1", kind="Table", bbox=[10, 10, 390, 290], action=RegionAction.RULED_TABLE_OCR),
            target_block=None,
            out_dir=tmp_path / "out",
            assets_dir=tmp_path / "out" / "assets",
            lang="vie",
            render_cache=cache,
            scheduler=AdaptiveScheduler(),
            telemetry={"ocr_calls": 0},
            region_timeout_seconds=10.0,
            vl_reader=_VlmTableOnly(),
            inc_ocr_calls=lambda tel, n=1: tel.__setitem__("ocr_calls", tel["ocr_calls"] + n),
            force_vlm=True,
        )
        blk = page["blocks"][0]
        assert blk["confidence"] is None
        assert blk["confidence_meta"]["is_calibrated"] is False
        assert blk["confidence_meta"]["score_kind"] == "vlm_unscored"
    finally:
        cache.close()


def test_weak_cpu_table_is_flagged_low_confidence_and_keeps_vlm_error(tmp_path, monkeypatch):
    import idp.pipeline.ocr_executor as executor

    class _WeakGrid:
        def __init__(self, lang):
            pass

        def __call__(self, crop, timeout):
            return {
                "table_html": "<table><tr><td>rac</td><td>x</td></tr></table>",
                "cells": [],
                "ocr_confidence": 0.41,
                "score_kind": "table_grid_ocr_heuristic",
                "source": "opencv_grid_tesseract",
            }

    class _FailingVlm:
        def read_region_structured(self, crop, kind, timeout=10.0):
            raise RuntimeError("vlm down")

    monkeypatch.setattr(executor, "GridTableReader", _WeakGrid)
    img_path = tmp_path / "tbl.png"
    Image.new("RGB", (400, 300), "white").save(img_path)
    cache = PageRenderCache(None, tmp_path / "render", precomputed_images={1: img_path})
    try:
        page = {"page_id": 1, "page_size": [400, 300], "blocks": [], "review": []}
        execute_ruled_table_task(
            page,
            RegionTask(
                region_id="tbl1", kind="Table", bbox=[10, 10, 390, 290],
                action=RegionAction.RULED_TABLE_OCR, fallback=RegionAction.VLM_TABLE,
            ),
            target_block=None,
            out_dir=tmp_path / "out",
            assets_dir=tmp_path / "out" / "assets",
            lang="vie",
            render_cache=cache,
            scheduler=AdaptiveScheduler(),
            telemetry={"ocr_calls": 0},
            region_timeout_seconds=10.0,
            vl_reader=_FailingVlm(),
            inc_ocr_calls=lambda tel, n=1: tel.__setitem__("ocr_calls", tel["ocr_calls"] + n),
        )
        blk = page["blocks"][0]
        codes = {f["code"] for f in blk["review_flags"]}
        assert blk["source"] == "opencv_grid_tesseract" and blk["confidence"] == 0.41
        assert "LOW_CONFIDENCE" in codes
        assert "RuntimeError" in blk["structured_provenance"]["vlm_error"]
    finally:
        cache.close()


def test_vlm_table_retries_once_after_truncated_output(tmp_path, monkeypatch):
    import idp.pipeline.ocr_executor as executor
    from idp.serving.client import LocalRegionError

    class _WeakGrid:
        def __init__(self, lang):
            pass

        def __call__(self, crop, timeout):
            return {"table_html": "<table><tr><td>x</td></tr></table>", "cells": [],
                    "ocr_confidence": 0.41, "source": "opencv_grid_tesseract"}

    class _FlakyVlm:
        calls = 0

        def read_region_structured(self, crop, kind, timeout=10.0):
            type(self).calls += 1
            if type(self).calls == 1:
                raise LocalRegionError("INCOMPLETE", "local region output incomplete")
            return {"table_html": "<table><tr><td>a&gt;0</td><td>a&lt;0</td></tr></table>"}

    monkeypatch.setattr(executor, "GridTableReader", _WeakGrid)
    img_path = tmp_path / "tbl.png"
    Image.new("RGB", (400, 300), "white").save(img_path)
    cache = PageRenderCache(None, tmp_path / "render", precomputed_images={1: img_path})
    try:
        page = {"page_id": 1, "page_size": [400, 300], "blocks": [], "review": []}
        execute_ruled_table_task(
            page,
            RegionTask(
                region_id="tbl1", kind="Table", bbox=[10, 10, 390, 290],
                action=RegionAction.RULED_TABLE_OCR, fallback=RegionAction.VLM_TABLE,
            ),
            target_block=None, out_dir=tmp_path / "out", assets_dir=tmp_path / "out" / "assets",
            lang="vie", render_cache=cache, scheduler=AdaptiveScheduler(),
            telemetry={"ocr_calls": 0}, region_timeout_seconds=10.0, vl_reader=_FlakyVlm(),
            inc_ocr_calls=lambda tel, n=1: tel.__setitem__("ocr_calls", tel["ocr_calls"] + n),
        )
        blk = page["blocks"][0]
        assert _FlakyVlm.calls == 2
        assert blk["source"] != "opencv_grid_tesseract"
        assert "vlm_error" not in blk["structured_provenance"]
        assert "LOW_CONFIDENCE" not in {f["code"] for f in blk["review_flags"]}
    finally:
        cache.close()


def test_canonical_blocks_flag_any_score_below_gate_floor():
    from idp.canonical.schema import canonical_blocks
    from idp.validation.quality_gate import audit_canonical

    def blk(block_id, confidence, flags=()):
        return {
            "block_id": block_id, "type": "Text", "bbox": [10, 10, 100, 40], "text": "x",
            "source": "tesseract_ocr", "confidence": confidence,
            "review_flags": [{"code": c, "severity": "warning"} for c in flags],
        }

    page = {
        "page_id": 1, "page_size": [200, 200], "status": "ok", "review": [],
        "blocks": [blk("low", 0.40), blk("ok", 0.90), blk("layout", 0.40, ["LOW_LAYOUT_CONFIDENCE"])],
    }
    blocks = {b["block_id"]: b for b in canonical_blocks(page)}
    low_flags = [f["code"] for f in blocks["low"]["review_flags"]]
    assert low_flags == ["LOW_CONFIDENCE"]
    assert not blocks["ok"]["review_flags"]
    assert [f["code"] for f in blocks["layout"]["review_flags"]] == ["LOW_LAYOUT_CONFIDENCE"]
    page["blocks"] = list(blocks.values())
    report = audit_canonical({"pages": [page], "expected_pages": [1]}, profile="general")
    assert report["checks"]["low_confidence_flagged"]["pass"]


def test_calibration_metrics_and_calibrator_fitting_roundtrip():
    rng = np.random.default_rng(7)
    raw_scores = [float(x) for x in np.clip(rng.uniform(0.55, 0.99, size=120), 0.05, 0.99)]
    # Make probabilities systematically overconfident (~0.55..0.85 true accuracy)
    labels = [bool(rng.random() < (0.35 + 0.45 * s)) for s in raw_scores]

    raw_ece = expected_calibration_error(raw_scores, labels, n_bins=10)
    assert raw_ece["overconfidence_gap"] > 0.0

    platt = PlattCalibrator.fit(raw_scores, labels, min_samples=30, max_verified_ece=0.15)
    iso = IsotonicCalibrator.fit(raw_scores, labels, min_samples=30, max_verified_ece=0.15)
    assert platt.metrics["post_fit"]["ece"] <= raw_ece["ece"]
    assert iso.metrics["post_fit"]["ece"] <= raw_ece["ece"]

    reg = CalibrationRegistry()
    reg.register(platt, source="tesseract", score_kind="tesseract_word_heuristic", profile="auto")
    restored = CalibrationRegistry.from_dict(reg.to_dict())
    active = restored.get(source="tesseract", score_kind="tesseract_word_heuristic", profile="auto")
    assert active is not None and active.verified is True

    cal_meta = build_confidence_meta(0.90, source="tesseract", calibrator=active)
    assert cal_meta["is_calibrated"] is True
    assert cal_meta["calibrated_probability"] is not None

    unverified = PlattCalibrator(a=1.0, b=0.0, verified=False)
    unverified_meta = build_confidence_meta(0.90, source="tesseract", calibrator=unverified)
    assert unverified_meta["is_calibrated"] is False
    assert unverified_meta["calibrated_probability"] is None


# ---------------------------------------------------------------------------
# 9. Remote throughput optimizations (keep-alive, JPEG layout, batching)
# ---------------------------------------------------------------------------


def test_post_json_keepalive_reuses_connection_retries_stale_and_rejects_redirects(monkeypatch):
    import base64
    import http.client
    from idp.backends.layout import RemoteLayoutDetector
    from idp.pipeline.orchestrator import AdaptiveHybridOrchestrator
    from idp.serving import client as serving_client

    created: list[object] = []
    serving_client._THREAD_LOCAL_CONNS.conns = {}
    behaviors = [
        ("ok", 200, b'{"ok": 1}'),
        ("ok", 200, b'{"ok": 2}'),
        ("stale_once", 200, b'{"ok": 3}'),
        ("ok", 302, b""),
    ]

    class _FakeResp:
        def __init__(self, status: int, body: bytes) -> None:
            self.status = status
            self.reason = "OK" if status == 200 else "Found"
            self.headers = {"Connection": "keep-alive"}
            self._body = body

        def read(self, _n: int = -1) -> bytes:
            return self._body

    class _FakeHTTPConnection:
        def __init__(self, host: str, port: int, timeout: float = 10.0) -> None:
            self.host = host
            self.port = port
            self.timeout = timeout
            self.sock = None
            self.closed = False
            self._next: tuple[int, bytes] | None = None
            created.append(self)

        def request(self, _method: str, _path: str, body: bytes = b"", headers: dict | None = None) -> None:
            assert headers and headers.get("Connection") == "keep-alive"
            mode, status, payload = behaviors.pop(0)
            if mode == "stale_once":
                raise http.client.RemoteDisconnected("stale keep-alive socket")
            self._next = (status, payload)

        def getresponse(self) -> _FakeResp:
            assert self._next is not None
            return _FakeResp(*self._next)

        def close(self) -> None:
            self.closed = True

    monkeypatch.setattr(serving_client.http.client, "HTTPConnection", _FakeHTTPConnection)

    r1 = serving_client.post_json_keepalive("http://127.0.0.1:8111/v1/chat/completions", b"{}", {}, timeout=5.0, max_bytes=1024)
    r2 = serving_client.post_json_keepalive("http://127.0.0.1:8111/v1/chat/completions", b"{}", {}, timeout=5.0, max_bytes=1024)
    assert r1 == b'{"ok": 1}'
    assert r2 == b'{"ok": 2}'
    assert len(created) == 1  # Connection reused!

    # Inject next ok response after the stale disconnect retry
    behaviors.insert(1, ("ok", 200, b'{"ok": 3}'))
    r3 = serving_client.post_json_keepalive("http://127.0.0.1:8111/v1/chat/completions", b"{}", {}, timeout=5.0, max_bytes=1024)
    assert r3 == b'{"ok": 3}'
    assert len(created) == 2

    with pytest.raises(LocalRegionError) as exc_info:
        serving_client.post_json_keepalive("http://127.0.0.1:8111/v1/chat/completions", b"{}", {}, timeout=5.0, max_bytes=1024)
    assert exc_info.value.code == "ORIGIN"

    # JPEG layout encoding & downscale
    img_path = Path(REPO_ROOT / "services" / "rag")  # not written; use tempfile
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        png = Path(td) / "big.png"
        Image.new("RGB", (600, 600), "white").save(png)
        det = RemoteLayoutDetector("http://127.0.0.1:8112", max_pixels=90_000)
        b64, sx, sy, mime = det._encode_image(png)
        assert mime == "image/jpeg"
        assert sx > 1.0 and sy > 1.0
        assert base64.b64decode(b64)[:2] == b"\xff\xd8"

        captured: dict = {}

        def fake_run(self, *_a, **_kw):
            captured["cpu_workers"] = self.config.execution.cpu_workers
            captured["page_batch_size"] = self.config.execution.page_batch_size
            return {"ok": True}

        monkeypatch.setattr(AdaptiveHybridOrchestrator, "run", fake_run)
        ingest_file(png, Path(td) / "out", workers=6, page_batch_size=12)
        assert captured == {"cpu_workers": 6, "page_batch_size": 12}


def test_post_json_keepalive_retries_connection_aborted_on_reused_socket(monkeypatch):
    import http.client
    from idp.serving import client as serving_client

    serving_client._THREAD_LOCAL_CONNS.conns = {}
    created: list[object] = []
    outcomes = [
        ("ok", b'{"ok": 1}'),
        ("aborted", b""),
        ("ok", b'{"ok": 2}'),
    ]

    class _Resp:
        def __init__(self, body: bytes) -> None:
            self.status = 200
            self.reason = "OK"
            self.headers = {"Connection": "keep-alive"}
            self._body = body

        def read(self, _n: int = -1) -> bytes:
            return self._body

    class _Conn:
        def __init__(self, host: str, port: int, timeout: float = 10.0) -> None:
            self.sock = None
            self.timeout = timeout
            self._body = b""
            created.append(self)

        def request(self, _method: str, _path: str, body: bytes = b"", headers: dict | None = None) -> None:
            kind, payload = outcomes.pop(0)
            if kind == "aborted":
                raise ConnectionAbortedError(10053, "WinError 10053 connection aborted")
            self._body = payload

        def getresponse(self) -> _Resp:
            return _Resp(self._body)

        def close(self) -> None:
            pass

    monkeypatch.setattr(serving_client.http.client, "HTTPConnection", _Conn)
    r1 = serving_client.post_json_keepalive("http://127.0.0.1:8111/v1/chat/completions", b"{}", {}, timeout=5.0, max_bytes=1024)
    r2 = serving_client.post_json_keepalive("http://127.0.0.1:8111/v1/chat/completions", b"{}", {}, timeout=5.0, max_bytes=1024)
    assert r1 == b'{"ok": 1}'
    assert r2 == b'{"ok": 2}'
    assert len(created) == 2


def test_escalate_native_page_merges_formula_cluster_and_clears_stale_encoding_flag(tmp_path):
    from idp.config import ExecutionConfig, ParseConfig, RenderConfig, RouterConfig
    from idp.pipeline.native_escalation import escalate_native_page, vlm_read_native_blocks
    from idp.pipeline.region_router import RegionRouter

    pdf_path = tmp_path / "math.pdf"
    doc = fitz.open()
    page = doc.new_page(width=400, height=300)
    page.insert_text((100, 100), "x(t) = cos(sqrt(k/m) t)")
    doc.save(pdf_path)
    doc.close()

    cache = PageRenderCache(pdf_path, tmp_path / "render", RenderConfig(base_dpi=150))
    try:
        scheduler = AdaptiveScheduler()
        b1 = {
            "block_id": "p0001_b001",
            "block_type": "Text",
            "bbox": [95.0, 88.0, 130.0, 104.0],
            "text": "x(t)=",
            "source": "pymupdf",
            "review_flags": [
                {"code": "FORMULA_TEXT_LAYER_FRAGMENT", "severity": "warning"},
                {"code": "TEXT_ENCODING_REVIEW", "severity": "warning"},
            ],
        }
        b2 = {
            "block_id": "p0001_b002",
            "block_type": "Text",
            "bbox": [132.0, 88.0, 175.0, 104.0],
            "text": "cos(t)",
            "source": "pymupdf",
            "review_flags": [{"code": "FORMULA_TEXT_LAYER_FRAGMENT", "severity": "warning"}],
        }
        prose = {
            "block_id": "p0001_b003",
            "block_type": "Text",
            "bbox": [40.0, 130.0, 360.0, 150.0],
            "text": "Đây là nghiệm tổng quát của phương trình vi phân đã cho.",
            "source": "pymupdf",
            "review_flags": [],
        }
        page_dict = {"page_id": 1, "page_size": [400, 300], "blocks": [b1, b2, prose], "review": []}
        tasks = RegionRouter(RouterConfig()).route_native_page_regions(page_dict, has_vlm=True)

        calls = []

        class _ClusterVLReader:
            def __call__(self, image, kind):
                calls.append((kind, image.size))
                return [("x(t)=\\cos(t)", 0.94, [])]

        cfg = ParseConfig(render=RenderConfig(base_dpi=150), router=RouterConfig(), execution=ExecutionConfig())
        escalate_native_page(
            page_dict,
            tasks,
            tmp_path / "out",
            tmp_path / "out" / "assets",
            lang="vie",
            profile_name="math_vi",
            render_cache=cache,
            scheduler=scheduler,
            telemetry={},
            config=cfg,
            vl_reader=_ClusterVLReader(),
            dual_reader=None,
            inc_ocr_calls=lambda *_a: None,
            execute_ruled_table_fn=lambda *_a, **_kw: None,
        )
        assert len(calls) == 1
        assert [b["block_id"] for b in page_dict["blocks"]] == ["p0001_b001", "p0001_b003"]
        merged = page_dict["blocks"][0]
        assert merged["block_type"] == "Equation"
        assert merged["merged_block_ids"] == ["p0001_b001", "p0001_b002"]
        assert merged["bbox"] == [95.0, 88.0, 175.0, 104.0]
        assert not any(
            f["code"] in {"TEXT_ENCODING_REVIEW", "FORMULA_TEXT_LAYER_FRAGMENT"}
            for f in merged["review_flags"]
        )

        # Retain TEXT_ENCODING_REVIEW if the transcribed Equation still has encoding issues.
        dirty = {
            "block_id": "p0001_b099",
            "block_type": "Equation",
            "bbox": [95.0, 88.0, 175.0, 104.0],
            "text": "x\x01",
            "source": "pymupdf",
            "review_flags": [{"code": "TEXT_ENCODING_REVIEW", "severity": "warning"}],
        }
        vlm_read_native_blocks(
            {"page_id": 1, "page_size": [400, 300], "blocks": [dirty], "review": []},
            [dirty],
            RegionAction.VLM_FORMULA,
            tmp_path / "out2",
            cache,
            scheduler,
            "math_vi",
            vl_reader=lambda _img, _k: [("x\x01=1", 0.9, [])],
            region_timeout_seconds=10.0,
        )
        assert any(f["code"] == "TEXT_ENCODING_REVIEW" for f in dirty["review_flags"])
    finally:
        cache.close()


def test_recovery_empty_ocr_keeps_nonempty_block_out_of_empty_block_and_escalates_encoding(tmp_path, monkeypatch):
    from idp.config import ExecutionConfig, ParseConfig, RenderConfig, RouterConfig
    from idp.evidence import recovery
    from idp.pipeline.native_escalation import escalate_native_page
    from idp.pipeline.region_router import RegionRouter

    pdf_path = tmp_path / "rec.pdf"
    doc = fitz.open()
    page = doc.new_page(width=400, height=300)
    page.insert_text((40, 80), "Phuong trinh co nghiem")
    doc.save(pdf_path)
    doc.close()

    # 1) recover_bad_native_blocks returning empty OCR on non-empty text sets TEXT_OCR_RECOVERY_FAILED, not EMPTY_BLOCK.
    monkeypatch.setattr(recovery, "choose_ocr_language", lambda _l: ("vie", []))
    monkeypatch.setattr(recovery, "ocr_crop_with_orientation", lambda *_a, **_kw: ("", 0.0, 0))
    blk_nonempty = {
        "block_id": "p0001_b001",
        "block_type": "Text",
        "bbox": [35.0, 65.0, 220.0, 95.0],
        "text": "\x01 cos x",
        "source": "pymupdf",
        "review_flags": [{"code": "TEXT_ENCODING_REVIEW", "severity": "warning"}],
    }
    blk_empty = {
        "block_id": "p0001_b002",
        "block_type": "Text",
        "bbox": [35.0, 110.0, 220.0, 140.0],
        "text": "",
        "source": "pymupdf",
        "review_flags": [],
    }
    p_dict = {"page_id": 1, "page_size": [400, 300], "blocks": [blk_nonempty, blk_empty], "review": []}
    img_path = tmp_path / "p1.png"
    Image.new("RGB", (400, 300), "white").save(img_path)
    recovery.recover_bad_native_blocks(
        p_dict, img_path, profile="general", language="vie", work=tmp_path / "rec_work", bad_blocks=[blk_nonempty, blk_empty]
    )
    codes_nonempty = {f["code"] for f in blk_nonempty["review_flags"]}
    codes_empty = {f["code"] for f in blk_empty["review_flags"]}
    assert "TEXT_OCR_RECOVERY_FAILED" in codes_nonempty and "EMPTY_BLOCK" not in codes_nonempty
    assert "EMPTY_BLOCK" in codes_empty

    # 2) escalate_native_page escalates still_bad blocks with encoding_issues to VLM_TEXT and clears failure flags.
    cache = PageRenderCache(pdf_path, tmp_path / "render", RenderConfig(base_dpi=150))
    try:
        scheduler = AdaptiveScheduler()
        bad_blk = {
            "block_id": "p0001_b010",
            "block_type": "Text",
            "bbox": [35.0, 65.0, 220.0, 95.0],
            "text": "\x01 Phương trình",
            "source": "pymupdf",
            "review_flags": [{"code": "TEXT_ENCODING_REVIEW", "severity": "warning"}],
        }
        esc_page = {"page_id": 1, "page_size": [400, 300], "blocks": [bad_blk], "review": []}
        tasks = RegionRouter(RouterConfig()).route_native_page_regions(esc_page, has_vlm=True)
        cfg = ParseConfig(render=RenderConfig(base_dpi=150), router=RouterConfig(), execution=ExecutionConfig())
        escalate_native_page(
            esc_page,
            tasks,
            tmp_path / "esc_out",
            tmp_path / "esc_out" / "assets",
            lang="vie",
            profile_name="general",
            render_cache=cache,
            scheduler=scheduler,
            telemetry={},
            config=cfg,
            vl_reader=lambda _img, _kind: [("Phương trình đúng", 0.96, [])],
            dual_reader=None,
            inc_ocr_calls=lambda *_a: None,
            execute_ruled_table_fn=lambda *_a, **_kw: None,
        )
        assert bad_blk["text"] == "Phương trình đúng"
        assert not any(
            f["code"] in {"TEXT_ENCODING_REVIEW", "TEXT_OCR_RECOVERY_FAILED", "EMPTY_BLOCK"}
            for f in bad_blk["review_flags"]
        )
    finally:
        cache.close()


# ---------------------------------------------------------------------------
# 10. Workstream 4 IDP pipeline audit fixes
# ---------------------------------------------------------------------------


def test_zip_bomb_and_corrupt_utf16_validation(tmp_path):
    import zipfile
    from idp.input.validation import InputLimits, validate_input

    # 1) Too many members (> 10_000)
    many_docx = tmp_path / "many.docx"
    with zipfile.ZipFile(many_docx, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("word/document.xml", "<w:document/>")
        for idx in range(10_001):
            zf.writestr(f"d/{idx}.txt", "")
    with pytest.raises(InputError) as exc_many:
        validate_input(many_docx)
    assert exc_many.value.code == "FILE_TOO_LARGE"

    # 2) Compression ratio bomb (> 10 MiB uncompressed and > 100x compressed)
    ratio_docx = tmp_path / "ratio.docx"
    with zipfile.ZipFile(ratio_docx, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", "<w:document/>")
        zf.writestr("word/blob.xml", b"0" * (12 * 1024 * 1024))
    with pytest.raises(InputError) as exc_ratio:
        validate_input(ratio_docx)
    assert exc_ratio.value.code == "FILE_TOO_LARGE"

    # 3) Total uncompressed size exceeds min(limits.max_bytes * 20, 512 MiB)
    cap_docx = tmp_path / "cap.docx"
    with zipfile.ZipFile(cap_docx, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", "<w:document/>")
        zf.writestr("word/pad.txt", b"x" * (2 * 1024 * 1024))
    with pytest.raises(InputError) as exc_cap:
        validate_input(cap_docx, limits=InputLimits(max_bytes=50_000))
    assert exc_cap.value.code == "FILE_TOO_LARGE"

    # 4) Corrupt UTF-16 fails cleanly with CORRUPT_FILE instead of UnicodeDecodeError
    bad_utf16 = tmp_path / "bad_utf16.txt"
    bad_utf16.write_bytes(b"\xff\xfea")
    with pytest.raises(InputError) as exc_u16:
        validate_input(bad_utf16)
    assert exc_u16.value.code == "CORRUPT_FILE"


def test_normalize_latex_preserves_arrows_and_strips_left_right_dot():
    from idp.processing.formula import normalize_latex

    assert normalize_latex(r"\left\{ x = 1 \right.") == r"\{ x = 1"
    assert normalize_latex(r"\leftarrow \rightarrow \leftrightarrow") == r"\leftarrow \rightarrow \leftrightarrow"
    assert normalize_latex(r"\left( \frac{1}{2} \right)") == r"( \frac{1}{2} )"
    assert normalize_latex(r"a \\ left") == r"a \\ left"


def test_eml_html_markdown_csv_fixes(tmp_path):
    # 1) .eml works with fresh email.parser import and None payload guard
    eml_path = tmp_path / "msg.eml"
    eml_path.write_text(
        "Subject: Bai tap\nFrom: a@example.com\nTo: b@example.com\n"
        "Content-Type: text/plain; charset=\"utf-8\"\n\n"
        "Noi dung thu.\n",
        encoding="utf-8",
    )
    eml_pages = email_pages(eml_path, tmp_path / "assets", "general")
    assert any("Noi dung thu." in b["text"] for b in eml_pages[0]["blocks"])

    bad_part_eml = tmp_path / "multipart.eml"
    bad_part_eml.write_text(
        "Subject: Multi\nMIME-Version: 1.0\nContent-Type: multipart/mixed; boundary=\"B\"\n\n"
        "--B\nContent-Type: text/plain; charset=\"unknown-x\"\nContent-Transfer-Encoding: base64\n\n"
        "not-base64\n"
        "--B\nContent-Type: text/plain; charset=\"utf-8\"\n\nFallback body\n--B--\n",
        encoding="utf-8",
    )
    mp_pages = email_pages(bad_part_eml, tmp_path / "assets", "general")
    assert any("Fallback body" in b["text"] or "not-base64" in b["text"] for b in mp_pages[0]["blocks"])

    # 2) HTML: matched endtags, loose text flushed before </table>, empty heading skipped
    html_path = tmp_path / "sample.html"
    html_path.write_text(
        "<html><body>"
        "<h1>Muc 1</h1>"
        "<h2>   </h2>"
        "<ul><li><p>Item nested</p></li></ul>"
        "Text before table"
        "<table><tr><td>A</td><td>B</td></tr></table>"
        "</body></html>",
        encoding="utf-8",
    )
    h_blocks = html_pages(html_path, tmp_path / "assets", "general")[0]["blocks"]
    assert [b["block_type"] for b in h_blocks] == ["SectionHeader", "Text", "Text", "Table"]
    assert h_blocks[1]["text"] == "Item nested"
    assert h_blocks[1]["section_path"] == ["Muc 1"]
    assert h_blocks[2]["text"] == "Text before table"
    assert h_blocks[3]["section_path"] == ["Muc 1"]

    # 3) Markdown: trailing text after inline ![alt](src), section_path + newlines on fenced code
    md_path = tmp_path / "sample.md"
    md_path.write_text(
        "# Sec A\n\n"
        "```python\n"
        "x = 1\n"
        "y = 2\n"
        "```\n\n"
        "![fig](missing.png) Trailing explanation here.\n",
        encoding="utf-8",
    )
    m_blocks = md_pages(md_path, tmp_path / "assets", "general")[0]["blocks"]
    assert m_blocks[1]["text"] == "x = 1\ny = 2"
    assert m_blocks[1]["section_path"] == ["Sec A"]
    assert m_blocks[2]["block_type"] == "Picture"
    assert m_blocks[3]["block_type"] == "Text"
    assert "Trailing explanation here." in m_blocks[3]["text"]

    # 4) CSV: 2000 rows is not truncated; 2001 rows caps at 2000 and flags TABLE_TRUNCATED
    csv_2000 = tmp_path / "ok.csv"
    csv_2000.write_text("\n".join(f"r{i},v{i}" for i in range(2000)), encoding="utf-8")
    b_ok = csv_pages(csv_2000, tmp_path / "assets", "general")[0]["blocks"][0]
    assert b_ok["review_flags"] == []
    assert b_ok["table_html"].count("<tr>") == 2000

    csv_2001 = tmp_path / "trunc.csv"
    csv_2001.write_text("\n".join(f"r{i},v{i}" for i in range(2001)), encoding="utf-8")
    b_trunc = csv_pages(csv_2001, tmp_path / "assets", "general")[0]["blocks"][0]
    assert b_trunc["table_html"].count("<tr>") == 2000
    assert any(f["code"] == "TABLE_TRUNCATED" and f["reason"] == "row limit 2000" for f in b_trunc["review_flags"])


def test_docx_pandoc3_figure_underline_and_span(tmp_path):
    from idp.backends.native.docx import ast_to_blocks

    assets = tmp_path / "assets"
    (assets / "media").mkdir(parents=True)
    img = assets / "media" / "fig1.png"
    img.write_bytes(b"png")

    ast_blocks = [
        {
            "t": "Para",
            "c": [
                {"t": "Underline", "c": [{"t": "Str", "c": "Gach"}]},
                {"t": "Space"},
                {"t": "Span", "c": [["", [], []], [{"t": "Str", "c": "chu"}]]},
            ],
        },
        {
            "t": "Figure",
            "c": [
                ["fig1", [], []],
                [None, [{"t": "Plain", "c": [{"t": "Str", "c": "Hinh 1"}]}]],
                [
                    {
                        "t": "Para",
                        "c": [
                            {"t": "Image", "c": [["", [], []], [{"t": "Str", "c": "alt"}], ["media/fig1.png", ""]]}
                        ],
                    }
                ],
            ],
        },
    ]
    blocks = ast_to_blocks(ast_blocks, assets)
    assert blocks[0]["text"] == "Gach chu"
    assert blocks[0]["markdown"] == "Gach chu"
    assert blocks[1]["block_type"] == "Picture"
    assert blocks[1]["text"] == "Hinh 1"
    assert blocks[1]["asset_paths"] == [str(img.resolve())]


def test_xlsx_and_pptx_structural_gate(tmp_path, monkeypatch):
    import sys
    import types
    import openpyxl

    # 1) XLSX: blank-only sheet emits SHEET_EMPTY; >100 cols emits column limit 100
    wb = openpyxl.Workbook()
    ws_blank = wb.active
    ws_blank.title = "EmptySheet"
    ws_blank.append([None, "", "   "])
    ws_wide = wb.create_sheet("WideSheet")
    ws_wide.append([f"H{i}" for i in range(105)])
    ws_wide.append([str(i) for i in range(105)])
    xlsx_path = tmp_path / "book.xlsx"
    wb.save(xlsx_path)
    wb.close()

    x_pages = xlsx_pages(xlsx_path, tmp_path / "assets", "general")
    assert x_pages[0]["blocks"][1]["review_flags"][0]["code"] == "SHEET_EMPTY"
    wide_tbl = x_pages[1]["blocks"][1]
    assert wide_tbl["review_flags"] == [{"code": "TABLE_TRUNCATED", "severity": "warning", "reason": "column limit 100"}]
    x_doc = canonical_contract.normalize_canonical({
        "schema_version": "idp-canonical-1",
        "source_sha256": "f" * 64,
        "pages": [
            {
                "page_id": p["page_id"],
                "page_size": p["page_size"],
                "status": "ok",
                "blocks": [
                    {**b, "type": b["block_type"], "source": "openpyxl"}
                    for b in p["blocks"]
                ],
            }
            for p in x_pages
        ],
    })
    assert audit_canonical(x_doc, trusted_parsers={"openpyxl"})["checks"]["no_unflagged_empty_blocks"]["pass"] is True

    # 2) PPTX: GROUP flatten/inherit, bbox clamping, zero-area skip, SLIDE_EMPTY valid bbox
    class _ShapeType:
        GROUP = 6
        PICTURE = 13
        TEXT_BOX = 17

    class _Shape:
        def __init__(self, *, shape_type=_ShapeType.TEXT_BOX, left=0, top=0, width=100, height=50, text="", shapes=None):
            self.shape_type = shape_type
            self.left = left
            self.top = top
            self.width = width
            self.height = height
            self.name = "shape"
            self.shapes = shapes or []
            self.has_text_frame = bool(text)
            self.text_frame = types.SimpleNamespace(paragraphs=[types.SimpleNamespace(text=text)]) if text else None
            self.has_table = False
            self.has_chart = False

    class _ShapesList(list):
        title = None

    slide1 = types.SimpleNamespace(shapes=_ShapesList([
        _Shape(
            shape_type=_ShapeType.GROUP,
            left=10,
            top=20,
            width=300,
            height=150,
            shapes=[
                _Shape(left=None, top=None, width=None, height=None, text="Inherited group text"),
                _Shape(left=-50, top=10, width=500, height=80, text="Clamped box"),
                _Shape(left=50, top=50, width=0, height=40, text="Zero area skipped"),
            ],
        ),
    ]))
    slide2 = types.SimpleNamespace(shapes=_ShapesList([]))
    fake_pres = types.SimpleNamespace(slide_width=400, slide_height=300, slides=[slide1, slide2])

    fake_pptx = types.ModuleType("pptx")
    fake_pptx.Presentation = lambda _path: fake_pres
    fake_enum = types.ModuleType("pptx.enum")
    fake_shapes = types.ModuleType("pptx.enum.shapes")
    fake_shapes.MSO_SHAPE_TYPE = _ShapeType
    monkeypatch.setitem(sys.modules, "pptx", fake_pptx)
    monkeypatch.setitem(sys.modules, "pptx.enum", fake_enum)
    monkeypatch.setitem(sys.modules, "pptx.enum.shapes", fake_shapes)

    p_pages = pptx_pages(tmp_path / "deck.pptx", tmp_path / "assets", "general")
    assert [b["text"] for b in p_pages[0]["blocks"]] == ["Inherited group text", "Clamped box"]
    assert p_pages[0]["blocks"][0]["bbox"] == [10.0, 20.0, 310.0, 170.0]
    assert p_pages[0]["blocks"][1]["bbox"] == [0.0, 10.0, 400.0, 90.0]
    assert p_pages[1]["blocks"][0]["bbox"] == [0.0, 0.0, 400.0, 300.0]
    p_doc = canonical_contract.normalize_canonical({
        "schema_version": "idp-canonical-1",
        "source_sha256": "e" * 64,
        "pages": [
            {
                "page_id": p["page_id"],
                "page_size": p["page_size"],
                "status": "ok",
                "blocks": [{**b, "type": b["block_type"], "source": "python-pptx"} for b in p["blocks"]],
            }
            for p in p_pages
        ],
    })
    p_audit = audit_canonical(p_doc, trusted_parsers={"python-pptx"})
    assert p_audit["checks"]["blocks_valid"]["pass"] is True
    assert p_audit["checks"]["no_unflagged_empty_blocks"]["pass"] is True


def test_line_confidence_flags_low_prob_unconfirmed_math_operator():
    from idp.evidence.cross_read import line_confidence

    tokens = [("x", 0.99, []), (" + ", 0.12, []), ("5", 0.99, []), (" = ", 0.99, []), ("0", 0.99, [])]
    assert line_confidence(tokens, "Text", "x - 5 = 0", {"x", "5", "0"}) == 0.12
    assert line_confidence(tokens, "Equation", "x - 5 = 0", {"x", "5", "0"}) == 0.12
    assert line_confidence(tokens, "Text", "x + 5 = 0", {"x", "5", "0"}) == 1.0


def test_pdfplumber_table_bbox_aligns_with_cropbox(tmp_path):
    from idp.backends.native.pdf import extract_pdf_native_pages

    pdf_path = tmp_path / "crop_table.pdf"
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    for y in (200, 250, 300, 350):
        page.draw_line((150, y), (450, y))
    for x in (150, 300, 450):
        page.draw_line((x, 200), (x, 350))
    page.insert_text((160, 230), "Col1")
    page.insert_text((310, 230), "Col2")
    page.insert_text((160, 280), "Val1")
    page.insert_text((310, 280), "Val2")
    page.set_cropbox(fitz.Rect(100, 120, 500, 720))
    doc.save(pdf_path)
    doc.close()

    pages = extract_pdf_native_pages(pdf_path, tmp_path / "assets", tables="on", table_engine="pdfplumber")
    tbl = next(b for b in pages[0]["blocks"] if b["block_type"] == "Table")
    assert tbl["bbox"][0] == pytest.approx(50.0, abs=2.0)
    assert tbl["bbox"][1] == pytest.approx(80.0, abs=2.0)
    assert tbl["bbox"][2] == pytest.approx(350.0, abs=2.0)
    assert tbl["bbox"][3] == pytest.approx(230.0, abs=2.0)


def test_vlm_full_mode_preserves_outside_blocks_formula_replaces_retry_restores_and_dict_str_readers(tmp_path):
    from idp.pipeline.ocr_executor import execute_ocr_region_tasks

    img_path = tmp_path / "scan.png"
    Image.new("RGB", (600, 800), "white").save(img_path)

    # 1) VLM_FORMULA removes source_block_ids in vlm_structured_ocr_tasks
    cache1 = PageRenderCache(None, tmp_path / "rc1", precomputed_images={1: img_path})
    try:
        p1 = {
            "page_id": 1,
            "page_size": [600, 800],
            "blocks": [{"block_id": "old_eq", "block_type": "Text", "bbox": [20, 20, 200, 70], "text": "x2"}],
            "review": [],
        }

        class _EqReader:
            def read_region_structured(self, _crop, _kind, timeout=10.0):
                return {"latex": "x^{2}"}

        vlm_structured_ocr_tasks(
            p1,
            [RegionTask(region_id="eq1", kind="Equation", bbox=[20, 20, 200, 70], action=RegionAction.VLM_FORMULA, source_block_ids=["old_eq"])],
            tmp_path / "o1",
            cache1,
            AdaptiveScheduler(),
            vl_reader=_EqReader(),
            region_timeout_seconds=10.0,
        )
        assert {b["block_id"] for b in p1["blocks"]} == {"p0001_eq1"}
    finally:
        cache1.close()

    # 2) vlm_mode="full" with page_regions preserves outside recovered blocks + accepts dict/str readers
    cache2 = PageRenderCache(None, tmp_path / "rc2", precomputed_images={1: img_path})
    try:
        p2 = {
            "page_id": 1,
            "page_size": [600, 800],
            "blocks": [
                {"block_id": "inside", "block_type": "Text", "bbox": [40, 40, 280, 70], "text": "old", "source": "tesseract_ocr", "review_flags": []},
                {"block_id": "recovered", "block_type": "Text", "bbox": [40, 500, 280, 540], "text": "Panel text outside layout", "source": "ocr_region_recovery", "review_flags": []},
            ],
            "review": [],
        }
        cfg = ParseConfig()
        cfg_full = ParseConfig(router=cfg.router.__class__(vlm_mode="full"))
        tasks2 = [
            RegionTask(region_id="r0", kind="Text", bbox=[40, 40, 280, 70], action=RegionAction.VLM_TEXT, source_block_ids=["inside"], line_boxes=[(40, 40, 280, 70)]),
        ]

        class _StrReader:
            identity = {"name": "str-vl"}

            def __call__(self, _img, _kind):
                return "New text from str"

        execute_ocr_region_tasks(
            p2, tasks2, tmp_path / "o2", tmp_path / "o2" / "assets",
            image_path=img_path, lang="vie", render_cache=cache2,
            scheduler=AdaptiveScheduler(), telemetry={"ocr_calls": 0},
            config=cfg_full, vl_reader=_StrReader(), inc_ocr_calls=lambda *_a: None,
        )
        ids = {b["block_id"] for b in p2["blocks"]}
        assert "recovered" in ids and "inside" not in ids
        vl_blk = next(b for b in p2["blocks"] if b["text"] == "New text from str")
        assert vl_blk["confidence"] is None
        assert any(f["code"] == "VLM_UNSCORED_REVIEW" for f in vl_blk["review_flags"])

        # Dict reader with {"tokens": ...} and {"text": ...}
        p3 = {"page_id": 1, "page_size": [600, 800], "blocks": [], "review": []}
        res = vl_reread_page(
            p3, img_path, lambda _img, _k: {"tokens": [("Dict", 0.91, []), (" tokens", 0.95, [])]},
            page_regions=[("Text", (10.0, 10.0, 200.0, 50.0), [(10.0, 10.0, 200.0, 50.0)])],
        )
        assert res["lines"] == 1
        assert p3["blocks"][0]["text"] == "Dict tokens"
        assert p3["blocks"][0]["confidence"] == 0.91
    finally:
        cache2.close()

    # 3) run_scan_page_with_retry restores original render_cache._rendered[pid] on rejected retry
    pdf_path = tmp_path / "retry_reject.pdf"
    doc = fitz.open()
    pg = doc.new_page(width=400, height=500)
    pg.insert_text((40, 100), "Base render text")
    doc.save(pdf_path)
    doc.close()

    cache3 = PageRenderCache(pdf_path, tmp_path / "rc3", RenderConfig(base_dpi=150, retry_dpi=360))
    calls = {"n": 0}

    def fake_ocr(_img_path, _work, _pid, *, lang, profile):
        calls["n"] += 1
        if calls["n"] == 1:
            return [{"text": "Good base OCR text", "confidence": 40.0, "bbox": [20, 40, 200, 60]}]
        return [{"text": "Bad", "confidence": 10.0, "bbox": [20, 40, 100, 60]}]

    try:
        cfg3 = ParseConfig(render=RenderConfig(base_dpi=150, retry_dpi=360))
        page_out = run_scan_page_with_retry(
            PageDecision(page_id=1, route=PageRoute.SCAN_FAST_OCR, level=1, render_required=True, ocr_required=True),
            profile_width=400.0, profile_height=500.0, ocr_reason=None,
            out_dir=tmp_path / "o3", assets_dir=tmp_path / "o3" / "assets",
            lang="vie", profile_name="general", render_cache=cache3,
            scheduler=AdaptiveScheduler(),
            telemetry={"ocr_calls": 0, "region_actions": {}, "vlm_skipped_early_exit": 0, "vlm_budget_skipped": 0},
            config=cfg3, detector=None, vl_reader=None, dual_reader=None,
            region_router=RegionRouter(cfg3.router), recovery_options=RecoveryOptions(),
            has_vlm=False, record_task_telemetry=lambda *_a: None,
            inc_ocr_calls=lambda tel, n=1: tel.__setitem__("ocr_calls", tel["ocr_calls"] + n),
            ocr_page_image_fn=fake_ocr, detect_panels_fn=lambda *_a: [],
        )
        assert page_out["render_provenance"]["dpi"] == 150
        assert cache3._rendered[1].dpi == 150
    finally:
        cache3.close()


def test_grid_table_reader_resize_clamping_and_rowspanned_table_html(tmp_path, monkeypatch):
    from idp.processing import table as table_mod
    from idp.backends import text_ocr

    # 1) table_html emits <tr></tr> for fully rowspanned rows so topology round-trips cleanly
    cells = [
        {"row": 0, "column": 0, "rowspan": 2, "colspan": 1, "is_header": False, "text": "A"},
        {"row": 0, "column": 1, "rowspan": 2, "colspan": 1, "is_header": False, "text": "B"},
        {"row": 2, "column": 0, "rowspan": 1, "colspan": 1, "text": "C"},
        {"row": 2, "column": 1, "rowspan": 1, "text": "D"},
    ]
    html_out = table_mod.table_html(cells)
    assert html_out.count("<tr>") == 3
    parsed = table_mod.parse_table_html(html_out)
    assert parsed["rectangular"] is True
    assert parsed["rows"] == 3 and parsed["columns"] == 2

    # 2) GridTableReader handles resize rounding at right/bottom edge without ValueError
    img_path = tmp_path / "tbl_odd.png"
    img = Image.new("RGB", (301, 203), "white")
    draw = ImageDraw.Draw(img)
    draw.rectangle((10, 10, 290, 190), outline="black", width=3)
    draw.line((150, 10, 150, 190), fill="black", width=3)
    draw.line((10, 100, 290, 100), fill="black", width=3)
    img.save(img_path)

    def fake_run_tess(image, _base, _lang, _psm, timeout=120):
        with Image.open(image) as im:
            rw, rh = im.size
        return (
            f'<span class="ocr_line" title="bbox 0 0 {rw} {rh}">'
            f'<span class="ocrx_word" title="bbox {rw - 40} {rh - 30} {rw} {rh}; x_wconf 95">End</span>'
            f"</span>"
        )

    monkeypatch.setattr(text_ocr, "run_tesseract", fake_run_tess)
    res = table_mod.GridTableReader("eng")(img_path, 10.0)
    assert res["cells"]


def test_model_pool_service_key_keepalive_evict_https_allowlist_and_vision_breaker(monkeypatch):
    import http.client
    from idp.backends import vision_ocr
    from idp.backends.layout import RemoteLayoutDetector
    from idp.serving import client as serving_client

    # 1) ModelPool isolates distinct service_key values
    pool = ModelPool()
    d1 = pool.get_remote_layout_detector("http://127.0.0.1:8112", service_key="secret-1")
    d2 = pool.get_remote_layout_detector("http://127.0.0.1:8112", service_key="secret-2")
    assert d1 is not d2
    v1 = pool.get_vision_backend("http://127.0.0.1:8111", service_key="secret-1")
    v2 = pool.get_vision_backend("http://127.0.0.1:8111", service_key="secret-2")
    assert v1 is not v2

    # 2) https allowed when allowed_hosts is configured
    det_https = RemoteLayoutDetector("https://gpu.internal:8443", allowed_hosts=("gpu.internal",))
    assert det_https.base_url == "https://gpu.internal:8443"
    vis_https = vision_ocr.PaddleVisionBackend("https://gpu.internal:8444", allowed_hosts=("gpu.internal",))
    assert vis_https.base_url == "https://gpu.internal:8444"

    # 3) post_json_keepalive evicts & closes pooled conn when len(raw) > max_bytes
    serving_client._THREAD_LOCAL_CONNS.conns = {}
    conns = []

    class _OversizedResp:
        status = 200
        reason = "OK"
        headers = {"Connection": "keep-alive"}

        def read(self, n=-1):
            return b"x" * n

    class _OversizedConn:
        def __init__(self, host, port, timeout=10.0):
            self.sock = None
            self.closed = False
            conns.append(self)

        def request(self, *_a, **_kw):
            pass

        def getresponse(self):
            return _OversizedResp()

        def close(self):
            self.closed = True

    monkeypatch.setattr(serving_client.http.client, "HTTPConnection", _OversizedConn)
    with pytest.raises(LocalRegionError) as exc_bytes:
        serving_client.post_json_keepalive("http://127.0.0.1:8111/v1/chat/completions", b"{}", {}, timeout=5.0, max_bytes=16)
    assert exc_bytes.value.code == "RESPONSE_BYTES"
    assert conns[0].closed is True
    assert serving_client._THREAD_LOCAL_CONNS.conns == {}

    # 4) _post_chat_completion does not record success on bad JSON or missing choices[0]
    breaker = ServingCircuitBreaker(failure_threshold=3, cooldown_seconds=60.0)
    breaker.record_failure("prior")
    monkeypatch.setattr(vision_ocr, "post_json_keepalive", lambda *_a, **_kw: b"not-json")
    with pytest.raises(ValueError):
        vision_ocr._post_chat_completion("http://127.0.0.1:8111", {}, timeout=5.0, circuit_breaker=breaker)
    assert breaker.state()["consecutive_failures"] == 2

    monkeypatch.setattr(vision_ocr, "post_json_keepalive", lambda *_a, **_kw: b'{"choices": []}')
    with pytest.raises(ValueError):
        vision_ocr._post_chat_completion("http://127.0.0.1:8111", {}, timeout=5.0, circuit_breaker=breaker)
    assert breaker.state()["status"] == "open"

    # 5) read_with_logprobs checks finish_reason, <unreadable>, and None/non-finite logprobs
    backend = vision_ocr.PaddleVisionBackend("http://127.0.0.1:8111")
    crop = Image.new("RGB", (40, 20), "white")

    monkeypatch.setattr(vision_ocr, "_post_chat_completion", lambda *_a, **_kw: {"choices": [{"finish_reason": "length", "logprobs": {"content": []}}]})
    with pytest.raises(LocalRegionError) as exc_inc:
        backend.read_with_logprobs(crop, "Text")
    assert exc_inc.value.code == "INCOMPLETE"

    monkeypatch.setattr(vision_ocr, "_post_chat_completion", lambda *_a, **_kw: {"choices": [{"finish_reason": "stop", "message": {"content": "<unreadable>"}, "logprobs": {"content": []}}]})
    with pytest.raises(LocalRegionError) as exc_unr:
        backend.read_with_logprobs(crop, "Text")
    assert exc_unr.value.code == "UNREADABLE"

    monkeypatch.setattr(vision_ocr, "_post_chat_completion", lambda *_a, **_kw: {"choices": [{"finish_reason": "stop", "logprobs": {"content": [{"token": "a", "logprob": None}]}}]})
    with pytest.raises(LocalRegionError) as exc_nan:
        backend.read_with_logprobs(crop, "Text")
    assert exc_nan.value.code == "INCOMPLETE"

    monkeypatch.setattr(
        vision_ocr,
        "_post_chat_completion",
        lambda *_a, **_kw: {
            "choices": [{
                "finish_reason": "stop",
                "logprobs": {
                    "content": [{
                        "token": "a",
                        "logprob": -0.05,
                        "top_logprobs": [{"token": "b", "logprob": None}, {"token": "c", "logprob": float("nan")}],
                    }]
                },
            }]
        },
    )
    toks = backend.read_with_logprobs(crop, "Text")
    assert len(toks) == 1 and toks[0][0] == "a" and toks[0][2] == []


def test_requirement_11_fixes(tmp_path):
    from idp.canonical.questions import analyze_questions
    from idp.canonical.schema import canonical_blocks
    from idp.input.validation import InputLimits
    from idp.pipeline.cache import DocumentRegistry
    from idp.pipeline.orchestrator import AdaptiveHybridOrchestrator
    from idp.pipeline.reporting import copy_cached_artifacts, finalize_and_write_outputs
    from idp.processing.figure import attach_captions
    from idp.processing.preprocess import cv2_imread, cv2_imwrite, preprocess_image
    from idp.validation.content_checks import membership_conflicts
    from idp.validation.calibration import build_confidence_meta

    # 1) schema.py calibrates dict confidence_meta when is_calibrated is False
    platt = PlattCalibrator(a=1.0, b=-0.5, calibrator_id="p-test", verified=True)
    reg = CalibrationRegistry()
    reg.register(platt, source="paddleocr_vl_gguf", score_kind="vlm_min_token_prob", profile="general")
    blk_pre = {
        "block_id": "b1",
        "block_type": "Text",
        "bbox": [10, 10, 100, 30],
        "text": "abc",
        "source": "paddleocr_vl_gguf",
        "confidence": 0.9,
        "confidence_meta": build_confidence_meta(0.9, source="paddleocr_vl_gguf", score_kind="vlm_min_token_prob"),
    }
    out_blks = canonical_blocks({"page_id": 1, "page_size": [200, 200], "blocks": [blk_pre]}, calibrator_registry=reg, profile="general")
    assert out_blks[0]["confidence_meta"]["is_calibrated"] is True
    assert out_blks[0]["confidence_meta"]["calibrator_id"] == "p-test"

    # 2) content_checks.py handles negative integers -5 and −5
    c_blocks = [
        {"block_id": "d", "text": "D = {-5; 1; 2}"},
        {"block_id": "m1", "text": "-5 ∉ D"},
        {"block_id": "m2", "text": "−5 ∉ D"},
        {"block_id": "ok", "text": "5-2 ∈ D"},
    ]
    assert membership_conflicts(c_blocks) == {"m1", "m2"}

    # 3) questions.py does not split active question on 12 cm / 5 ngày, keeps bare_question_marker
    q_blocks = [
        {"block_id": "q1", "block_type": "Text", "bbox": [10, 10, 300, 30], "text": "1. Cho chiều dài", "review_flags": []},
        {"block_id": "q1b", "block_type": "Text", "bbox": [10, 32, 300, 50], "text": "12 cm và làm trong", "review_flags": []},
        {"block_id": "q1c", "block_type": "Text", "bbox": [10, 52, 300, 70], "text": "5 ngày xong.", "review_flags": []},
        {"block_id": "a1", "block_type": "Text", "bbox": [10, 72, 300, 90], "text": "a) 60", "review_flags": []},
        {"block_id": "b1", "block_type": "Text", "bbox": [10, 92, 300, 110], "text": "b) 30", "review_flags": []},
        {"block_id": "q2", "block_type": "Text", "bbox": [10, 140, 300, 160], "text": "2 Chọn đáp án đúng:", "review_flags": []},
        {"block_id": "a2", "block_type": "Text", "bbox": [10, 162, 300, 180], "text": "a) Đúng", "review_flags": []},
        {"block_id": "b2", "block_type": "Text", "bbox": [10, 182, 300, 200], "text": "b) Sai", "review_flags": []},
    ]
    q_res = analyze_questions([{"page_id": 1, "page_size": [400, 400], "blocks": q_blocks, "review": []}])
    assert len(q_res["groups"]) == 2
    assert "12 cm" in q_res["groups"][0]["stem"] and "5 ngày" in q_res["groups"][0]["stem"]
    assert "bare_question_marker_unverified" in q_res["groups"][1]["review_reasons"]

    # 4) Unicode Windows paths with cv2_imread / cv2_imwrite / preprocess_image
    uni_dir = tmp_path / "tài_liệu_toán"
    uni_src = uni_dir / "ảnh_thử.png"
    uni_dst = uni_dir / "đầu_ra.png"
    arr = np.full((32, 32, 3), 255, dtype=np.uint8)
    assert cv2_imwrite(uni_src, arr) is True
    assert cv2_imread(uni_src) is not None
    preprocess_image(uni_src, uni_dst, {"needs_deskew": False, "low_contrast": False})
    assert uni_dst.is_file()

    # 5) DocumentRegistry closes SQLite handles cleanly
    db_path = tmp_path / "close_test.sqlite"
    db_reg = DocumentRegistry(db_path)
    db_reg.record("d1", "a.pdf", "a" * 64, "p", "1", "1", "s", "succeeded")
    moved = tmp_path / "moved.sqlite"
    db_path.replace(moved)
    assert moved.is_file()

    # 6) ingest.py dpi > 360 caps retry_dpi <= 600 without ValueError
    txt_file = tmp_path / "hello.txt"
    txt_file.write_text("Hello world for dpi test.", encoding="utf-8")
    dpi_res = ingest_file(txt_file, tmp_path / "dpi_out", dpi=450)
    assert dpi_res["ingestion_pass"] is True

    # 7) orchestrator cache skips write when page_images_by_page is given, and keys limits/recovery/calibrator
    pdf_p = tmp_path / "p.pdf"
    doc = fitz.open()
    pg = doc.new_page(width=300, height=400)
    pg.insert_text((30, 50), "Tai lieu mon Lich su Viet Nam danh cho hoc sinh pho thong nam 2026.")
    doc.save(pdf_p)
    doc.close()
    pre_img = tmp_path / "pre1.png"
    Image.new("RGB", (300, 400), "white").save(pre_img)
    cache_db = tmp_path / "orch_cache.sqlite"
    r_pre = ingest_file(pdf_p, tmp_path / "o_pre", registry_path=cache_db, page_images_by_page={1: pre_img})
    assert r_pre.get("cache_hit") is not True
    r_after = ingest_file(pdf_p, tmp_path / "o_after", registry_path=cache_db)
    assert r_after.get("cache_hit") is not True
    r_hit = ingest_file(pdf_p, tmp_path / "o_hit", registry_path=cache_db)
    assert r_hit.get("cache_hit") is True
    o_a = AdaptiveHybridOrchestrator(limits=InputLimits(max_chars=1000))
    o_b = AdaptiveHybridOrchestrator(limits=InputLimits(max_chars=2000), calibrator_registry=reg)
    assert o_a._cache_identity() != o_b._cache_identity()

    # 8) reporting.py: copy_cached_artifacts path rewrite, root markdown assets/, collect_review holds, ListGroup upgrade
    src_out = tmp_path / "src_out"
    dst_out = tmp_path / "dst_out"
    fig_asset = src_out / "assets" / "fig.png"
    fig_asset.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (20, 20), "white").save(fig_asset)
    rep_pages = [
        {
            "page_id": 1,
            "page_size": [300, 400],
            "blocks": [
                {
                    "block_id": "p0001_b001",
                    "block_type": "Picture",
                    "bbox": [10, 10, 100, 100],
                    "text": "",
                    "markdown": "![](../assets/fig.png)",
                    "asset_paths": [str(fig_asset)],
                    "block_crop_path": str(fig_asset),
                    "source": "pymupdf",
                    "review_flags": [],
                },
                {
                    "block_id": "p0001_b002",
                    "block_type": "Text",
                    "bbox": [10, 120, 200, 150],
                    "text": "D = {1; 2}",
                    "markdown": "D = {1; 2}",
                    "source": "pymupdf",
                    "review_flags": [],
                },
                {
                    "block_id": "p0001_b003",
                    "block_type": "Text",
                    "bbox": [10, 160, 200, 190],
                    "text": "1 ∉ D",
                    "markdown": "1 ∉ D",
                    "source": "pymupdf",
                    "review_flags": [],
                },
            ],
            "review": [],
        }
    ]
    from idp.backends.native.pdf import markdown_for_page
    finalize_and_write_outputs(
        pages=rep_pages, source=pdf_p, out=src_out, source_sha256="c" * 64,
        file_kind="pdf", source_type="pdf_text", resolved_profile=GENERAL, ocr_lang=None,
        page_decisions=[], page_manifest=[], content_loss={}, telemetry={
            "page_routes": {}, "region_actions": {}, "render_count": 0, "rerender_count": 0,
            "ocr_calls": 0, "vlm_calls": 0, "vlm_skipped_early_exit": 0, "vlm_budget_skipped": 0,
        },
        trusted_parsers={"pymupdf"}, source_acl=None, source_metadata=None,
        max_chars=1_000_000, elapsed=0.01, markdown_for_page_fn=markdown_for_page,
    )
    assert "![](assets/fig.png)" in (src_out / "markdown.md").read_text(encoding="utf-8")
    rq_lines = [json.loads(line) for line in (src_out / "review_queue.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    assert any(item["code"] == "MATH_SET_MEMBERSHIP_CONFLICT" and item["block_id"] == "p0001_b003" for item in rq_lines)

    copy_cached_artifacts(src_out / "canonical.json", dst_out)
    copied_can = json.loads((dst_out / "canonical.json").read_text(encoding="utf-8"))
    assert copied_can["pages"][0]["blocks"][0]["asset_paths"] == [str(dst_out.resolve() / "assets" / "fig.png")]

    lg_pages = [
        {
            "page_id": 1,
            "profile": "general",
            "blocks": [
                {
                    "block_id": "lg1",
                    "block_type": "ListGroup",
                    "text": "Vi dụ chứng minh định lý phương trình đa thức tập hợp 3/4",
                    "markdown": "- Vi dụ chứng minh định lý phương trình đa thức tập hợp 3/4",
                }
            ],
        }
    ]
    maybe_upgrade_auto_profile(lg_pages, requested_profile="auto", current_profile=GENERAL)
    assert lg_pages[0]["blocks"][0]["markdown"].startswith("- Ví dụ ")

    # 9) PageRenderCache downscales crop BEFORE saving and closes fitz docs on close()
    rc = PageRenderCache(pdf_p, tmp_path / "rc_crop", RenderConfig(base_dpi=150, max_crop_pixels=10_000))
    crop_out = tmp_path / "saved_crop.png"
    crop_img, _ = rc.crop_region(1, [0, 0, 300, 400], [300, 400], max_pixels=10_000, save_path=crop_out)
    with Image.open(crop_out) as saved_im:
        assert saved_im.size == crop_img.size
        assert saved_im.width * saved_im.height <= 10_500
    rc.close()
    assert rc._docs_by_thread == {}
    assert getattr(rc._local, "doc", None) is None

    # 10) attach_captions preserves existing non-empty caption
    fig_blk = {"block_id": "f1", "block_type": "Picture", "order": 0, "bbox": [10, 10, 100, 100], "caption": "Hình T.1a"}
    attach_captions([fig_blk])
    assert fig_blk["caption"] == "Hình T.1a"


def test_idp_claude_review_fixes(tmp_path, monkeypatch):
    # 1) HTML omitted end tags, EOF flush, and nested tables
    from idp.backends.native.text_formats import _md_plain, html_pages

    html_file = tmp_path / "omitted.html"
    html_file.write_text(
        "<ul><li>Mục 1<li>Mục 2</ul>"
        "<table><tr><td>Ngoài<tr><td>Tiếp<table><tr><td>Trong</table></td><td>Phải</td></table>"
        "<p>Đoạn mở<p>Đoạn cuối",
        encoding="utf-8",
    )
    pages = html_pages(html_file, tmp_path / "assets", "general")
    texts = [b["text"] for b in pages[0]["blocks"]]
    assert any("Mục 1" in t for t in texts) and any("Mục 2" in t for t in texts)
    assert any("Đoạn mở" in t for t in texts) and any("Đoạn cuối" in t for t in texts)
    tables = [b for b in pages[0]["blocks"] if b["block_type"] == "Table"]
    assert any("Trong" in b["text"] for b in tables)
    assert any("Ngoài" in b["text"] and "Tiếp" in b["text"] and "Phải" in b["text"] for b in tables)

    # 2) Markdown plain preserves in-word underscores while stripping formatting markers
    assert _md_plain("**bold** and `my_var` + x_1 *italic*") == "bold and my_var + x_1 italic"

    # 3) normalize_latex preserves \\ before punctuation while stripping \, thin space
    from idp.processing.formula import normalize_latex

    assert normalize_latex(r"a \\, b") == r"a \\, b"
    assert normalize_latex(r"a \, b") == "a b"

    # 4) UTF-16 validation survives surrogate pair split at 65,536-byte boundary
    from idp.input.validation import _validate_text

    utf16_p = tmp_path / "surrogate.txt"
    prefix_bytes = ("A" * 32766).encode("utf-16-le")
    surrogate_bytes = "😀".encode("utf-16-le")
    utf16_p.write_bytes(b"\xff\xfe" + prefix_bytes + surrogate_bytes)
    _validate_text(utf16_p)

    # 5) Layout client records circuit-breaker failure on malformed JSON
    import urllib.request
    from PIL import Image
    from idp.backends.layout import RemoteLayoutDetector
    from idp.serving.client import ServingCircuitBreaker

    detector = RemoteLayoutDetector(
        "http://127.0.0.1:18080",
        circuit_breaker=ServingCircuitBreaker(failure_threshold=1),
    )
    img_p = tmp_path / "p.png"
    Image.new("RGB", (60, 60), "white").save(img_p)

    class BadJsonResp:
        def __enter__(self):
            return self
        def __exit__(self, *_a):
            return False
        def read(self, _n=-1):
            return b"not-json"

    class DummyOpener:
        def open(self, *_a, **_kw):
            return BadJsonResp()

    orig_builder = urllib.request.build_opener
    urllib.request.build_opener = lambda *_a: DummyOpener()
    try:
        detector._opener = lambda: DummyOpener()
        with pytest.raises(ValueError):
            detector(img_p)
    finally:
        urllib.request.build_opener = orig_builder
    assert not detector._circuit_breaker.allow_request()
    assert detector.serving_metrics()["total_failures"] == 1

    # 6) PPTX slide title detection compares shape_id rather than wrapper identity
    import sys
    import types
    from idp.backends.native.spreadsheets_slides import pptx_pages

    class _ShapeType:
        GROUP = 6
        PICTURE = 13
        TEXT_BOX = 17

    def _make_title_wrapper():
        return types.SimpleNamespace(
            shape_id=7,
            shape_type=_ShapeType.TEXT_BOX,
            left=10,
            top=10,
            width=300,
            height=50,
            name="Title",
            shapes=[],
            has_text_frame=True,
            text="Tiêu đề chính",
            text_frame=types.SimpleNamespace(paragraphs=[types.SimpleNamespace(text="Tiêu đề chính")]),
            has_table=False,
            has_chart=False,
        )

    iter_title = _make_title_wrapper()
    title_prop = _make_title_wrapper()
    assert iter_title is not title_prop

    class _ShapesWithTitle(list):
        title = title_prop

    slide_with_title = types.SimpleNamespace(shapes=_ShapesWithTitle([iter_title]))
    fake_pres = types.SimpleNamespace(slide_width=400, slide_height=300, slides=[slide_with_title])
    fake_pptx = types.ModuleType("pptx")
    fake_pptx.Presentation = lambda _path: fake_pres
    fake_enum = types.ModuleType("pptx.enum")
    fake_shapes = types.ModuleType("pptx.enum.shapes")
    fake_shapes.MSO_SHAPE_TYPE = _ShapeType
    monkeypatch.setitem(sys.modules, "pptx", fake_pptx)
    monkeypatch.setitem(sys.modules, "pptx.enum", fake_enum)
    monkeypatch.setitem(sys.modules, "pptx.enum.shapes", fake_shapes)

    sl_pages = pptx_pages(tmp_path / "title.pptx", tmp_path / "pptx_assets", "general")
    assert any(b["block_type"] == "SectionHeader" and "Tiêu đề chính" in b["text"] for b in sl_pages[0]["blocks"])
