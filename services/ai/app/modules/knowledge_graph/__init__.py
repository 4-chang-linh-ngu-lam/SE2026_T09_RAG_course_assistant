"""Public interface for the AI service Knowledge & Strategy Graph + SymPy module."""

from app.modules.knowledge_graph.service import (
    build_tutor_support_context,
    get_knowledge_graph,
    lookup_background_knowledge,
)

__all__ = [
    "build_tutor_support_context",
    "get_knowledge_graph",
    "lookup_background_knowledge",
]
