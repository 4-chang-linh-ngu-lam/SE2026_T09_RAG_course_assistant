"""Opt-in offline dynamic INT8 quantization tool for BGE-M3 ONNX weights.

Reads an existing FP32 ``model.onnx`` + ``tokenizer.json`` directory and writes a
quantized copy into a separate output directory without modifying the original
weights. No network access is used.
"""
from __future__ import annotations

import argparse
import shutil
import sys
from importlib.util import find_spec
from pathlib import Path

from ..embedding.bge_embedding import CANARY_TEXTS, OnnxBgeM3

_AUXILIARY_FILES = (
    "tokenizer.json",
    "config.json",
    "tokenizer_config.json",
    "special_tokens_map.json",
)


def validate_paths(source_dir: Path, output_dir: Path) -> tuple[Path, Path, Path]:
    """Validate distinct source and output directories and required ONNX/tokenizer files."""
    resolved_src = Path(source_dir).resolve(strict=True)
    resolved_out = Path(output_dir).resolve()
    if resolved_out == resolved_src or resolved_src in resolved_out.parents:
        raise ValueError("output_dir must be separate from source_dir to preserve FP32 weights")
    model_in = resolved_src / "model.onnx"
    tokenizer_in = resolved_src / "tokenizer.json"
    if not model_in.is_file():
        raise FileNotFoundError(f"Missing model.onnx in {resolved_src}")
    if not tokenizer_in.is_file():
        raise FileNotFoundError(f"Missing tokenizer.json in {resolved_src}")
    return model_in, tokenizer_in, resolved_out


def _directory_onnx_bytes(directory: Path) -> int:
    total = 0
    for name in ("model.onnx", "model.onnx_data"):
        candidate = directory / name
        if candidate.is_file():
            total += candidate.stat().st_size
    return total


def quantize_bge_m3_int8(
    source_dir: Path,
    output_dir: Path,
    *,
    repo: str = "BAAI/bge-m3",
    revision: str = "local",
    threads: int = 2,
    verify: bool = True,
) -> dict[str, object]:
    """Quantize FP32 ONNX weights to dynamic QInt8 in a separate directory."""
    model_in, tokenizer_in, resolved_out = validate_paths(source_dir, output_dir)
    if find_spec("onnx") is None or find_spec("onnxruntime.quantization") is None:
        raise RuntimeError(
            "Install 'onnx' and 'onnxruntime' to run quantization: pip install onnx onnxruntime"
        )

    from onnxruntime.quantization import QuantType, quantize_dynamic

    resolved_out.mkdir(parents=True, exist_ok=True)
    model_out = resolved_out / "model.onnx"
    quantize_dynamic(
        str(model_in),
        str(model_out),
        weight_type=QuantType.QInt8,
        use_external_data_format=False,
    )
    for filename in _AUXILIARY_FILES:
        src_file = model_in.parent / filename
        if src_file.is_file():
            shutil.copy2(src_file, resolved_out / filename)

    fp32_mb = _directory_onnx_bytes(model_in.parent) / (1024 * 1024)
    int8_mb = _directory_onnx_bytes(resolved_out) / (1024 * 1024)
    reduction_pct = ((fp32_mb - int8_mb) / fp32_mb * 100.0) if fp32_mb > 0 else 0.0

    canary_cosines: list[float] = []
    if verify:
        tok_out = resolved_out / "tokenizer.json"
        fp32_enc = OnnxBgeM3(
            model_in,
            tokenizer_in,
            provenance={"repo": repo, "revision": revision, "variant": "onnx"},
            threads=threads,
        )
        int8_enc = OnnxBgeM3(
            model_out,
            tok_out,
            provenance={"repo": repo, "revision": revision, "variant": "onnx-int8"},
            threads=threads,
        )
        fp32_vecs, _ = fp32_enc.encode(list(CANARY_TEXTS), role="query", batch_size=len(CANARY_TEXTS))
        int8_vecs, _ = int8_enc.encode(list(CANARY_TEXTS), role="query", batch_size=len(CANARY_TEXTS))
        for left, right in zip(fp32_vecs, int8_vecs):
            canary_cosines.append(float(sum(float(a) * float(b) for a, b in zip(left, right))))

    return {
        "source_dir": str(model_in.parent),
        "output_dir": str(resolved_out),
        "fp32_mb": round(fp32_mb, 1),
        "int8_mb": round(int8_mb, 1),
        "reduction_pct": round(reduction_pct, 1),
        "canary_cosines": [round(x, 6) for x in canary_cosines],
        "min_cosine": round(min(canary_cosines), 6) if canary_cosines else None,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-dir", type=Path, required=True, help="FP32 ONNX model folder.")
    parser.add_argument("--output-dir", type=Path, required=True, help="Target INT8 output folder.")
    parser.add_argument("--repo", default="BAAI/bge-m3")
    parser.add_argument("--revision", default="local")
    parser.add_argument("--threads", type=int, default=2)
    parser.add_argument("--skip-verify", action="store_true", help="Skip canary cosine check.")
    args = parser.parse_args(argv)

    summary = quantize_bge_m3_int8(
        args.source_dir,
        args.output_dir,
        repo=args.repo,
        revision=args.revision,
        threads=args.threads,
        verify=not args.skip_verify,
    )
    print(f"Quantized BGE-M3 ONNX model saved to: {summary['output_dir']}")
    print(
        f"Size: {summary['fp32_mb']} MB -> {summary['int8_mb']} MB "
        f"({summary['reduction_pct']}% reduction)"
    )
    if summary["min_cosine"] is not None:
        print(f"Canary cosines vs FP32: {summary['canary_cosines']} (min={summary['min_cosine']})")
    print("\nUpdate .env (existing indices auto-rebuild via model_sha256/canary check):")
    print(f"  AI_EMBEDDING_HOST_DIR={summary['output_dir']}")
    print("  AI_EMBEDDING_MODEL_PATH=/var/lib/lumi-models/embedding/model.onnx")
    print("  AI_EMBEDDING_TOKENIZER_PATH=/var/lib/lumi-models/embedding/tokenizer.json")
    print("  AI_EMBEDDING_VARIANT=onnx-int8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
