"""Regression tests for ISS-06/07/16 in the shared Canonical projection (idp/canonical/projection.py)."""
from pathlib import Path

from test_canonical_text_indexing import _FakeEncoder, _WordCounter

from rag.chunking.boundary_cost import normalize_policy, split_cost
from rag.chunking.chunking import CHUNKING_VERSION, chunk_text, protected_spans, split_text, validate_chunking
from rag.chunking.cli import main as chunk_cli_main
from rag.chunking.text_atoms import math_closed
from rag.chunking.text_source import parse_text
from rag.citations.source_quotes import non_overlapping_sentence_units, source_quote_enums, unavailable_parts
from rag.citations.span_mapping import quote_spans
from rag.generation.contracts.citations import sentence_id_index
from rag.generation.contracts.evidence import evidence_items
from rag.indexing import canonical_text
from rag.indexing.canonical_text import (
    PROJECTION_VERSION,
    canonical_to_markdown,
    canonical_tutor_coverage,
    locate_spans_in_canonical,
)
from rag.indexing.embedding_store import load_generation, profile_id, save_generation
from rag.indexing.rag_corpus import TextDocument, build_corpus
from rag.retrieval.corpus import corpus_is_compatible

OPEN, CLOSE = "⟦", "⟧"


def _page(*blocks):
    return {"schema_version": "idp-canonical-1", "pages": [{"page_number": 3, "blocks": list(blocks)}]}


# --- ISS-16 ---------------------------------------------------------------------------


def test_rag_projection_is_the_shared_idp_file():
    shared = Path(canonical_text.__file__).resolve().parents[1] / "idp" / "canonical" / "projection.py"
    assert Path(canonical_text._projection.__file__).resolve() == shared
    assert canonical_to_markdown is canonical_text._projection.canonical_to_markdown


# --- ISS-07 ---------------------------------------------------------------------------


def test_merged_cells_expand_and_two_level_headers_collapse():
    html = ("<table><tr><th colspan='2'>Kết quả</th><th rowspan='2'>Ghi chú</th></tr>"
            "<tr><th>Lớp</th><th>Điểm</th></tr>"
            "<tr><td>6A</td><td>8</td><td rowspan='2'>tốt</td></tr><tr><td>6B</td><td>7</td></tr></table>")
    text, _ = canonical_to_markdown(_page({"type": "Table", "text": "flat", "markdown": html}))
    assert text == ("| Kết quả / Lớp | Kết quả / Điểm | Ghi chú |\n| --- | --- | --- |\n"
                    "| 6A | 8 | tốt |\n| 6B | 7 | tốt |")


def test_plain_tables_are_unchanged_and_nested_tables_keep_text():
    plain = "<table><tr><td>Bài 1</td><td>5</td></tr><tr><td>Bài 2</td><td>12</td></tr></table>"
    assert canonical_to_markdown(_page({"type": "Table", "text": "x", "markdown": plain}))[0] == (
        "| Bài 1 | 5 |\n| --- | --- |\n| Bài 2 | 12 |")
    nested = "<table><tr><td><table><tr><td>a</td></tr></table></td></tr><tr><td>b</td></tr></table>"
    assert canonical_to_markdown(_page({"type": "Table", "text": "a b", "markdown": nested}))[0] == "a b"


# --- ISS-06 ---------------------------------------------------------------------------


def _with_gap_and_held():
    return _page(
        {"block_id": "b1", "type": "Text", "text": "Bài 2. Quan sát bảng số liệu sau."},
        {"block_id": "g1", "type": "Table", "text": "", "source": "structured_region",
         "review_flags": [{"code": "TABLE_EMPTY"}], "bbox": [1, 2, 3, 4]},
        {"block_id": "h1", "type": "Text", "text": "Đoạn OCR chưa xác minh", "held": True},
        {"block_id": "b2", "type": "Text", "text": "Nhận xét sự thay đổi lượng mưa."},
        {"block_id": "pic", "type": "Picture", "text": ""},
    )


def test_unusable_blocks_leave_one_marker_per_run_and_keep_offsets_locatable():
    text, ranges = canonical_to_markdown(_with_gap_and_held())
    marker = f"{OPEN}Phần tài liệu chưa dùng được: bảng, đoạn văn{CLOSE}"
    assert text == f"Bài 2. Quan sát bảng số liệu sau.\n\n{marker}\n\nNhận xét sự thay đổi lượng mưa."
    assert "OCR chưa xác minh" not in text
    start = text.index(OPEN)
    location = locate_spans_in_canonical(_with_gap_and_held(), [(start, start + 3)], include_block=True)
    assert location["page"] == 3 and location["block_id"] == "g1"
    assert ranges[0]["blocks"][1]["block_id"] == "g1"


