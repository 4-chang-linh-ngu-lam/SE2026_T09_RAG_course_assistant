from __future__ import annotations

import pytest

from rag.tools import quantize_onnx_int8


def test_validate_paths_rejects_overwrite_and_missing_files(tmp_path):
    src = tmp_path / "fp32"
    src.mkdir()
    out = tmp_path / "int8"

    with pytest.raises(ValueError, match="separate"):
        quantize_onnx_int8.validate_paths(src, src)

    with pytest.raises(ValueError, match="separate"):
        quantize_onnx_int8.validate_paths(src, src / "nested")

    with pytest.raises(FileNotFoundError, match="model.onnx"):
        quantize_onnx_int8.validate_paths(src, out)

    (src / "model.onnx").write_bytes(b"fake")
    with pytest.raises(FileNotFoundError, match="tokenizer.json"):
        quantize_onnx_int8.validate_paths(src, out)

    (src / "tokenizer.json").write_text("{}", encoding="utf-8")
    model_in, tok_in, resolved_out = quantize_onnx_int8.validate_paths(src, out)
    assert model_in == (src / "model.onnx").resolve()
    assert tok_in == (src / "tokenizer.json").resolve()
    assert resolved_out == out.resolve()


def test_quantize_raises_clear_error_when_onnx_missing(tmp_path, monkeypatch):
    src = tmp_path / "fp32"
    src.mkdir()
    (src / "model.onnx").write_bytes(b"fake")
    (src / "tokenizer.json").write_text("{}", encoding="utf-8")
    out = tmp_path / "int8"

    monkeypatch.setattr(
        quantize_onnx_int8,
        "find_spec",
        lambda name: None if name == "onnx" else object(),
    )

    with pytest.raises(RuntimeError, match="pip install onnx onnxruntime"):
        quantize_onnx_int8.quantize_bge_m3_int8(src, out, verify=False)
