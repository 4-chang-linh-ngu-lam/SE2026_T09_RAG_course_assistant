"""Independent SymPy Spec-Verifier and Symbolic Consensus utilities.

Never lets a solver grade its own work: the verifier reads ONLY the original
problem statement + a candidate's proposed object/answer, then writes an
independent Python/SymPy script asserting every single hypothesis of the problem.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from typing import Any

import sympy as sp

from rag.kg.sympy_solver import safe_parse_expr
from rag.reasoning.sandbox import SandboxResult, run_python_sandbox

_VERIFIER_SYSTEM = r"""Bạn là Trọng tài Kiểm chứng Độc lập (Independent Formal Verifier) cho Toán/STEM.
Bạn nhận được: (1) ĐỀ BÀI GỐC và (2) ỨNG VIÊN LỜI GIẢI (hàm số/tham số/đáp số đề xuất).
Nhiệm vụ: viết một đoạn mã Python/SymPy ĐỘC LẬP (<= 40 dòng, đã có sẵn `sp=sympy`, `math`, `fractions`, `itertools`) để kiểm tra TẤT CẢ mọi giả thiết của đề bài gốc bằng `assert`, KHÔNG bỏ sót bất kỳ phương trình hay điều kiện tích phân/đạo hàm nào!

Xuất đúng MỘT đối tượng JSON hợp lệ:
{
  "hypotheses": ["Danh sách ngắn từng giả thiết bắt buộc phải kiểm tra từ đề gốc"],
  "verify_code": "Mã Python/SymPy kiểm tra từng giả thiết bằng assert và tính lại đại lượng cần tìm. Dòng cuối in: print('VERIFIED_ANSWER:', sp.simplify(ans))"
}

