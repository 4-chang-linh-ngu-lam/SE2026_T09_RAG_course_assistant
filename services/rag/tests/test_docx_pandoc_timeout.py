"""DOCX conversion runs pandoc with a deadline instead of hanging the worker."""

from __future__ import annotations

import subprocess
import sys
import types

import pytest

from idp.backends.native import docx


def test_pandoc_timeout_raises_instead_of_hanging(monkeypatch, tmp_path):
    fake = types.SimpleNamespace(get_pandoc_path=lambda: "pandoc")
    monkeypatch.setitem(sys.modules, "pypandoc", fake)
    monkeypatch.setenv("IDP_PANDOC_TIMEOUT_SECONDS", "15")
    seen = {}

    def slow(cmd, **kwargs):
        seen.update(kwargs)
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    monkeypatch.setattr(docx.subprocess, "run", slow)
    with pytest.raises(RuntimeError, match="timed out"):
        docx._pandoc_json_file(tmp_path / "a.docx", tmp_path / "assets")
    assert seen["timeout"] == 15.0


def test_pandoc_failure_is_reported(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "pypandoc", types.SimpleNamespace(get_pandoc_path=lambda: "pandoc"))
    monkeypatch.setattr(
        docx.subprocess,
        "run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 64, b"", b"unknown reader"),
    )
    with pytest.raises(RuntimeError, match="unknown reader"):
        docx._pandoc_json_file(tmp_path / "a.docx", tmp_path / "assets")
