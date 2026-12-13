"""Cross-encoder pair budget contract and lazy HTTP reranker export."""

from __future__ import annotations


class PairBudgetError(ValueError):
    """A complete query/passage pair exceeds the configured model input cap."""


def __getattr__(name: str):
    if name == "HttpCrossEncoderReranker":
        from .http_reranking import HttpCrossEncoderReranker

        return HttpCrossEncoderReranker
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
