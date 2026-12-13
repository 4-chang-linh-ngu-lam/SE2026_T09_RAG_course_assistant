"""Unit tests for Core's fail-closed RagApiClient integration."""

from __future__ import annotations

import json
import urllib.error
from types import SimpleNamespace

import pytest

from app.common.errors import AppError
from app.integrations.rag_client import RagApiClient


class _FakeResp:
    def __init__(self, payload: dict):
        self._data = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def read(self, _n=-1):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return False


def test_rag_api_client_fail_closed_and_success():
    with pytest.raises(AppError) as uncfg:
        RagApiClient(base_url="", read_token="")
    assert uncfg.value.status_code == 503

    client = RagApiClient(base_url="http://rag-api:8010", read_token="local-rag-token")

    # Empty authorized_document_ids -> 403 fail-closed before network call
    with pytest.raises(AppError) as empty_auth:
        client.query(
            tenant_id="t1",
            user_id="u1",
            class_id="c1",
            query="F=ma?",
            authorized_document_ids=[],
        )
    assert empty_auth.value.status_code == 403

    # Captures headers and forwards authorized_document_ids
    seen = {}

    def _open(req, timeout=60.0):
        seen["url"] = req.full_url
        seen["token"] = req.headers.get("X-internal-token")
        seen["body"] = json.loads(req.data.decode("utf-8"))
        return _FakeResp({"status": "answered", "answer": "a = F / m [S1]"})

    client._opener = SimpleNamespace(open=_open)
    res = client.query(
        tenant_id="school-1",
        user_id="student-1",
        class_id="class-10a",
        query="Định luật II Newton?",
        authorized_document_ids=["doc-1"],
        conversation_id="conv-1",
    )
    assert res["status"] == "answered"
    assert seen["url"] == "http://rag-api:8010/v1/query"
    assert seen["token"] == "local-rag-token"
    assert seen["body"]["authorized_document_ids"] == ["doc-1"]

    # Upstream 429 backpressure propagates cleanly as 429 AppError
    def _open_429(req, timeout=60.0):
        raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {}, None)

    client._opener = SimpleNamespace(open=_open_429)
    with pytest.raises(AppError) as overload:
        client.query(
            tenant_id="school-1",
            user_id="student-1",
            class_id="class-10a",
            query="test",
            authorized_document_ids=["doc-1"],
        )
    assert overload.value.status_code == 429
