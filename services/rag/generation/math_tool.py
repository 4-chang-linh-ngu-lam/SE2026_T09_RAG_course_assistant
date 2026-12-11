"""Safe, deterministic AST-based multi-step math calculator tool for Edu RAG.

Never uses Python ``eval()`` or ``exec()``. Parses expressions with
``ast.parse(..., mode="eval")`` against a strict whitelist of numeric
operators, constants, and math functions with tight bounds against DoS.
"""
from __future__ import annotations

import ast
import json
import math
import operator
import re

MATH_TOOL_VERSION = "idp-safe-ast-math-tool-1"

_MAX_EXPR_LEN = 256
_MAX_STEPS = 12
_MAX_ABS_RESULT = 1e100
_MAX_EXPONENT = 1000
_MAX_FACTORIAL = 100

_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
}
_UNARY_OPS = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}
_CONSTANTS = {
    "pi": math.pi,
    "e": math.e,
}


def _safe_factorial(n):
    if isinstance(n, bool) or not isinstance(n, (int, float)) or int(n) != n or n < 0 or n > _MAX_FACTORIAL:
        raise ValueError("factorial requires integer in 0..100")
    return math.factorial(int(n))


def _solve_quadratic(a, b, c):
    a, b, c = float(a), float(b), float(c)
    if a == 0:
        if b == 0:
            raise ValueError("degenerate_equation")
        return {"delta": None, "roots": [round(-c / b, 6)]}
    delta = b * b - 4.0 * a * c
    if delta < 0:
        return {"delta": round(delta, 6), "roots": []}
    if delta == 0:
        return {"delta": 0.0, "roots": [round(-b / (2.0 * a), 6)]}
    root_d = math.sqrt(delta)
    x1 = (-b + root_d) / (2.0 * a)
    x2 = (-b - root_d) / (2.0 * a)
    return {"delta": round(delta, 6), "roots": [round(x1, 6), round(x2, 6)]}


def _pct_change(old, new):
    old, new = float(old), float(new)
    if old == 0:
        raise ValueError("division_by_zero")
    return round((new - old) / old * 100.0, 6)


_FUNCTIONS = {
    "sqrt": math.sqrt,
    "abs": abs,
    "round": round,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "log": math.log,
    "log10": math.log10,
    "ln": math.log,
    "exp": math.exp,
    "min": min,
    "max": max,
    "gcd": lambda a, b: math.gcd(int(a), int(b)),
    "lcm": lambda a, b: math.lcm(int(a), int(b)),
    "factorial": _safe_factorial,
    "solve_quadratic": _solve_quadratic,
    "pct_change": _pct_change,
}

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,31}$")
_CALC_QUERY_CUE = re.compile(
    r"(?:\b(?:tính|giải phương trình|tìm x|tìm nghiệm|bằng bao nhiêu|tăng bao nhiêu|"
    r"giảm bao nhiêu|bao nhiêu phần trăm|gấp mấy lần|gấp bao nhiêu lần|"
    r"số mol|nồng độ mol|thể tích khí|gia tốc|cường độ dòng điện|điện trở tương đương|"
    r"calculate|compute|solve|how many percent)\b)",
    re.IGNORECASE,
)


def needs_math_tool(query: str) -> bool:
    """Return True when the query contains both numbers and a calculation cue."""
    if not isinstance(query, str) or not query.strip():
        return False
    has_digit = bool(re.search(r"\d", query))
    return has_digit and bool(_CALC_QUERY_CUE.search(query))


def _check_finite(value):
    if isinstance(value, dict):
        return value
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("non_numeric_result")
    if not math.isfinite(value) or abs(value) > _MAX_ABS_RESULT:
        raise ValueError("numeric_overflow")
    return value


def evaluate_expression(expr: str, env: dict | None = None):
    """Safely evaluate one mathematical expression via AST whitelist."""
    if not isinstance(expr, str) or not expr.strip() or len(expr) > _MAX_EXPR_LEN:
        raise ValueError("invalid_expression_length")
    # Support '^' as exponentiation only when unambiguous, and Vietnamese decimal commas are NOT auto-rewritten
    # so function argument commas stay intact.
    tree = ast.parse(expr.strip(), mode="eval")
    local_env = dict(env or {})

    def _eval(node):
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.Constant):
            if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
                raise ValueError("only_numeric_constants_allowed")
            return node.value
        if isinstance(node, ast.Name):
            if node.id in local_env:
                return local_env[node.id]
            if node.id in _CONSTANTS:
                return _CONSTANTS[node.id]
            raise ValueError(f"unknown_variable:{node.id}")
        if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
            return _check_finite(_UNARY_OPS[type(node.op)](_eval(node.operand)))
        if isinstance(node, ast.BinOp):
            left = _eval(node.left)
            right = _eval(node.right)
            if isinstance(node.op, ast.Pow):
                if isinstance(right, bool) or not isinstance(right, (int, float)) or abs(right) > _MAX_EXPONENT:
                    raise ValueError("exponent_out_of_bounds")
                return _check_finite(math.pow(left, right))
            if type(node.op) in _BIN_OPS:
                if isinstance(node.op, (ast.Div, ast.FloorDiv, ast.Mod)) and right == 0:
                    raise ValueError("division_by_zero")
                return _check_finite(_BIN_OPS[type(node.op)](left, right))
            raise ValueError("unsupported_operator")
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id not in _FUNCTIONS or node.keywords:
                raise ValueError("unsupported_function_call")
            args = [_eval(arg) for arg in node.args]
            return _check_finite(_FUNCTIONS[node.func.id](*args))
        raise ValueError(f"disallowed_ast_node:{type(node).__name__}")

    return _eval(tree)


