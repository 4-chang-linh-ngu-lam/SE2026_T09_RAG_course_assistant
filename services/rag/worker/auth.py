"""Scoped internal API credentials with previous-secret rotation support."""

from __future__ import annotations

import hmac
import os

from fastapi import Header, HTTPException

from .secret_loader import runtime_secret


def require_scope(scope: str):
    if scope not in {"READ", "WRITE", "ADMIN"}:
        raise ValueError("unsupported API credential scope")

    def authorize(value: str = Header(default="", alias="X-Internal-Token")) -> str:
        local = os.environ.get("RAG_ENV", "local") == "local"
        name = f"RAG_API_{scope}_TOKEN"
        candidates = [
            runtime_secret(name),
            runtime_secret(f"{name}_PREVIOUS"),
        ]
        if local:
            candidates.extend(
                [
                    runtime_secret("RAG_API_TOKEN", "local-rag-token"),
                    runtime_secret("RAG_API_TOKEN_PREVIOUS"),
                ]
            )
        candidates = [candidate for candidate in candidates if candidate]
        if not candidates or any(
            not local and len(candidate) < 32 for candidate in candidates
        ):
            raise HTTPException(
                status_code=503, detail="internal authorization is unavailable"
            )
        if not value or not any(
            hmac.compare_digest(value, candidate) for candidate in candidates
        ):
            raise HTTPException(
                status_code=401, detail="invalid internal service token"
            )
        return scope

    return authorize