def test_approved_held_block_is_projected_instead_of_a_marker():
    artifact = _page({"type": "Text", "text": "Đoạn đã duyệt.", "held": True, "review_approved": True})
    assert canonical_to_markdown(artifact)[0] == "Đoạn đã duyệt."


def test_markers_are_never_quotable_but_are_announced_to_the_model():
    text, _ = canonical_to_markdown(_with_gap_and_held())
    record = {"id": "r1", "source_id": "s", "section_path": ["Địa lí"], "text": text,
              "source_spans": [{"start": 0, "end": len(text), "source_start": 0, "source_end": len(text)}]}
    items = evidence_items([record])
    enums = source_quote_enums(items)
    quotes = [quote for values in enums.values() for quote in values]
    assert quotes and all(OPEN not in q and CLOSE not in q for q in quotes)
    assert "Nhận xét sự thay đổi lượng mưa." in quotes
    assert all(OPEN not in unit for unit, _, _ in non_overlapping_sentence_units(text))
    prompt_items, id_map = sentence_id_index(items)
    assert prompt_items[0]["unavailable_parts"] == [f"{OPEN}Phần tài liệu chưa dùng được: bảng, đoạn văn{CLOSE}"]
    assert all(OPEN not in quote for _, quote in id_map.values())


# --- projection version in corpora --------------------------------------------------


def test_corpus_built_from_an_older_projection_is_stale(tmp_path):
    text, _ = canonical_to_markdown(_page({"type": "Text", "text": "Nội dung bài học về lượng mưa."}))
    current, legacy = tmp_path / "current", tmp_path / "legacy"
    build_corpus([TextDocument("s", text)], current, encoder=_FakeEncoder(), max_tokens=128,
                 source_projection=PROJECTION_VERSION)
    build_corpus([TextDocument("s", text)], legacy, encoder=_FakeEncoder(), max_tokens=128)
    assert corpus_is_compatible(current, encoder=_FakeEncoder(), projection_version=PROJECTION_VERSION)
    assert not corpus_is_compatible(legacy, encoder=_FakeEncoder(), projection_version=PROJECTION_VERSION)
    assert corpus_is_compatible(legacy, encoder=_FakeEncoder())  # engine callers that do not pin one


# --- Workstream 2 audit fixes -------------------------------------------------------


def test_math_bracket_notation_is_not_masked_as_unavailable():
    text = "Tập số nguyên ⟦1, n⟧ chứa phần tử ⟦e⟧.\n\n⟦Phần tài liệu chưa dùng được: bảng⟧\n\nCâu kết."
    assert unavailable_parts(text) == [f"{OPEN}Phần tài liệu chưa dùng được: bảng{CLOSE}"]
    units = [u for u, _, _ in non_overlapping_sentence_units(text)]
    assert "Tập số nguyên ⟦1, n⟧ chứa phần tử ⟦e⟧." in units
    assert "Câu kết." in units
    assert all("Phần tài liệu chưa dùng được" not in u for u in units)

    record = {
        "id": "r-math",
        "source_id": "s",
        "section_path": ["Toán"],
        "text": text,
        "source_spans": [{"start": 0, "end": len(text), "source_start": 0, "source_end": len(text)}],
    }
    quotes = source_quote_enums(evidence_items([record]))["S1"]
    assert "Tập số nguyên ⟦1, n⟧ chứa phần tử ⟦e⟧." in quotes
    assert all("Phần tài liệu chưa dùng được" not in q for q in quotes)


