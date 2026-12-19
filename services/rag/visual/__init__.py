"""Dual-Target Visual Blocks v1 engine, shared validation contracts, and Tutor Visual Chat widgets.

Pure-stdlib contract and chemistry dictionary/SMILES helpers import eagerly without
third-party dependencies; SymPy-backed ``math_engine`` and interactive Tutor Visual Chat
widgets resolve lazily via PEP 562 ``__getattr__`` so lightweight contract callers
never fail when ``sympy`` is not installed.
"""

from __future__ import annotations

from .chem_engine import (
    CHEM_DICTIONARY,
    build_chem_structure_block,
    chem_facts,
    describe_chem_facts,
    normalize_formula,
)
from .contract import (
    VISUAL_ENGINE_NAME,
    VISUAL_ENGINE_VERSION,
    VISUAL_KINDS,
    VISUAL_ORIGINS,
    VISUAL_PLACEMENTS,
    VISUAL_SCHEMA_VERSION,
    VisualContractError,
    compute_spec_hash,
    normalize_plot_view,
    public_visual_block,
    validate_visual_block,
)
from .rebuild import rebuild_visual_block
from .table_engine import build_manual_variation_table_block, table_facts

_LAZY_MATH_EXPORTS = frozenset(
    {
        "build_function_plot_block",
        "build_variation_table_block",
        "describe_function_facts",
        "function_facts",
        "function_variants",
        "parse_safe_math_expr",
        "verify_math_visual_claim",
    }
)

_LAZY_WIDGET_SPEC_EXPORTS = frozenset(
    {
        "VisualWidgetPayload",
        "build_sandbox_html",
        "render_variation_table_html",
        "validate_visual_code_safety",
    }
)


def __getattr__(name: str):
    if name in _LAZY_MATH_EXPORTS:
        from . import math_engine

        return getattr(math_engine, name)
    if name in _LAZY_WIDGET_SPEC_EXPORTS:
        from . import spec

        return getattr(spec, name)
    if name == "generate_visual_widget":
        from . import generator

        return generator.generate_visual_widget
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "CHEM_DICTIONARY",
    "VISUAL_ENGINE_NAME",
    "VISUAL_ENGINE_VERSION",
    "VISUAL_KINDS",
    "VISUAL_ORIGINS",
    "VISUAL_PLACEMENTS",
    "VISUAL_SCHEMA_VERSION",
    "VisualContractError",
    "VisualWidgetPayload",
    "build_chem_structure_block",
    "build_function_plot_block",
    "build_manual_variation_table_block",
    "build_sandbox_html",
    "build_variation_table_block",
    "chem_facts",
    "compute_spec_hash",
    "describe_chem_facts",
    "describe_function_facts",
    "function_facts",
    "function_variants",
    "generate_visual_widget",
    "normalize_formula",
    "normalize_plot_view",
    "parse_safe_math_expr",
    "public_visual_block",
    "rebuild_visual_block",
    "render_variation_table_html",
    "table_facts",
    "validate_visual_block",
    "validate_visual_code_safety",
    "verify_math_visual_claim",
]
