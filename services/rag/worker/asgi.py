"""Uvicorn entry point with optional mounted TLS certificates."""

from __future__ import annotations

import os

import uvicorn

from .secret_loader import runtime_secret


def _tls_options() -> dict:
    certificate = os.environ.get("RAG_TLS_CERT_FILE")
    key = os.environ.get("RAG_TLS_KEY_FILE")
    if bool(certificate) != bool(key):
        raise ValueError(
            "RAG_TLS_CERT_FILE and RAG_TLS_KEY_FILE must be configured together"
        )
    if not certificate:
        return {}
    return {
        "ssl_certfile": certificate,
        "ssl_keyfile": key,
        "ssl_keyfile_password": runtime_secret("RAG_TLS_KEY_PASSWORD"),
    }


def main() -> None:
    uvicorn.run(
        "services.rag.routes:app",
        host="0.0.0.0",
        port=8010,
        workers=1,
        proxy_headers=False,
        **_tls_options(),
    )


if __name__ == "__main__":
    main()
