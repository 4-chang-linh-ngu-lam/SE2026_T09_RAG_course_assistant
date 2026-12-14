"""Tests for token-budget multi-need packing."""
from __future__ import annotations

from rag.packing.need_coverage import NEED_COVERAGE_VERSION, pack_need_coverage


def _rec(cid: str, source_id: str, text: str) -> dict:
    return {"id": cid, "source_id": source_id, "text": text}


def test_pack_need_coverage_guarantees_per_branch_floor_and_token_budget():
    assert NEED_COVERAGE_VERSION == "need-coverage-1"

    branch_a = [
        _rec("a1", "docA", "A" * 100),   # 50 tok
        _rec("a2", "docA", "A" * 200),   # 100 tok
        _rec("a3", "docA", "A" * 200),   # 100 tok
    ]
    branch_b = [
        _rec("b1", "docB", "B" * 100),   # 50 tok
        _rec("b2", "docB", "B" * 200),   # 100 tok
    ]
    branch_c = [
        _rec("c1", "docC", "C" * 80),    # 40 tok
    ]

    packed = pack_need_coverage([branch_a, branch_b, branch_c], max_records=10, max_tokens=200)
    ids = [r["id"] for r in packed]
    # Pass 1 guarantees top item from each branch (50 + 50 + 40 = 140 tok <= 200).
    assert ids[:3] == ["a1", "b1", "c1"]
    # Neither a2 nor b2 (100 tok each) fits in remaining 60 tokens.
    assert ids == ["a1", "b1", "c1"]


def test_pack_need_coverage_dedups_and_enforces_per_source():
    dup = _rec("x1", "doc1", "Tài liệu chung " * 4)
    b1 = [dup, _rec("x2", "doc1", "Nội dung hai"), _rec("x3", "doc1", "Nội dung ba")]
    b2 = [dup, _rec("y1", "doc2", "Nội dung khác")]

    packed = pack_need_coverage([b1, b2], max_records=10, max_tokens=2000, per_source=2)
    ids = [r["id"] for r in packed]
    assert ids.count("x1") == 1
    assert sum(1 for r in packed if r["source_id"] == "doc1") <= 2
    assert "y1" in ids
    assert pack_need_coverage([], max_records=5, max_tokens=500) == []