def test_chunking_protects_markers_and_handles_backslash_parity_and_eligibility():
    assert CHUNKING_VERSION == "idp-text-chunking-10"
    sample = r"C:\\$x + 1$ là công thức $y = 2$ và \$5 không phải công thức."
    spans = protected_spans(sample)
    assert [sample[a:b] for a, b in spans] == ["$x + 1$", "$y = 2$"]

    marker = f"{OPEN}Phần tài liệu chưa dùng được: bảng, đoạn văn{CLOSE}"
    marker_spans = protected_spans(f"Đầu. {marker} Cuối.")
    assert [f"Đầu. {marker} Cuối."[a:b] for a, b in marker_spans] == [marker]

    # Marker-only chunk is not retrieval-eligible, remains context-eligible, and validates cleanly.
    doc = f"{marker}\n\nĐoạn nội dung thật sự về ⟦1, n⟧ và ⟦e⟧."
    bundle = chunk_text(doc, source_id="s", counter=_WordCounter(), max_tokens=20)
    assert bundle["report"]["pass"], bundle["report"]["errors"]
    assert validate_chunking(bundle, doc, _WordCounter(), level="full") == []
    assert validate_chunking(bundle, doc, _WordCounter(), level="fast") == []
    marker_child = next(c for c in bundle["children"] if marker in c["text"])
    assert marker_child["text"].strip() == marker
    assert marker_child["retrieval_eligible"] is False
    assert marker_child["context_eligible"] is True
    real_child = next(c for c in bundle["children"] if "⟦1, n⟧" in c["text"])
    assert real_child["retrieval_eligible"] is True
    assert real_child["context_eligible"] is False

    # CRLF paragraph breaks are respected by split_text.
    crlf = "Đoạn một đủ ngắn.\r\n\r\n" + "Đoạn hai có nhiều từ hơn một chút để vượt giới hạn. " * 2
    ranges = split_text(crlf, [], _WordCounter(), limit=15)
    assert crlf[ranges[0][0] : ranges[0][1]] == "Đoạn một đủ ngắn.\r\n\r\n"


def test_projection_html_table_unclosed_cells_pipes_rowspans_and_empty_rows():
    # Unclosed <td>/<th>/<tr>/</table> plus LaTeX \| vs unescaped |
    html = r"<table><tr><th>H1<th>H2<tr><td>\|x\| | a<td>\\|c"
    text, _ = canonical_to_markdown(_page({"type": "Table", "text": "fallback", "markdown": html}))
    assert text == r"| H1 | H2 |" + "\n" + "| --- | --- |" + "\n" + r"| \|x\| \| a | \\\|c |"

    # Empty <tr></tr> whose columns are filled by rowspan="2" must NOT be dropped before expansion.
    spanned = (
        "<table><tr><th rowspan='2'>Mục</th><th rowspan='2'>Giá trị</th></tr>"
        "<tr></tr><tr><td>A</td><td>1</td></tr><tr></tr></table>"
    )
    text_spanned, _ = canonical_to_markdown(_page({"type": "Table", "text": "flat", "markdown": spanned}))
    assert text_spanned == "| Mục | Giá trị |\n| --- | --- |\n| A | 1 |"

    # Conflicting colspan overlapping an active rowspan carry returns block text rather than bleeding carry.
    conflict = (
        "<table><tr><td>A</td><td rowspan='2'>B</td></tr>"
        "<tr><td colspan='2'>C</td></tr>"
        "<tr><td>D</td><td>E</td></tr></table>"
    )
    assert canonical_to_markdown(_page({"type": "Table", "text": "clean fallback", "markdown": conflict}))[0] == (
        "clean fallback"
    )


def test_projection_headings_held_retrieval_eligible_and_overlap_section():
    artifact = {
        "schema_version": "idp-canonical-1",
        "pages": [
            {
                "page_number": 1,
                "blocks": [
                    {"block_id": "h1", "type": "SectionHeader", "text": "#1. Mở đầu"},
                    {"block_id": "p1", "type": "Text", "text": "Đoạn trang 1."},
                ],
            },
            {
                "page_number": 2,
                "blocks": [
                    {"block_id": "h2", "type": "SectionHeader", "text": "## Bài 2. Hình học ##"},
                    {
                        "block_id": "held2",
                        "type": "Text",
                        "text": "Bị giữ",
                        "held": True,
                        "retrieval_eligible": False,
                    },
                    {"block_id": "p2", "type": "Text", "text": "Đoạn trang 2."},
                ],
            },
        ],
    }
    md, page_ranges = canonical_to_markdown(artifact)
    assert "## #1. Mở đầu" in md
    assert f"{OPEN}Phần tài liệu chưa dùng được: đoạn văn{CLOSE}" in md
    cov = canonical_tutor_coverage(artifact)
    assert cov["held_blocks"] == 1

    # Span starting in the \n\n gap before page 2 and overlapping page 2 resolves page 2's section.
    p2_start = page_ranges[1]["start"]
    assert locate_spans_in_canonical(artifact, [(p2_start - 1, p2_start + 5)], include_block=True) == {
        "page": 2,
        "section": "Bài 2. Hình học",
        "block_id": "h2",
    }


