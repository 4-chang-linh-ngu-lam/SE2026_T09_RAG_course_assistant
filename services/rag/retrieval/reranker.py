"""Provider-agnostic Cross-Encoder Rerankers for Lumi TextRetriever.

Supports:
1. ``HttpCrossEncoderReranker``: remote or sidecar HTTP reranking APIs with zero
   local model RAM overhead. Handles both:
   - ``api_format="nim"``: NVIDIA NIM Reranking API
     (``{"model": ..., "query": {"text": ...}, "passages": [{"text": ...}]}``
      -> ``{"rankings": [{"index": i, "logit": score}, ...]}``)
   - ``api_format="standard"``: Jina / Cohere / TEI / vLLM Rerank API
     (``{"model": ..., "query": ..., "documents": [...]}``
      -> ``{"results": [{"index": i, "relevance_score": score}, ...]}``)
2. ``OnnxCrossEncoderReranker``: optional local CPU ONNX cross-encoder
   (e.g. ``bge-reranker-v2-m3`` ONNX + ``tokenizers.Tokenizer``).

Both expose the exact contract required by :class:`TextRetriever`:
``score(query: str, documents: list[str]) -> tuple[np.ndarray, dict]`` and ``.identity``.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np

from .retrieval import PairBudgetError

RERANKER_VERSION = "lumi-cross-encoder-reranker-1"
DEFAULT_NIM_RERANK_URL = "https://ai.api.nvidia.com/v1/retrieval/nvidia/nemotron-3.5-rerank-1b/reranking"
DEFAULT_RERANK_MODEL = "nvidia/nemotron-3.5-rerank-1b"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, f"redirect blocked: {msg}", headers, fp)


def _validate_rerank_url(url: str) -> str:
    parsed = urllib.parse.urlsplit(url.strip())
    if parsed.scheme not in {"https", "http"} or not parsed.hostname:
        raise ValueError("reranker url must be http(s) with explicit host")
    if parsed.username or parsed.password or parsed.fragment:
        raise ValueError("reranker url must not include credentials or fragment")
    if parsed.scheme == "http" and parsed.hostname not in {"localhost", "127.0.0.1", "reranker"}:
        # Allow local / Docker internal service names (no dots) or localhost over HTTP;
        # require HTTPS for any public hostname.
        if "." in parsed.hostname:
            raise ValueError("public reranker endpoints must use https")
    return url.strip()


class HttpCrossEncoderReranker:
    """HTTP Cross-Encoder Reranker compatible with NIM, Jina, Cohere, and TEI/vLLM."""

    def __init__(
        self,
        *,
        url: str = DEFAULT_NIM_RERANK_URL,
        model: str = DEFAULT_RERANK_MODEL,
        api_key: str | None = None,
        api_format: str = "nim",
        timeout_s: float = 8.0,
        max_pairs: int = 64,
        max_doc_chars: int = 2000,
    ):
        if api_format not in {"nim", "standard"}:
            raise ValueError("api_format must be 'nim' or 'standard'")
        self.url = _validate_rerank_url(url)
        self.model = str(model).strip() or DEFAULT_RERANK_MODEL
        self._api_key = (
            api_key
            if api_key is not None
            else (
                os.environ.get("RAG_RERANKER_API_KEY")
                or os.environ.get("LLM_API_KEY")
                or os.environ.get("NVIDIA_API_KEY")
                or ""
            )
        )
        self.api_format = api_format
        self.timeout_s = max(0.5, float(timeout_s))
        self.max_pairs = max(1, int(max_pairs))
        self.max_doc_chars = max(128, int(max_doc_chars))
        self._opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), _NoRedirect()
        )
        parsed = urllib.parse.urlsplit(self.url)
        self.identity = {
            "version": RERANKER_VERSION,
            "adapter": "http-cross-encoder-reranker-1",
            "host": parsed.hostname,
            "model": self.model,
            "api_format": self.api_format,
            "max_pairs": self.max_pairs,
        }

    def _build_payload(self, query: str, documents: list[str]) -> dict:
        trimmed_q = str(query or "")[:1024]
        trimmed_docs = [str(doc or "")[: self.max_doc_chars] for doc in documents]
        if self.api_format == "nim":
            return {
                "model": self.model,
                "query": {"text": trimmed_q},
                "passages": [{"text": d} for d in trimmed_docs],
                "truncate": "END",
            }
        return {
            "model": self.model,
            "query": trimmed_q,
            "documents": trimmed_docs,
            "return_documents": False,
        }

    def _parse_scores(self, body: dict, count: int) -> np.ndarray:
        items = body.get("rankings") if self.api_format == "nim" else body.get("results")
        if not isinstance(items, list):
            # Fallback auto-detect if endpoint returned the other schema
            items = body.get("results") if self.api_format == "nim" else body.get("rankings")
        if not isinstance(items, list) or len(items) != count:
            raise ValueError("reranker response count mismatch")
        scores = np.full((count,), np.nan, dtype=np.float32)
        for entry in items:
            if not isinstance(entry, dict):
                raise ValueError("invalid reranker item")
            idx = entry.get("index")
            val = entry.get("logit", entry.get("relevance_score", entry.get("score")))
            if type(idx) is not int or not (0 <= idx < count) or not isinstance(val, (int, float)):
                raise ValueError("invalid reranker index or score")
            scores[idx] = float(val)
        if not np.isfinite(scores).all():
            raise ValueError("non-finite reranker scores")
        return scores

    def score(self, query: str, documents: list[str]) -> tuple[np.ndarray, dict]:
        if not documents:
            return np.zeros((0,), dtype=np.float32), {"backend": "http", "pairs": 0, "elapsed_ms": 0.0}
        if len(documents) > self.max_pairs:
            raise PairBudgetError(f"reranker pair budget exceeded: {len(documents)} > {self.max_pairs}")
        started = time.perf_counter()
        payload = self._build_payload(query, documents)
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        req = urllib.request.Request(self.url, data=data, headers=headers, method="POST")
        try:
            with self._opener.open(req, timeout=self.timeout_s) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
            body = json.loads(raw)
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"reranker request failed: {type(exc).__name__}") from exc
        if not isinstance(body, dict):
            raise ValueError("reranker response must be a JSON object")
        scores = self._parse_scores(body, len(documents))
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        return scores, {
            "backend": "http",
            "model": self.model,
            "api_format": self.api_format,
            "pairs": len(documents),
            "elapsed_ms": elapsed_ms,
        }


class OnnxCrossEncoderReranker:
    """Local CPU ONNX Cross-Encoder Reranker (e.g. bge-reranker-v2-m3 quantized ONNX)."""

    def __init__(
        self,
        *,
        model_path: str | Path,
        tokenizer_path: str | Path,
        max_length: int = 512,
        batch_size: int = 16,
        max_pairs: int = 64,
    ):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        mpath = Path(model_path)
        tpath = Path(tokenizer_path)
        if not mpath.is_file() or not tpath.is_file():
            raise ValueError("ONNX reranker model_path and tokenizer_path must exist")
        self._tokenizer = Tokenizer.from_file(str(tpath))
        self._tokenizer.enable_truncation(max_length=int(max_length))
        self._tokenizer.enable_padding(length=None)
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = max(1, min(4, os.cpu_count() or 1))
        self._session = ort.InferenceSession(
            str(mpath), sess_options=opts, providers=["CPUExecutionProvider"]
        )
        self._input_names = {inp.name for inp in self._session.get_inputs()}
        self.batch_size = max(1, int(batch_size))
        self.max_pairs = max(1, int(max_pairs))
        self.identity = {
            "version": RERANKER_VERSION,
            "adapter": "onnx-cross-encoder-reranker-1",
            "model": mpath.name,
            "max_length": int(max_length),
            "max_pairs": self.max_pairs,
        }

    def score(self, query: str, documents: list[str]) -> tuple[np.ndarray, dict]:
        if not documents:
            return np.zeros((0,), dtype=np.float32), {"backend": "onnx", "pairs": 0, "elapsed_ms": 0.0}
        if len(documents) > self.max_pairs:
            raise PairBudgetError(f"reranker pair budget exceeded: {len(documents)} > {self.max_pairs}")
        started = time.perf_counter()
        all_scores: list[float] = []
        q_str = str(query or "")
        for offset in range(0, len(documents), self.batch_size):
            batch_docs = [str(d or "") for d in documents[offset : offset + self.batch_size]]
            encodings = self._tokenizer.encode_batch([(q_str, d) for d in batch_docs])
            ids = np.asarray([enc.ids for enc in encodings], dtype=np.int64)
            mask = np.asarray([enc.attention_mask for enc in encodings], dtype=np.int64)
            feeds = {"input_ids": ids, "attention_mask": mask}
            if "token_type_ids" in self._input_names:
                feeds["token_type_ids"] = np.asarray([enc.type_ids for enc in encodings], dtype=np.int64)
            logits = np.asarray(self._session.run(None, feeds)[0], dtype=np.float32)
            if logits.ndim == 2:
                logits = logits[:, -1] if logits.shape[1] == 2 else logits[:, 0]
            all_scores.extend(float(v) for v in logits.reshape(-1))
        scores = np.asarray(all_scores, dtype=np.float32)
        if scores.shape != (len(documents),) or not np.isfinite(scores).all():
            raise ValueError("invalid ONNX reranker logits")
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        return scores, {
            "backend": "onnx",
            "pairs": len(documents),
            "elapsed_ms": elapsed_ms,
        }


__all__ = [
    "RERANKER_VERSION",
    "DEFAULT_NIM_RERANK_URL",
    "DEFAULT_RERANK_MODEL",
    "HttpCrossEncoderReranker",
    "OnnxCrossEncoderReranker",
]
