"""Canonical JSON to Markdown projection (re-export of the shared implementation).

The implementation lives in ``idp/canonical/projection.py`` so the Document
service span locator and the AI index builder run byte-identical code. It is
loaded by file path: importing it as ``rag.idp...`` would execute the IDP
package ``__init__`` (absolute ``idp.*`` imports, OCR dependencies) that the AI
image does not need.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_MODULE_NAME = "lumi_canonical_projection"
_PATH = Path(__file__).resolve().parents[1] / "idp" / "canonical" / "projection.py"


def _load():
    module = sys.modules.get(_MODULE_NAME)
    if module is not None:
        return module
    spec = importlib.util.spec_from_file_location(_MODULE_NAME, _PATH)
    if spec is None or spec.loader is None:
        raise ImportError(f"canonical projection not found at {_PATH}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[_MODULE_NAME] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(_MODULE_NAME, None)
        raise
    return module


_projection = _load()
globals().update({k: v for k, v in vars(_projection).items() if not k.startswith("__")})

PROJECTION_VERSION: str = _projection.PROJECTION_VERSION
canonical_to_markdown = _projection.canonical_to_markdown
canonical_tutor_coverage = _projection.canonical_tutor_coverage
locate_spans_in_canonical = _projection.locate_spans_in_canonical
locate_spans_in_page_ranges = _projection.locate_spans_in_page_ranges

__all__ = [
    "PROJECTION_VERSION",
    "canonical_to_markdown",
    "canonical_tutor_coverage",
    "locate_spans_in_canonical",
    "locate_spans_in_page_ranges",
]
