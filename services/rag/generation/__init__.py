"""Local generation adapters and answer-contract validation."""

from .vi_mrc_reader import VI_MRC_ANSWER_VERSION, VI_MRC_READER_VERSION, ViMrcReader
from .rag_generation import BudgetOnlyGenerator
from .reasoning_ops import (
    REASONING_OPERATOR_VERSION,
    is_explicit_age_comparison,
    localize_boolean_answer,
    solve_explicit_age_comparison,
    solve_source_bound_multifact,
)

__all__ = [
    "BudgetOnlyGenerator", "VI_MRC_ANSWER_VERSION", "VI_MRC_READER_VERSION", "ViMrcReader",
    "REASONING_OPERATOR_VERSION", "is_explicit_age_comparison",
    "localize_boolean_answer", "solve_explicit_age_comparison",
    "solve_source_bound_multifact",
]