def test_display_math_closing_and_table_boundaries_and_line_separators():
    assert math_closed("$$\na + b = c$$") is True
    assert math_closed("\\[\nx = 1\\]") is True
    assert math_closed("\\begin{align}\na &= b\n\\end{align}.") is True
    assert math_closed("$$a$$ và $$b$$") is False

    blocks = parse_text("$$\na + b = c$$\n\n\\[\nx = 1\\]\n")
    assert [(b["kind"], b["closed"]) for b in blocks] == [("math", True), ("math", True)]

    after_table = "| A | B |\n| --- | --- |\n| 1 | 2 |\n$$|x| = 1$$\n# Mục | sau\n> | trích dẫn\n"
    assert [b["kind"] for b in parse_text(after_table)] == ["table", "math", "heading", "quote"]

    # Unicode/CR line breaks in delimiter, setext heading, and fence closing lines.
    u_doc = "Tiêu đề\u2028---\u2028| A | B |\r| --- | --- |\r| 1 | 2 |\u2028```\ncode\n```\u2028"
    assert [b["kind"] for b in parse_text(u_doc)] == ["heading", "table", "code"]


def test_source_quotes_math_spans_crlf_depth_reset_and_bool_page():
    text = (
        "Xét khoảng $I = [0; 1]$ và $S = \\{1; 2; 3\\}$ với $n! $ và $(0; 1]$; vẫn trong đoạn.\r\n\r\n"
        "Mở ngoặc (chưa đóng ở đoạn này.\r\n\r\n"
        "Đoạn mới; tách thành hai câu. Câu cuối với C:\\\\$a; b$ giữ nguyên."
    )
    quotes = source_quote_enums([{"id": "S1", "text": text}])["S1"]
    assert "Xét khoảng $I = [0; 1]$ và $S = \\{1; 2; 3\\}$ với $n! $ và $(0; 1]$;" in quotes
    assert "vẫn trong đoạn." in quotes
    assert "Đoạn mới;" in quotes
    assert "tách thành hai câu." in quotes
    assert "Câu cuối với C:\\\\$a; b$ giữ nguyên." in quotes

    ev = {
        "text": "Câu trích dẫn.",
        "record": {
            "source_id": "doc",
            "source_spans": [
                {"start": 0, "end": 14, "source_start": 10, "source_end": 24, "page": True}
            ],
        },
    }
    assert quote_spans(ev, "Câu trích dẫn.") == [{"source_id": "doc", "start": 10, "end": 24}]


def test_cost_splitting_oversized_quote_and_boundary_cost_fixes():
    long_quote = "> " + " ".join(f"Câu thứ {i} giải thích chi tiết định lý." for i in range(1, 18))
    bundle = chunk_text(long_quote, source_id="q", counter=_WordCounter(), max_tokens=28, split_strategy="cost")
    assert bundle["report"]["pass"], bundle["report"]["errors"]
    assert len(bundle["children"]) >= 2
    assert all(c["retrieval_eligible"] for c in bundle["children"])

    # Verify fallback receives inline_protection=False and CRLF + negative paren clamping work.
    seen_kwargs = []

    def spy_fallback(t, path, counter, limit, **kwargs):
        seen_kwargs.append(kwargs)
        return split_text(t, path, counter, limit, **kwargs)

    crlf_text = "Kết thúc ) rồi mới mở (nhưng chưa đóng\r\n\r\n" + "Câu khác dài. " * 10
    ranges, _ = split_cost(
        crlf_text,
        [],
        _WordCounter(),
        limit=18,
        policy=normalize_policy(None, 18),
        protected=(),
        fallback=spy_fallback,
    )
    assert ranges and all(kw.get("inline_protection") is False for kw in seen_kwargs)


