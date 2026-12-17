"""Unit tests for read-path Quiz figure resolution on offset-only indexed chunks."""

from __future__ import annotations

import asyncio
from uuid import uuid4

import httpx
from rag.generation.tasks.quiz.blueprint import parse_quiz_spec
from rag.indexing.canonical_text import canonical_to_markdown

from app.config import Settings
from app.integrations.document_client import ActiveGrant, GrantSnapshot
from app.modules.quiz import service as quiz_service
from app.modules.tutor.canonical_fallback import (
    ensure_page_figures,
    figure_index_from_artifact,
)
from app.runtime.rag_runtime import RagRuntime


def _sample_artifact(doc_id, version_id, *, with_figure: bool = True):
    p1_text = "Định luật Ôm: cường độ dòng điện tỉ lệ thuận với hiệu điện thế U và tỉ lệ nghịch với điện trở R."
    p2_text = "Mạch nối tiếp có cùng cường độ dòng điện chạy qua mọi điện trở và điện áp tổng bằng tổng các điện áp."
    p2_blocks = [
        {"block_id": "p2-t1", "type": "Text", "text": p2_text, "bbox": [10, 10, 200, 40]},
    ]
    if with_figure:
        p2_blocks.append(
            {
                "block_id": "p2-f1",
                "type": "Picture",
                "bbox": [20, 60, 240, 260],
                "caption": "Hình 2.1. Mạch nối tiếp",
                "description": "Sơ đồ hai điện trở R1 và R2 mắc nối tiếp.",
                "image_bytes": b"secret-never-forwarded",
                "base64": "AAAA",
                "url": "https://internal-s3/private",
            }
        )
    return {
        "document_id": str(doc_id),
        "document_version_id": str(version_id),
        "pages": [
            {
                "page": 1,
                "title": "Bài 1",
                "blocks": [
                    {"block_id": "p1-t1", "type": "Text", "text": p1_text, "bbox": [10, 10, 200, 40]},
                ],
            },
            {
                "page": 2,
                "title": "Bài 2",
                "blocks": p2_blocks,
            },
        ],
    }


def test_figure_index_from_artifact_skips_figureless_and_keeps_ref_only():
    doc_id, version_id = uuid4(), uuid4()
    grant = ActiveGrant(document_id=doc_id, document_version_id=version_id, source_id=str(version_id))

    empty_art = _sample_artifact(doc_id, version_id, with_figure=False)
    assert figure_index_from_artifact(grant, empty_art) == {}

    full_art = _sample_artifact(doc_id, version_id, with_figure=True)
    idx = figure_index_from_artifact(grant, full_art)
    assert set(idx) == {"by_page", "page_ranges"}
    assert 2 in idx["by_page"]
    assert 1 not in idx["by_page"]
    fig_ref = idx["by_page"][2][0]
    assert fig_ref["block_id"] == "p2-f1"
    assert fig_ref["page"] == 2
    assert fig_ref["document_id"] == str(doc_id)
    assert fig_ref["document_version_id"] == str(version_id)
    # Rule B7: strictly reference metadata only, never raw bytes/base64/urls.
    # ``paged``/``anchors`` say where the figure sits in the projected text (offsets only).
    assert set(fig_ref) == {
        "document_id",
        "document_version_id",
        "block_id",
        "page",
        "caption",
        "description",
        "paged",
        "anchors",
    }
    assert fig_ref["paged"] is True
    assert fig_ref["anchors"]  # its printed caption is projected under its block id


