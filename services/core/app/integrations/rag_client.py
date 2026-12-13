"""Fail-closed internal HTTP client for calling rag-api from Core."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from uuid import UUID

from app.common.config import settings
from app.common.errors import AppError


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        raise AppError(502, "RAG upstream redirect rejected")


class RagApiClient:
    """Calls ``rag-api`` on behalf of an already-authorized Core user."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        read_token: str | None = None,
        timeout_seconds: float | None = None,
    ):
        url = (base_url or settings.rag_api_url or "").strip().rstrip("/")
        token = read_token or (
            settings.rag_api_read_token.get_secret_value()
            if settings.rag_api_read_token is not None
            else ""
        )
        if not url or not token:
            raise AppError(503, "RAG serving integration is not configured")
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise AppError(503, "Invalid RAG_API_URL configuration")
        self.base_url = url
        self._token = token
        self.timeout_seconds = float(
            timeout_seconds if timeout_seconds is not None else settings.rag_api_timeout_seconds
        )
        self._opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), _NoRedirect()
        )

    def _headers(self, *, accept: str = "application/json") -> dict[str, str]:
        return {
            "X-Internal-Token": self._token,
            "Content-Type": "application/json",
            "Accept": accept,
        }

    def query(
        self,
        *,
        tenant_id: UUID | str,
        user_id: UUID | str,
        class_id: UUID | str,
        query: str,
        authorized_document_ids: list[str],
        conversation_id: str | None = None,
        scope_source_ids: list[str] | None = None,
    ) -> dict:
        if not authorized_document_ids:
            raise AppError(403, "No authorized class documents available")
        payload = {
            "tenant_id": str(tenant_id),
            "user_id": str(user_id),
            "class_id": str(class_id),
            "query": query,
            "conversation_id": conversation_id,
            "scope_source_ids": list(scope_source_ids or []),
            "authorized_document_ids": [str(d) for d in authorized_document_ids],
        }
        req = urllib.request.Request(
            f"{self.base_url}/v1/query",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=self._headers(),
            method="POST",
        )
        try:
            with self._opener.open(req, timeout=self.timeout_seconds) as resp:
                return json.loads(resp.read(2_000_000).decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code in {400, 403, 429, 503}:
                raise AppError(exc.code, f"RAG query rejected (HTTP {exc.code})") from None
            raise AppError(502, f"RAG upstream error (HTTP {exc.code})") from None
        except (OSError, TimeoutError, ValueError) as exc:
            raise AppError(503, f"RAG upstream unavailable ({type(exc).__name__})") from None

    def stream_query(
        self,
        *,
        tenant_id: UUID | str,
        user_id: UUID | str,
        class_id: UUID | str,
        query: str,
        authorized_document_ids: list[str],
        conversation_id: str | None = None,
        scope_source_ids: list[str] | None = None,
    ) -> Iterator[bytes]:
        if not authorized_document_ids:
            raise AppError(403, "No authorized class documents available")
        payload = {
            "tenant_id": str(tenant_id),
            "user_id": str(user_id),
            "class_id": str(class_id),
            "query": query,
            "conversation_id": conversation_id,
            "scope_source_ids": list(scope_source_ids or []),
            "authorized_document_ids": [str(d) for d in authorized_document_ids],
        }
        req = urllib.request.Request(
            f"{self.base_url}/v1/query/stream",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=self._headers(accept="text/event-stream"),
            method="POST",
        )
        try:
            resp = self._opener.open(req, timeout=self.timeout_seconds)
        except urllib.error.HTTPError as exc:
            if exc.code in {400, 403, 429, 503}:
                raise AppError(exc.code, f"RAG stream rejected (HTTP {exc.code})") from None
            raise AppError(502, f"RAG upstream error (HTTP {exc.code})") from None
        except (OSError, TimeoutError, ValueError) as exc:
            raise AppError(503, f"RAG upstream unavailable ({type(exc).__name__})") from None

        def _iter() -> Iterator[bytes]:
            try:
                yield from resp
            finally:
                resp.close()

        return _iter()
