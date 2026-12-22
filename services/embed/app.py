"""Lightweight local OpenAI-compatible ONNX Embedding Service (FastEmbed)."""
from __future__ import annotations

import os
import time
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException
from fastembed import TextEmbedding
from pydantic import BaseModel

MODEL_NAME = os.environ.get("EMBED_MODEL", "intfloat/multilingual-e5-large").strip()
CACHE_DIR = os.environ.get("EMBED_CACHE_DIR", "/var/lib/lumi-embed-cache").strip()
THREADS = int(os.environ.get("EMBED_THREADS", "4"))

_model: TextEmbedding | None = None
_dim: int = 0


def _get_model() -> TextEmbedding:
    global _model, _dim
    if _model is None:
        t0 = time.perf_counter()
        _model = TextEmbedding(
            model_name=MODEL_NAME,
            cache_dir=CACHE_DIR,
            threads=THREADS,
        )
        # Warm up and measure exact vector dimension
        probe = next(_model.embed(["warmup"]))
        _dim = len(probe)
        print(
            f"embed_service_ready model={MODEL_NAME} dim={_dim} "
            f"threads={THREADS} load_s={time.perf_counter() - t0:.2f}",
            flush=True,
        )
    return _model


@asynccontextmanager
async def lifespan(_app: FastAPI):
    _get_model()
    yield


app = FastAPI(title="Lumi Local Embedding Service", lifespan=lifespan)


class EmbeddingRequest(BaseModel):
    model: str | None = None
    input: str | list[str]
    input_type: str | None = None
    encoding_format: str | None = None


@app.get("/health")
def health() -> dict[str, Any]:
    _get_model()
    return {"status": "ok", "model": MODEL_NAME, "dimension": _dim}


@app.post("/v1/embeddings")
def create_embeddings(req: EmbeddingRequest) -> dict[str, Any]:
    texts = [req.input] if isinstance(req.input, str) else list(req.input)
    if not texts:
        raise HTTPException(status_code=400, detail="input must be non-empty")

    model = _get_model()
    role = (req.input_type or "").strip().lower()

    # For E5 models, avoid double-prefixing if caller already added "query: " or "passage: "
    if role == "query" and not all(t.startswith("query: ") for t in texts):
        vecs = list(model.query_embed(texts))
    elif role == "passage" and not all(t.startswith("passage: ") for t in texts):
        vecs = list(model.passage_embed(texts))
    else:
        vecs = list(model.embed(texts))

    data = [
        {"object": "embedding", "index": i, "embedding": [float(v) for v in vec]}
        for i, vec in enumerate(vecs)
    ]
    return {
        "object": "list",
        "model": req.model or MODEL_NAME,
        "data": data,
        "usage": {"prompt_tokens": sum(len(t.split()) for t in texts), "total_tokens": sum(len(t.split()) for t in texts)},
    }
