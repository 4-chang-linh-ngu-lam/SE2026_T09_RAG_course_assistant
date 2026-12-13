from __future__ import annotations

import pytest
from fastapi import HTTPException

from services.rag.worker.auth import require_scope


def test_scoped_credentials_and_previous_secret_rotation(monkeypatch):
    monkeypatch.setenv("RAG_ENV", "production")
    monkeypatch.setenv("RAG_API_READ_TOKEN", "r" * 32)
    monkeypatch.setenv("RAG_API_READ_TOKEN_PREVIOUS", "p" * 32)
    monkeypatch.setenv("RAG_API_WRITE_TOKEN", "w" * 32)

    assert require_scope("READ")("r" * 32) == "READ"
    assert require_scope("READ")("p" * 32) == "READ"
    with pytest.raises(HTTPException) as error:
        require_scope("WRITE")("r" * 32)
    assert error.value.status_code == 401


def test_non_local_authentication_fails_closed_when_scope_is_missing(monkeypatch):
    monkeypatch.setenv("RAG_ENV", "production")
    monkeypatch.setenv("RAG_API_TOKEN", "local-fallback-must-not-work")
    monkeypatch.delenv("RAG_API_ADMIN_TOKEN", raising=False)
    monkeypatch.delenv("RAG_API_ADMIN_TOKEN_PREVIOUS", raising=False)

    with pytest.raises(HTTPException) as error:
        require_scope("ADMIN")("local-fallback-must-not-work")
    assert error.value.status_code == 503


def test_mounted_secret_file(monkeypatch, tmp_path):
    secret = tmp_path / "read-token"
    secret.write_text("f" * 32, "utf-8")
    monkeypatch.setenv("RAG_ENV", "production")
    monkeypatch.setenv("RAG_API_READ_TOKEN_FILE", str(secret))
    monkeypatch.delenv("RAG_API_READ_TOKEN", raising=False)

    assert require_scope("READ")("f" * 32) == "READ"


def test_tls_configuration_requires_a_certificate_and_key(monkeypatch):
    from services.rag.worker.asgi import _tls_options

    monkeypatch.delenv("RAG_TLS_CERT_FILE", raising=False)
    monkeypatch.delenv("RAG_TLS_KEY_FILE", raising=False)
    assert _tls_options() == {}
    monkeypatch.setenv("RAG_TLS_CERT_FILE", "/run/secrets/api-cert")
    with pytest.raises(ValueError, match="configured together"):
        _tls_options()
    monkeypatch.setenv("RAG_TLS_KEY_FILE", "/run/secrets/api-key")
    options = _tls_options()
    assert options["ssl_certfile"] == "/run/secrets/api-cert"
    assert options["ssl_keyfile"] == "/run/secrets/api-key"


def test_empty_optional_secret_is_absent(monkeypatch):
    from services.rag.worker.secret_loader import runtime_secret

    monkeypatch.setenv("QDRANT_API_KEY", "")
    assert runtime_secret("QDRANT_API_KEY") is None