QUY TẮC BẮT BUỘC:
1. Kiểm tra ĐẦY ĐỦ từng giả thiết độc lập (giá trị biên f(0), f(1), dấu đạo hàm f'(x)<0, MỌI phương trình tích phân, cực trị, giao điểm, tọa độ...). Nếu ứng viên thiếu hoặc sai bất kỳ 1 điều kiện nào, `assert` PHẢI fail!
2. Nếu ứng viên chỉ đưa ra đáp số mà không có hàm/tham số cụ thể và đề không xác định được duy nhất bằng số học, hãy kiểm tra tính hợp lệ trực tiếp từ hệ phương trình của đề gốc bằng SymPy.
3. Không dùng os, sys, open, eval, exec. Dùng sai số `abs(float(val - target)) < 1e-6` cho tích phân/số thực phức tạp nếu `sp.simplify(...) == 0` chậm."""

_VERIFIER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["hypotheses", "verify_code"],
    "properties": {
        "hypotheses": {
            "type": "array",
            "items": {"type": "string", "maxLength": 200},
            "maxItems": 10,
        },
        "verify_code": {"type": "string", "minLength": 1, "maxLength": 4000},
    },
}

_VERIFIED_RE = re.compile(r"VERIFIED_ANSWER\s*:\s*(.+)", re.IGNORECASE)
_NUM_STRIP_RE = re.compile(r"\s*\(≈[^)]*\)\s*$")


@dataclass(frozen=True)
class VerificationOutcome:
    passed: bool
    verified_answer: str
    failure_reason: str
    hypotheses: tuple[str, ...] = ()


def _strip_fence(text: str) -> str:
    clean = (text or "").strip()
    if clean.startswith("```"):
        clean = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", clean)
        clean = re.sub(r"\s*```$", "", clean)
    return clean.strip()


def _parse_json_lenient(text: str) -> dict[str, Any] | None:
    clean = _strip_fence(text)
    try:
        obj = json.loads(clean)
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        repaired = re.sub(r'(?<!\\)\\(?![\\/"bfnrtu])', r"\\\\", clean)
        try:
            obj = json.loads(repaired)
            return obj if isinstance(obj, dict) else None
        except json.JSONDecodeError:
            return None


def _clean_expr_str(raw: str) -> str:
    s = _NUM_STRIP_RE.sub("", (raw or "").strip())
    s = s.replace("−", "-").replace("·", "*").replace("×", "*")
    s = re.sub(r"^[^=]*=\s*", "", s) if "=" in s and not s.startswith(("x =", "y =", "m =")) else s
    s = s.replace("\\ln", "log").replace("ln(", "log(").replace("\\pi", "pi").replace("π", "pi")
    s = re.sub(r"\\sqrt\{([^{}]+)\}", r"sqrt(\1)", s)
    s = re.sub(r"\\d?frac\{([^{}]+)\}\{([^{}]+)\}", r"((\1)/(\2))", s)
    return s.strip().strip("$").strip()


def are_answers_equivalent(ans_a: str, ans_b: str) -> bool:
    """Return True if two math answers are symbolically or numerically equivalent."""
    ca = _clean_expr_str(ans_a)
    cb = _clean_expr_str(ans_b)
    if not ca or not cb:
        return False
    if re.sub(r"\s+", "", ca).lower() == re.sub(r"\s+", "", cb).lower():
        return True
    try:
        ea = safe_parse_expr(ca)
        eb = safe_parse_expr(cb)
        diff = sp.simplify(ea - eb)
        if diff == 0:
            return True
        va = complex(sp.N(ea))
        vb = complex(sp.N(eb))
        if abs(va.imag) < 1e-6 and abs(vb.imag) < 1e-6:
            if math.isfinite(va.real) and math.isfinite(vb.real):
                return abs(va.real - vb.real) <= 1e-5 * max(1.0, abs(va.real), abs(vb.real))
    except Exception:  # noqa: BLE001
        pass
    return False


def verify_candidate_independently(
    question: str,
    *,
    candidate_answer: str,
    candidate_summary: str = "",
    generator: Any,
    timeout_s: float = 15.0,
    sandbox_timeout_s: float = 4.0,
    blind: bool = False,
) -> VerificationOutcome:
    """Independently verify a candidate solution against EVERY hypothesis of *question*.

    When ``blind=True``, the verifier does NOT see ``candidate_summary`` or solver code
    to avoid confirmation bias on problem formalization/modeling errors.
    """
    if generator is None or not (question or "").strip():
        return VerificationOutcome(False, "", "missing_generator_or_question")

    if blind or not (candidate_summary or "").strip():
        user_prompt = (
            f"ĐỀ BÀI GỐC:\n{question.strip()}\n\n"
            f"ĐÁP SỐ CẦN KIỂM CHỨNG MÙ (KHÔNG CÓ CODE SOLVER):\n"
            f"- Đáp số ứng viên đề xuất: {candidate_answer}\n\n"
            "Hãy TỰ mô hình hóa lại bài toán từ đầu sát lời văn gốc (ưu tiên mô phỏng trực tiếp, "
            "duyệt toàn bộ trường hợp, quét lưới điểm / tích phân số từ bất đẳng thức gốc nếu là bài "
            "tổ hợp/xác suất/diện tích/hình học), viết verify_code với assert kiểm tra đủ mọi điều kiện "
            "đề bài và đối chiếu độc lập với đáp số ứng viên."
        )
    else:
        user_prompt = (
            f"ĐỀ BÀI GỐC:\n{question.strip()}\n\n"
            f"ỨNG VIÊN CẦN KIỂM CHỨNG ĐỘC LẬP:\n"
            f"- Đáp số ứng viên đề xuất: {candidate_answer}\n"
            f"- Tóm tắt hàm/tham số/hướng giải của ứng viên: {candidate_summary[:900]}\n\n"
            "Hãy viết verify_code kiểm tra ĐỦ 100% mọi giả thiết của đề bài gốc bằng assert rồi tính lại đáp số."
        )
    messages = [
        {"role": "system", "content": _VERIFIER_SYSTEM},
        {"role": "user", "content": user_prompt},
    ]
    try:
        raw = generator.generate(
            messages,
            _VERIFIER_SCHEMA,
            max_new_tokens=1536,
            timeout=timeout_s,
        )
        parsed = _parse_json_lenient(str(raw.get("text") or "")) if isinstance(raw, dict) else None
        if not isinstance(parsed, dict):
            return VerificationOutcome(False, "", "verifier_parse_failed")
    except Exception as exc:  # noqa: BLE001
        return VerificationOutcome(False, "", f"verifier_call_error:{type(exc).__name__}")

    hyps = tuple(str(h).strip() for h in (parsed.get("hypotheses") or []) if str(h).strip())
    code = str(parsed.get("verify_code") or "").strip()
    if not code:
        return VerificationOutcome(False, "", "verifier_empty_code", hyps)

    sb: SandboxResult = run_python_sandbox(code, timeout_s=sandbox_timeout_s)
    if not sb.ok:
        return VerificationOutcome(
            False,
            "",
            sb.stderr or "verifier_sandbox_failed",
            hyps,
        )

    m = _VERIFIED_RE.search(sb.stdout or "")
    v_ans = m.group(1).strip() if m else ""
    if not v_ans:
        lines = [ln.strip() for ln in (sb.stdout or "").splitlines() if ln.strip()]
        v_ans = lines[-1][:200] if lines else ""

    if v_ans and candidate_answer and not are_answers_equivalent(v_ans, candidate_answer):
        return VerificationOutcome(
            False,
            v_ans,
            f"answer_mismatch: candidate={candidate_answer!r} vs verified={v_ans!r}",
            hyps,
        )

    return VerificationOutcome(True, v_ans or candidate_answer, "", hyps)
