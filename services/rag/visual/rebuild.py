"""Re-derive what a stored visual block draws from its spec (engine-side integrity check).

``spec_hash`` binds ``spec`` but not ``computed``, and ``computed`` is what web and print draw.
Where the engine is available (the AI service), a block coming back from a client is rebuilt
from its spec so the drawn figure is the one the answer checks read.
"""
from __future__ import annotations

from typing import Any

from .contract import VisualContractError, validate_visual_block

_BUILDERS = {
    "variation_table": "build_variation_table_block",
    "function_plot": "build_function_plot_block",
    "chem_structure": "build_chem_structure_block",
}


def rebuild_visual_block(block: object) -> dict[str, Any]:
    """The block rebuilt by the current engine from its own ``spec``.

    Envelope fields the teacher owns (id, origin, placement, option_id, caption, alt) are kept;
    ``computed``, ``engine`` and ``spec_hash`` come from the engine. A block without a spec, or
    whose spec no longer builds, raises ``VisualContractError`` (fail closed). Raises
    ``ImportError`` when the math engine (SymPy) is not installed.
    """
    clean = validate_visual_block(block, require_spec=True)
    kind = clean["kind"]
    if kind == "chem_structure":
        from . import chem_engine as engine
    else:
        from . import math_engine as engine  # loads SymPy on first use
    builder = getattr(engine, _BUILDERS[kind])
    try:
        rebuilt = builder(
            clean["spec"],
            block_id=clean["id"],
            caption=clean["caption"],
            origin=clean["origin"],
            placement=clean["placement"],
            alt=clean["alt"],
        )
    except (TypeError, ArithmeticError, NotImplementedError) as exc:
        raise VisualContractError("visual_spec_does_not_build") from exc
    if "option_id" in clean:
        rebuilt["option_id"] = clean["option_id"]
    return validate_visual_block(rebuilt, require_spec=True)