def evaluate_steps(steps: list[dict]) -> dict:
    """Execute up to 12 ordered calculation steps deterministically."""
    if not isinstance(steps, list) or not 1 <= len(steps) <= _MAX_STEPS:
        raise ValueError("invalid_steps_count")
    env: dict[str, object] = {}
    trace: list[dict] = []
    for step in steps:
        if not isinstance(step, dict):
            raise ValueError("invalid_step_item")
        name = str(step.get("name", "")).strip()
        expr = str(step.get("expr", "")).strip()
        if not _IDENT_RE.fullmatch(name) or name in _CONSTANTS or name in _FUNCTIONS:
            raise ValueError(f"invalid_step_name:{name}")
        value = evaluate_expression(expr, env)
        if isinstance(value, float):
            value = round(value, 6)
            if value.is_integer():
                value = int(value)
        env[name] = value
        trace.append({"name": name, "expr": expr, "value": value})
    return {"results": env, "steps": trace}


_MATH_PLAN_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["needs_calculation", "steps"],
    "properties": {
        "needs_calculation": {"type": "boolean"},
        "steps": {
            "type": "array",
            "maxItems": 12,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["name", "expr"],
                "properties": {
                    "name": {"type": "string", "minLength": 1, "maxLength": 32},
                    "expr": {"type": "string", "minLength": 1, "maxLength": 256},
                },
            },
        },
    },
}


def plan_and_compute_math(query: str, evidence: list[dict], generator) -> dict:
    """Use the generator to extract calculation expressions, then compute via safe AST."""
    if not needs_math_tool(query) or not evidence:
        return {"status": "skipped", "reason": "not_math_query", "results": {}, "steps": [], "hint": ""}
    payload = {
        "question": query,
        "evidence": [{"id": e["id"], "text": e["text"][:1000]} for e in evidence[:6]],
    }
    messages = [
        {
            "role": "system",
            "content": (
                "Extract ordered numeric calculation steps needed to answer the student's question "
                "using ONLY formulas and values from the question and supplied evidence. "
                "If no numeric calculation is needed or values/formulas are missing, return "
                "{\"needs_calculation\": false, \"steps\": []}. "
                "Use valid Python math syntax with dot decimals (e.g. 24.79, not 24,79), "
                "operators + - * / **, and functions sqrt, abs, round, sin, cos, tan, log, log10, "
                "exp, solve_quadratic(a,b,c), pct_change(old,new). Each step has a valid identifier "
                "name and expr that may reference earlier step names. Return JSON only. /no_think"
            ),
        },
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]
    try:
        raw = generator.generate(messages, _MATH_PLAN_SCHEMA)
        if not isinstance(raw, dict) or raw.get("finish_reason") != "stop":
            return {"status": "failed", "reason": "plan_not_complete", "results": {}, "steps": [], "hint": ""}
        parsed = json.loads(raw["text"])
        if not parsed.get("needs_calculation") or not parsed.get("steps"):
            return {"status": "skipped", "reason": "planner_declined", "results": {}, "steps": [], "hint": ""}
        computed = evaluate_steps(parsed["steps"])
        lines = [f"- {s['name']} = {s['expr']} = {s['value']}" for s in computed["steps"]]
        hint = "Kết quả tính toán đã kiểm chứng bằng máy tính (dùng đúng số này, không tự nhẩm lại):\n" + "\n".join(lines)
        return {"status": "computed", "results": computed["results"], "steps": computed["steps"], "hint": hint}
    except Exception as exc:
        return {"status": "failed", "reason": str(exc)[:160], "results": {}, "steps": [], "hint": ""}


__all__ = [
    "MATH_TOOL_VERSION",
    "evaluate_expression",
    "evaluate_steps",
    "needs_math_tool",
    "plan_and_compute_math",
]
