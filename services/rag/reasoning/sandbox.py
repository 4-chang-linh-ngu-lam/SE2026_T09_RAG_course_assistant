"""Hardened AST-validated Python + SymPy subprocess sandbox for math/STEM reasoning."""
from __future__ import annotations

import ast
import subprocess
import sys
import time
from dataclasses import dataclass

ALLOWED_MODULES: frozenset[str] = frozenset(
    {
        "sympy",
        "math",
        "cmath",
        "fractions",
        "decimal",
        "itertools",
        "functools",
        "statistics",
        "collections",
        "numpy",
    }
)

_FORBIDDEN_NAMES: frozenset[str] = frozenset(
    {
        "open",
        "exec",
        "eval",
        "compile",
        "__import__",
        "input",
        "breakpoint",
        "globals",
        "locals",
        "vars",
        "dir",
        "getattr",
        "setattr",
        "delattr",
        "type",
        "object",
        "memoryview",
    }
)

_FORBIDDEN_ATTR_PREFIX = "__"


@dataclass(frozen=True)
class SandboxResult:
    ok: bool
    stdout: str
    stderr: str
    elapsed_ms: float
    violations: tuple[str, ...] = ()


def validate_python_ast(code: str) -> list[str]:
    """Statically validate that *code* only uses safe math/SymPy constructs."""
    if not code or not isinstance(code, str):
        return ["empty_code"]
    if len(code) > 8000:
        return ["code_too_large"]
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return [f"syntax_error: {exc.msg} (line {exc.lineno})"]

    violations: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".", 1)[0]
                if root not in ALLOWED_MODULES:
                    violations.append(f"forbidden_import:{root}")
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".", 1)[0]
            if root not in ALLOWED_MODULES:
                violations.append(f"forbidden_import:{root}")
        elif isinstance(node, ast.Name):
            if node.id in _FORBIDDEN_NAMES or node.id.startswith(_FORBIDDEN_ATTR_PREFIX):
                violations.append(f"forbidden_name:{node.id}")
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith(_FORBIDDEN_ATTR_PREFIX):
                violations.append(f"forbidden_attr:{node.attr}")
    return violations


def run_python_sandbox(code: str, *, timeout_s: float = 3.5) -> SandboxResult:
    """Execute AST-validated Python/SymPy code in an isolated subprocess with hard timeout."""
    t0 = time.perf_counter()
    violations = validate_python_ast(code)
    if violations:
        return SandboxResult(
            ok=False,
            stdout="",
            stderr="Blocked by sandbox policy: " + ", ".join(violations),
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            violations=tuple(violations),
        )

    # Prepend clean UTF-8 + sympy convenience import without exposing unsafe builtins
    preamble = (
        "import math, fractions, itertools\n"
        "import sympy as sp\n"
    )
    script = preamble + "\n" + code

    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-c", script],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            encoding="utf-8",
            errors="replace",
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        stdout = (proc.stdout or "").strip()[:2000]
        stderr = (proc.stderr or "").strip()[:1500]
        return SandboxResult(
            ok=proc.returncode == 0,
            stdout=stdout,
            stderr=stderr,
            elapsed_ms=elapsed_ms,
        )
    except subprocess.TimeoutExpired:
        return SandboxResult(
            ok=False,
            stdout="",
            stderr=f"TimeoutError: script exceeded {timeout_s:.1f}s limit",
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
        )
    except Exception as exc:  # noqa: BLE001
        return SandboxResult(
            ok=False,
            stdout="",
            stderr=f"SandboxError: {type(exc).__name__}: {exc}",
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
        )
