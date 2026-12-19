"""General-purpose STEM Reasoning Harness (PAL + Sandbox Self-Correction).

Zero problem-specific hardcoding: applies universal mathematical problem-solving
heuristics (degrees of freedom, invariance, hypothesis assertion) and executes
generated Python/SymPy verification code in an isolated subprocess sandbox,
with automatic 1-turn self-correction when assertions or code fail.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from typing import Any

from rag.reasoning.sandbox import SandboxResult, run_python_sandbox

_REASONER_SYSTEM = r"""Bạn là bộ máy suy luận toán học & STEM chính xác tuyệt đối (dùng nội bộ phía server để kiểm chứng, KHÔNG nói chuyện trực tiếp với học sinh).
Xuất đúng MỘT đối tượng JSON hợp lệ (không bọc markdown ```):
{
  "analysis": "Nháp suy luận toán học NGẮN GỌN, chặt chẽ từng bước (<= 10 dòng, đi thẳng vào quan hệ/bất biến chính, không dài dòng)",
  "python_code": "Đoạn mã Python/SymPy ngắn (<= 35 dòng, đã import sẵn sp=sympy, math, fractions, itertools) để KIỂM CHỨNG giả thiết bằng assert và TÍNH ĐÁP SỐ chính xác. Bỏ trống nếu câu hỏi thuần chứng minh định tính.",
  "strategy": "2–3 câu tóm tắt phương pháp giải ngắn gọn, đẹp nhất chuẩn chương trình phổ thông (KHÔNG dùng cách thử số brute-force làm phương pháp giảng, chỉ nêu phương pháp giải tích/đại số/hình học tổng quát)",
  "answer": "Đáp số rút gọn chính xác nhất (vd: 3*ln(2), 9/2, x = 2)"
}

NGUYÊN TẮC SUY LUẬN TỔNG QUÁT (KHÔNG BỊA SỐ):
1. PHÂN TÍCH BẬC TỰ DO & BẤT BIẾN:
   - Nếu số ẩn/tham số tự do nhiều hơn số phương trình giả thiết (vd 3 hệ số a, b, c nhưng chỉ cho 2 giá trị cực trị), kết quả chắc chắn BẤT BIẾN theo tham số thừa.
   - Hãy tìm quan hệ tổng quát (đạo hàm, phép đặt ẩn phụ, tách phân thức, đối xứng, biến đổi tương đương) trong "analysis".
   - Đồng thời trong "python_code", có thể giải biểu tượng trực tiếp HOẶC chọn 1 bộ tham số cụ thể thỏa mãn ĐÚNG 100% giả thiết để kiểm chứng độc lập bằng SymPy!
2. BẮT BUỘC KIỂM TRA NGƯỢC GIẢ THIẾT (ASSERT):
   - Trong "python_code", MỌI tham số chọn thử hoặc nghiệm tìm được PHẢI qua `assert` khớp chính xác với mọi điều kiện của đề (vd hàm có đúng 2 điểm cực trị với giá trị cực trị đúng bằng số đề cho; giao điểm đúng bằng số đề cho; điều kiện xác định thỏa mãn).
   - Nếu `assert` thất bại, hệ thống sẽ báo lỗi để bạn sửa lại hướng suy luận.
3. KẾT QUẢ PYTHON RÕ RÀNG:
   - Dòng cuối của "python_code" luôn in: `print("VERIFIED_ANSWER:", sp.simplify(ans))` và (nếu là số thực) `print("NUMERIC:", float(sp.N(ans)))`.
   - Tuyệt đối không dùng thư viện hệ thống (os, sys, open, eval, exec). Chỉ dùng sympy (sp), math, fractions, itertools, statistics, decimal."""

_REASONER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["analysis", "python_code", "strategy", "answer"],
    "properties": {
        "analysis": {"type": "string", "minLength": 1, "maxLength": 6000},
        "python_code": {"type": "string", "maxLength": 4000},
        "strategy": {"type": "string", "minLength": 1, "maxLength": 1200},
        "answer": {"type": "string", "maxLength": 400},
    },
}

_VERIFIED_LINE_RE = re.compile(r"VERIFIED_ANSWER\s*:\s*(.+)", re.IGNORECASE)
_NUMERIC_LINE_RE = re.compile(r"NUMERIC\s*:\s*(.+)", re.IGNORECASE)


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
        # Repair unescaped LaTeX backslashes (e.g. \frac, \ln, \int) inside JSON strings
        repaired = re.sub(r'(?<!\\)\\(?![\\/"bfnrtu])', r"\\\\", clean)
        try:
            obj = json.loads(repaired)
            return obj if isinstance(obj, dict) else None
        except json.JSONDecodeError:
            return None


def _extract_verified_answer(stdout: str) -> str:
    m = _VERIFIED_LINE_RE.search(stdout or "")
    if m:
        ans = m.group(1).strip()
        m_num = _NUMERIC_LINE_RE.search(stdout or "")
        if m_num:
            num = m_num.group(1).strip()
            if num and num not in ans:
                return f"{ans} (≈ {num})"
        return ans
    lines = [ln.strip() for ln in (stdout or "").splitlines() if ln.strip()]
    return lines[-1][:200] if lines else ""


@dataclass(frozen=True)
class ReasoningHarnessResult:
    verified: bool
    answer: str
    strategy: str
    analysis: str
    sandbox_stdout: str
    attempts: int
    elapsed_ms: float

    def format_internal_context(self) -> str:
        """Format verified strategy + hidden answer for Tutor Presenter (NEVER shown directly)."""
        if not self.verified:
            return (
                "[SUY LUẬN & KIỂM CHỨNG NỘI BỘ (CHƯA XÁC MINH ĐƯỢC ĐÁP SỐ)] "
                "Hệ thống đã thử suy luận và kiểm chứng bằng Python/SymPy nhưng CHƯA xác nhận chắc chắn được đáp số cuối cùng. "
                "QUY TẮC TRUNG THỰC: TUYỆT ĐỐI KHÔNG tự bịa bước biến đổi hay dẫn học sinh theo hướng chưa chắc chắn; "
                "chỉ gợi mở nguyên lý chung an toàn và nói thẳng với học sinh rằng bài này nâng cao, cần cùng em kiểm tra từng bước hoặc hỏi thêm giáo viên nếu cần."
            )
        if not self.strategy and not self.answer:
            return ""
        lines = ["[SUY LUẬN & KIỂM CHỨNG NỘI BỘ (ĐÃ KIỂM CHỨNG PYTHON/SYMPY) — CHỈ DÙNG ĐỂ ĐỊNH HƯỚNG, CẤM LỘ ĐÁP SỐ RA CLAIMS]"]
        if self.strategy:
            lines.append(f"- Chiến lược giải chuẩn (dùng để gợi mở học sinh): {self.strategy}")
        if self.answer:
            lines.append(f"- Đáp số kiểm chứng (CHỈ ghi vào hidden_answer, TUYỆT ĐỐI KHÔNG viết vào claims): {self.answer}")
        return "\n".join(lines)


def solve_with_reasoning_harness(
    question: str,
    *,
    generator: Any,
    kg_context: str = "",
    max_attempts: int = 2,
    timeout_s: float = 18.0,
    sandbox_timeout_s: float = 3.5,
) -> ReasoningHarnessResult | None:
    """Run free-form math reasoning + AST-sandboxed Python/SymPy verification with self-correction."""
    if generator is None or not (question or "").strip():
        return None

    t0 = time.perf_counter()
    deadline = t0 + timeout_s
    user_msg = f"Bài toán cần giải và kiểm chứng:\n{question.strip()}"
    if kg_context:
        user_msg += f"\n\nKiến thức nền tham khảo (CTGDPT 2018):\n{kg_context[:900]}"

    messages: list[dict[str, str]] = [
        {"role": "system", "content": _REASONER_SYSTEM},
        {"role": "user", "content": user_msg},
    ]

    last_analysis = ""
    last_strategy = ""
    last_answer = ""
    last_stdout = ""
    attempts = 0

    for attempt in range(1, max(1, max_attempts) + 1):
        rem = deadline - time.perf_counter()
        if rem < 2.5:
            break
        attempts = attempt
        try:
            gen_kwargs: dict[str, Any] = {
                "max_new_tokens": 5120,
                "timeout": min(rem, 85.0),
            }
            if getattr(generator, "output_ceiling", 0) >= 5120:
                gen_kwargs["enable_thinking"] = True
            else:
                gen_kwargs["max_new_tokens"] = 1536
            raw = generator.generate(
                messages,
                _REASONER_SCHEMA,
                **gen_kwargs,
            )
            text = raw.get("text") if isinstance(raw, dict) else ""
            parsed = _parse_json_lenient(str(text or ""))
            if not isinstance(parsed, dict):
                continue
        except Exception:  # noqa: BLE001
            break

        last_analysis = str(parsed.get("analysis") or "").strip()
        code = str(parsed.get("python_code") or "").strip()
        last_strategy = str(parsed.get("strategy") or "").strip()
        last_answer = str(parsed.get("answer") or "").strip()

        if not code:
            return ReasoningHarnessResult(
                verified=False,
                answer=last_answer,
                strategy=last_strategy,
                analysis=last_analysis,
                sandbox_stdout="",
                attempts=attempts,
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            )

        sb: SandboxResult = run_python_sandbox(code, timeout_s=sandbox_timeout_s)
        if sb.ok and sb.stdout:
            verified_ans = _extract_verified_answer(sb.stdout) or last_answer
            return ReasoningHarnessResult(
                verified=True,
                answer=verified_ans,
                strategy=last_strategy,
                analysis=last_analysis,
                sandbox_stdout=sb.stdout,
                attempts=attempts,
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            )

        # Self-correction feedback loop: feed exact assertion/runtime failure back to LLM
        last_stdout = sb.stdout
        err_detail = sb.stderr or "Code ran with empty stdout (forgot print('VERIFIED_ANSWER:', ...))"
        messages.append({"role": "assistant", "content": json.dumps(parsed, ensure_ascii=False)})
        messages.append(
            {
                "role": "user",
                "content": (
                    f"Đoạn mã kiểm chứng vừa chạy THẤT BẠI ở lần {attempt}:\n"
                    f"STDERR/LỖI:\n{err_detail[:800]}\n"
                    f"STDOUT:\n{sb.stdout[:400]}\n\n"
                    "Hãy kiểm tra lại giả thuyết toán học (đặc biệt nếu AssertionError nghĩa là bộ tham số/công thức trước đó SAI giả thiết đề bài!), "
                    "suy luận lại hướng đúng và viết lại python_code sạch hơn để kiểm chứng."
                ),
            }
        )

    if last_strategy or last_answer:
        return ReasoningHarnessResult(
            verified=False,
            answer=last_answer,
            strategy=last_strategy,
            analysis=last_analysis,
            sandbox_stdout=last_stdout,
            attempts=attempts,
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
        )
    return None