def test_detached_quote_resets_solution_scope_and_jsonl_preserves_u2028(tmp_path):
    doc = (
        "# Luyện tập\n\n"
        "1. Bài một.\nLời giải:\n1. Bước một.\n2. Bước hai.\n\n"
        "> Lưu ý thêm:\n> 3. Mục riêng trong hộp.\n> # Tiêu đề hộp\n\n"
        "2. Bài hai.\n"
    )
    bundle = chunk_text(doc, source_id="s\u2028id", counter=_WordCounter(), max_tokens=80)
    assert bundle["report"]["pass"], bundle["report"]["errors"]
    labels = [p["unit_label"] for p in bundle["parents"]]
    assert labels == ["1", "", "3", "2"]

    # CLI JSONL output + embedding_store JSONL roundtrip preserve \u2028 / \u2029 without splitting.
    import json
    import numpy as np

    md_in = tmp_path / "in.md"
    md_out = tmp_path / "cli_out"
    md_in.write_text("# Mục\n\nNội dung chứa\u2028ký tự tách dòng.\n", encoding="utf-8")
    tok_json = tmp_path / "tok.json"
    from tokenizers import Tokenizer
    from tokenizers.models import WordLevel
    from tokenizers.pre_tokenizers import Whitespace

    tok = Tokenizer(WordLevel(vocab={"<unk>": 0, "<pad>": 1}, unk_token="<unk>"))
    tok.pre_tokenizer = Whitespace()
    tok.save(str(tok_json))
    assert chunk_cli_main(["--input", str(md_in), "--out", str(md_out), "--tokenizer-json", str(tok_json)]) == 0
    lines = (md_out / "chunks.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1 and "\u2028" in json.loads(lines[0])["text"]

    vec = np.zeros((1, 4), dtype=np.float32)
    vec[0, 0] = 1.0
    prof = {"dimension": 4}
    row = {
        "chunk_id": "c\u20281",
        "source_id": "s\u20291",
        "chunk_export_id": "exp1",
        "source_sha256": "a" * 64,
        "embedding_input_sha256": "b" * 64,
        "input_tokens": 5,
    }
    gen_dir = tmp_path / "gen"
    save_generation(gen_dir, [row], vec, prof)
    loaded_rows, _, _, _ = load_generation(gen_dir, expected_profile_id=profile_id(prof), expected_rows=[row])
    assert loaded_rows == [row]


def test_bge_encode_deduplicates_pending_and_recovers_from_corrupt_cache(tmp_path, monkeypatch):
    import sys
    import types
    import numpy as np
    from rag.embedding.bge_embedding import OnnxBgeM3

    model_path = tmp_path / "model.onnx"
    tok_path = tmp_path / "tokenizer.json"
    model_path.write_bytes(b"fake-onnx")
    tok_path.write_text('{"version":"1.0"}', encoding="utf-8")

    session_batches = []

    class _FakeOptions:
        pass

    class _FakeSession:
        def __init__(self, *_a, **_kw):
            pass

        def get_providers(self):
            return ["CPUExecutionProvider"]

        def get_inputs(self):
            return [types.SimpleNamespace(name="input_ids"), types.SimpleNamespace(name="attention_mask")]

        def run(self, _outputs, feed):
            ids = feed["input_ids"]
            session_batches.append(ids.shape[0])
            out = np.zeros((ids.shape[0], ids.shape[1], 1024), dtype=np.float32)
            for r in range(ids.shape[0]):
                out[r, 0, int(ids[r, 0]) % 1024] = 1.0
            return [out]

    class _FakeTok:
        def no_truncation(self):
            pass

        def no_padding(self):
            pass

        def token_to_id(self, tok):
            return 0 if tok == "<pad>" else None

        def encode(self, text, add_special_tokens=True):
            return types.SimpleNamespace(ids=[sum(ord(c) for c in text) % 900 + 1])

    monkeypatch.setitem(
        sys.modules,
        "onnxruntime",
        types.SimpleNamespace(__version__="1.0", SessionOptions=_FakeOptions, InferenceSession=_FakeSession),
    )
    monkeypatch.setitem(
        sys.modules,
        "tokenizers",
        types.SimpleNamespace(
            __version__="0.1",
            Tokenizer=types.SimpleNamespace(from_file=lambda _p: _FakeTok(), from_str=lambda _s: _FakeTok()),
        ),
    )
    enc = OnnxBgeM3(model_path, tok_path, provenance={"repo": "r", "revision": "v1", "variant": "fp32"})
    cache_dir = tmp_path / "cache"
    vecs, stats = enc.encode(["alpha", "beta", "alpha"], role="passage", cache_dir=cache_dir)
    assert session_batches == [2]  # "alpha" deduplicated
    assert stats["cache_hits"] == 0
    assert np.allclose(vecs[0], vecs[2])

    # Corrupt one cached .npy file and ensure encode recovers by recomputing and overwriting.
    npy_file = next(cache_dir.glob("*.npy"))
    npy_file.write_bytes(b"corrupt-bytes")
    vecs2, stats2 = enc.encode(["alpha", "beta"], role="passage", cache_dir=cache_dir)
    assert session_batches == [2, 1]
    assert stats2["cache_hits"] == 1
    assert np.allclose(vecs2[0], vecs[0]) and np.allclose(vecs2[1], vecs[1])
