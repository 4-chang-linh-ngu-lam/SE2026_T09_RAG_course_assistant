"""Canonical→Markdown projection shared with the AI index builder.

The AI service indexes the Markdown produced by ``idp/canonical/projection.py``
and sends character spans back; this service resolves them with the very same
file. It is loaded by path (``IDP_PACKAGE_PATH``/``idp`` in the image, the
monorepo ``services/rag`` checkout otherwise) instead of importing ``idp`` so the
API process does not pull in the OCR stack. A missing file fails at import:
locating citations with a different projection would silently pick wrong pages.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

_MODULE_NAME = "lumi_canonical_projection"
_RELATIVE = Path("idp") / "canonical" / "projection.py"


def _candidates() -> list[Path]:
    roots: list[Path] = []
    configured = os.environ.get("IDP_PACKAGE_PATH")
    if configured:
        roots.append(Path(configured))
    roots.append(Path(__file__).resolve().parents[4] / "rag")
    return [root / _RELATIVE for root in roots]


def _load():
    module = sys.modules.get(_MODULE_NAME)
    if module is not None:
        return module
    path = next((candidate for candidate in _candidates() if candidate.is_file()), None)
    if path is None:
        raise ImportError("shared canonical projection (idp/canonical/projection.py) not found")
    spec = importlib.util.spec_from_file_location(_MODULE_NAME, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load canonical projection from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[_MODULE_NAME] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(_MODULE_NAME, None)
        raise
    return module


_projection = _load()

PROJECTION_VERSION: str = _projection.PROJECTION_VERSION
SKIPPED_BLOCK_TYPES: frozenset[str] = _projection.SKIPPED_BLOCK_TYPES
canonical_to_markdown = _projection.canonical_to_markdown
canonical_tutor_coverage = _projection.canonical_tutor_coverage
locate_spans_in_canonical = _projection.locate_spans_in_canonical
locate_spans_in_page_ranges = _projection.locate_spans_in_page_ranges
raw_block_readable_text = _projection.raw_block_readable_text

__all__ = [
    "PROJECTION_VERSION",
    "SKIPPED_BLOCK_TYPES",
    "canonical_to_markdown",
    "canonical_tutor_coverage",
    "locate_spans_in_canonical",
    "locate_spans_in_page_ranges",
    "raw_block_readable_text",
]