def test_load_quiz_units_resolves_figures_from_offset_only_indexed_chunks(sqlite_db, monkeypatch):
    doc_id, version_id, class_id, school_id = uuid4(), uuid4(), uuid4(), uuid4()
    grant = ActiveGrant(document_id=doc_id, document_version_id=version_id, source_id=str(version_id))
    scope = GrantSnapshot(
        class_id=class_id,
        school_id=school_id,
        grants=(grant,),
        canonical_hashes=((version_id, "sha-v1"),),
    )
    artifact = _sample_artifact(doc_id, version_id, with_figure=True)
    full_md, page_ranges = canonical_to_markdown(artifact)
    p1_range = next(e for e in page_ranges if e["page"] == 1)
    p2_range = next(e for e in page_ranges if e["page"] == 2)

    chunk1_text = full_md[p1_range["start"] : p1_range["end"]]
    chunk2_text = full_md[p2_range["start"] : p2_range["end"]]

    class OffsetOnlyRetriever:
        # Simulate real Qdrant/S3 indexed children: source_start/source_end only, NO "page" key.
        def __init__(self):
            self.children = {
                "c-p1": {
                    "id": "c-p1",
                    "source_id": str(version_id),
                    "section_path": ["Chương 1", "Bài 1"],
                    "text": chunk1_text,
                    "retrieval_eligible": True,
                    "source_spans": [
                        {
                            "start": 0,
                            "end": len(chunk1_text),
                            "source_start": p1_range["start"],
                            "source_end": p1_range["end"],
                        }
                    ],
                },
                "c-p2": {
                    "id": "c-p2",
                    "source_id": str(version_id),
                    "section_path": ["Chương 1", "Bài 2"],
                    "text": chunk2_text,
                    "retrieval_eligible": True,
                    "source_spans": [
                        {
                            "start": 0,
                            "end": len(chunk2_text),
                            "source_start": p2_range["start"],
                            "source_end": p2_range["end"],
                        }
                    ],
                },
            }

    class FakeDocumentPort:
        def __init__(self):
            self.calls = 0

        async def canonical_artifact(self, _grant, _corr_id):
            self.calls += 1
            return artifact

    doc_port = FakeDocumentPort()
    runtime = RagRuntime(Settings(ai_environment="local_dev"))
    fig_map = asyncio.run(ensure_page_figures(runtime, doc_port, scope, "corr-1"))
    assert doc_port.calls == 1
    assert "p2-f1" in str(fig_map[version_id])

    # Second call with matching canonical_sha256 hits LRU cache without re-fetching.
    fig_map_cached = asyncio.run(ensure_page_figures(runtime, doc_port, scope, "corr-2"))
    assert doc_port.calls == 1
    assert fig_map_cached == fig_map

    spec = parse_quiz_spec(
        {
            "class_id": str(class_id),
            "purpose": "PRACTICE",
            "grade": 9,
            "subject": "Vật lí",
            "language": "vi",
            "scope": [{"document_version_id": str(version_id), "section_paths": []}],
            "matrix": [{"section": "Bài 2", "type": "single_choice", "level": "hieu", "count": 1}],
        }
    )
    monkeypatch.setattr(quiz_service, "active_corpora", lambda *_args: [(grant, OffsetOnlyRetriever())])
    units = quiz_service.load_quiz_units(sqlite_db, runtime, scope, spec, page_figures=fig_map)

    by_section = {unit.section_path[-1]: unit for unit in units}
    assert "figures" not in by_section["Bài 1"].record
    assert by_section["Bài 1"].record.get("page") == 1
    assert by_section["Bài 2"].record.get("page") == 2
    figs = by_section["Bài 2"].record.get("figures") or []
    assert len(figs) == 1
    assert figs[0]["block_id"] == "p2-f1"
    assert figs[0]["page"] == 2


def test_page_figures_lru_digest_eviction_and_fail_open():
    runtime = RagRuntime(Settings(ai_environment="local_dev"))
    runtime.MAX_CACHED_CANONICAL = 2

    v1, v2, v3 = uuid4(), uuid4(), uuid4()
    payload = {"by_page": {1: [{"block_id": "b1", "document_id": str(v1), "document_version_id": str(v1)}]}, "page_ranges": [{"page": 1, "start": 0, "end": 20}]}
    runtime.store_page_figures(v1, payload, "sha-1")
    assert runtime.page_figures(v1, "sha-1") is not None
    # Digest mismatch drops stale entry and forces miss.
    assert runtime.page_figures(v1, "sha-2") is None
    assert runtime.page_figures(v1, "sha-1") is None

    # LRU eviction drops oldest entry beyond MAX_CACHED_CANONICAL.
    runtime.store_page_figures(v1, payload, "sha-1")
    runtime.store_page_figures(v2, {}, "sha-2")
    assert runtime.page_figures(v1, "sha-1") is not None  # refresh v1 recency
    runtime.store_page_figures(v3, {}, "sha-3")
    assert runtime.page_figures(v2, "sha-2") is None
    assert runtime.page_figures(v1, "sha-1") is not None
    assert runtime.page_figures(v3, "sha-3") == {}

    runtime.evict_canonical_records(v1)
    assert runtime.page_figures(v1, "sha-1") is None

    # Fail-open when document port errors during ensure_page_figures.
    class FailingDocPort:
        async def canonical_artifact(self, _grant, _corr_id):
            raise httpx.ConnectTimeout("timeout")

    bad_grant = ActiveGrant(document_id=uuid4(), document_version_id=uuid4(), source_id="bad-src")
    res = asyncio.run(ensure_page_figures(runtime, FailingDocPort(), [bad_grant], "corr-err"))
    assert res == {}


