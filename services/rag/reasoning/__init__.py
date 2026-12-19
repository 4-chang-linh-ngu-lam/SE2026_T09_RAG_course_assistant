"""General-purpose Test-Time Compute STEM Reasoning Harness."""
from __future__ import annotations

from rag.reasoning.harness import ReasoningHarnessResult, solve_with_reasoning_harness
from rag.reasoning.sandbox import SandboxResult, run_python_sandbox, validate_python_ast
from rag.reasoning.tir import TirTrajectoryResult, run_tir_trajectory
from rag.reasoning.verifier import (
    VerificationOutcome,
    are_answers_equivalent,
    verify_candidate_independently,
)

__all__ = [
    "ReasoningHarnessResult",
    "SandboxResult",
    "TirTrajectoryResult",
    "VerificationOutcome",
    "are_answers_equivalent",
    "run_python_sandbox",
    "run_tir_trajectory",
    "solve_with_reasoning_harness",
    "validate_python_ast",
    "verify_candidate_independently",
]