def test_office_pictures_without_bbox_are_offered_only_when_a_stored_image_exists():
    doc_id, version_id = uuid4(), uuid4()
    grant = ActiveGrant(document_id=doc_id, document_version_id=version_id, source_id=str(version_id))

    def _artifact(*blocks):
        return {"pages": [{"page": 1, "blocks": list(blocks)}]}

    stored = {"block_id": "pic", "type": "Picture", "asset_paths": ["/tmp/run/assets/media/image1.png"]}
    cases = {
        "stored": (stored, True),
        "no-assets-dir": ({**stored, "block_id": "a", "asset_paths": ["/tmp/run/media/image1.png"]}, False),
        "traversal": ({**stored, "block_id": "b", "asset_paths": ["/tmp/assets/../x.png"]}, False),
        "no-paths": ({"block_id": "c", "type": "Picture"}, False),
        "decorative": ({**stored, "block_id": "d", "figure_kind": "decorative"}, False),
        "small-bbox": ({**stored, "block_id": "e", "bbox": [0, 0, 10, 10]}, False),
    }
    for name, (block, offered) in cases.items():
        index = figure_index_from_artifact(grant, _artifact(block))
        assert bool(index) is offered, name
        if offered:
            assert index["by_page"][1][0]["block_id"] == "pic"


def _docx_artifact():
    """A DOCX is one "page" without positions; pictures are tied to text only by the projection."""
    def pic(block_id):
        return {"block_id": block_id, "type": "Picture", "asset_paths": [f"/run/assets/media/{block_id}.png"]}

    def text(block_id, value):
        return {"block_id": block_id, "type": "Text", "text": value, "markdown": value}

    blocks = [
        text("q1", "Câu 1: Cho hàm số y = f(x) có đồ thị như hình vẽ. Số nghiệm của phương trình f(x) = 1 là"),
        pic("g1"),
    ]
    blocks += [text(f"f{i}", f"Câu {i + 2}: Tính đạo hàm của hàm số y = x^{i + 2} + {i}x. " * 4) for i in range(12)]
    blocks += [
        text("q9", "Câu 20: Quan sát hình vẽ bên dưới và cho biết diện tích phần tô đậm."),
        pic("g9"),
        pic("logo"),  # never referred to
    ]
    return {"pages": [{"page": 1, "blocks": blocks}]}


def test_docx_pictures_go_only_with_the_text_that_refers_to_them():
    from app.modules.tutor.canonical_fallback import parse_canonical_records

    doc_id, version_id = uuid4(), uuid4()
    grant = ActiveGrant(document_id=doc_id, document_version_id=version_id, source_id=str(version_id))
    records = parse_canonical_records(grant, _docx_artifact())
    assert len(records) > 1
    by_figures = {}
    for record in records:
        for fig in record.get("figures") or ():
            by_figures.setdefault(fig["block_id"], []).append(record["text"])
    assert "logo" not in by_figures
    assert all("Câu 1:" in text for text in by_figures["g1"])
    assert all("Câu 20:" in text for text in by_figures["g9"])
    plain = [r for r in records if "Câu 1:" not in r["text"] and "Câu 20:" not in r["text"]]
    assert plain and all(not r.get("figures") for r in plain)


def test_figures_for_spans_keeps_page_fallback_for_paged_figures_only():
    from app.modules.tutor.canonical_fallback import figures_for_spans

    paged = {"block_id": "p", "paged": True, "anchors": []}
    anchored = {"block_id": "a", "paged": False, "anchors": [[100, 140]]}
    loose = {"block_id": "l", "paged": False, "anchors": []}
    assert [f["block_id"] for f in figures_for_spans([paged, anchored, loose], [(120, 200)])] == ["a", "p"]
    assert [f["block_id"] for f in figures_for_spans([paged, anchored, loose], [(0, 50)])] == ["p"]
    # Old cached refs without the new keys behave as before (page association).
    assert [f["block_id"] for f in figures_for_spans([{"block_id": "old"}], [])] == ["old"]
