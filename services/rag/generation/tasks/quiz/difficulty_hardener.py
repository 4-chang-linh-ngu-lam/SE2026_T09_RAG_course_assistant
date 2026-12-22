"""Shortcut Breaker: template-free VDC escalation by attacking a seed's easiest step.

1. ``attack_shortcut`` reads an ~8pt problem + solution and pinpoints the exact
   shortcut that lets an 8pt student collapse it quickly.
2. ``break_shortcut`` asks the model (at higher temperature, with NO hardcoded
   math templates) to invent ONE natural twist that invalidates that shortcut,
   then verifies via Python/SymPy that the new answer genuinely diverges from
   the old shortcut answer (``NAIVE_ANSWER != VERIFIED_ANSWER``).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from rag.reasoning.sandbox import run_python_sandbox

from .insight_gen import (
    GeneratedCandidate,
    _extract_verified_stdout,
    _parse_json_payload,
    _sanitize_math_text,
)

_ATTACK_SYSTEM = """Bạn là phản biện đề thi Toán THPT mức 9.5–10 điểm.
Đọc [ĐỀ BÀI] và [LỜI GIẢI] của một câu mức ~7–8 điểm.
Chỉ trả lời ĐÚNG 1 khối JSON bọc trong ```json ... ```:
{
  "shortcut": "1-2 câu chỉ thẳng ĐÚNG ĐƯỜNG TẮT / bước dễ nhất khiến học sinh 8.0 điểm giải gọn bài này",
  "why_too_easy": "1 câu ngắn giải thích vì sao học sinh chưa cần tư duy sâu vẫn làm được"
}"""

_BREAK_SYSTEM = r"""Bạn là chuyên gia sáng tạo đề thi Toán THPT mức **9.5–10 điểm (chặn 10)**.
Bạn sẽ nhận 1 bài nền đẹp (~7–8 điểm) và **ĐÚNG ĐƯỜNG TẮT** mà học sinh 8.0 điểm đang dùng để ăn gọn bài đó.

NHIỆM VỤ:
- Tự nghĩ **1 thay đổi TỰ NHIÊN, ĐẸP, ĐỘC ĐÁO** để **làm gãy đúng đường tắt đó** (KHÔNG rập khuôn, KHÔNG bắt buộc tham số hóa `n` hay bất đẳng thức).
- **KHÔNG** chỉ tăng số cơ học (20→40, 12→20).
- **KHÔNG** nhồi công thức trung gian vào đề bài; nhưng BẮT BUỘC **định nghĩa tường minh hàm mục tiêu** (vd `F(M) = ...`), **liệt kê đủ mọi dữ kiện** (nếu nói "biết 15 giá trị" thì phải ghi đủ cả 15 giá trị), và dùng **miền đóng (`≥`/`≤`)** nếu hỏi giá trị nhỏ nhất/lớn nhất.
- Lời văn phải gọn, sáng, chuẩn đề thi (số thường & đơn vị viết NGOÀI `$...$`), và **BẮT BUỘC giải tay được theo toán phổ thông** (CẤM lời giải kiểu "quét lưới Python", "tìm kiếm trên lưới", "vét cạn mặt nạ bit").
- `short_answer`: kết quả là **1 con số duy nhất** (nguyên hoặc làm tròn 2 chữ số thập phân, tối đa 4 ký tự theo chuẩn `thpt_4char_numeric`).
- `sympy_code` (kiểm chứng cứng trong < 4s, dùng `math.comb`, KHÔNG gọi `sp.comb`):
  * Tính `naive_ans` = kết quả nếu học sinh vẫn cố dùng **đường tắt cũ** (hoặc đếm sai do bỏ qua ràng buộc mới).
  * Tính `true_ans` = kết quả ĐÚNG của bài mới.
  * PHẢI có `assert true_ans != naive_ans` (chứng minh bằng toán học rằng đường tắt cũ đã thực sự bị phá!).
  * Nếu bài có tham số cực trị / đường bao trên đoạn `[t_min; t_max]`, BẮT BUỘC `assert t_min <= t_star <= t_max` trên toàn miền `x`.
  * In 2–4 bước `print('STEP:', ...)`, dòng `print('NAIVE_ANSWER:', naive_ans)` và dòng cuối `print('VERIFIED_ANSWER:', true_ans)`.

Trả về DUY NHẤT 1 khối JSON bọc trong ```json ... ```:
{
  "break_strategy": "1-2 câu mô tả cú phá đường tắt vừa sáng tạo",
  "core_insight": "1-2 câu Aha! insight mới ở mức VDC",
  "sympy_code": "Code Python có assert true_ans != naive_ans + STEP + NAIVE_ANSWER + VERIFIED_ANSWER",
  "stem": "Đề bài tiếng Việt hoàn chỉnh, súc tích, không lộ đường tắt",
  "answer": "đáp số cuối khớp VERIFIED_ANSWER",
  "compact_solution": ["Bước 1...", "Bước 2...", "Bước 3..."],
  "common_mistakes": ["Lỗi của học sinh vẫn cố đi đường tắt cũ..."],
  "visual_intent": "mô tả hình minh họa nếu cần, hoặc rỗng"
}"""


@dataclass(frozen=True)
class ShortcutBreakReport:
    shortcut_found: str
    break_strategy: str
    naive_answer: str
    true_answer: str
    shortcut_broken: bool


def attack_shortcut(
    stem: str,
    solution: list[str] | str,
    *,
    generator: Any,
    timeout_s: float = 25.0,
) -> tuple[str, str]:
    """Identify the single easiest shortcut in an ~8pt item."""
    sol_txt = "\n".join(solution) if isinstance(solution, list) else str(solution)
    raw = generator.generate_text(
        [
            {"role": "system", "content": _ATTACK_SYSTEM},
            {"role": "user", "content": f"[ĐỀ BÀI]:\n{stem.strip()}\n\n[LỜI GIẢI]:\n{sol_txt.strip()}"},
        ],
        max_new_tokens=512,
        temperature=0.2,
        timeout=timeout_s,
        enable_thinking=False,
    )
    obj = _parse_json_payload(raw) or {}
    return str(obj.get("shortcut") or "").strip(), str(obj.get("why_too_easy") or "").strip()


def _extract_naive_stdout(stdout: str) -> str:
    m = re.search(r"NAIVE_ANSWER\s*:\s*(.+)", stdout or "", re.IGNORECASE)
    return m.group(1).strip() if m else ""


def break_shortcut(
    stem: str,
    solution: list[str] | str,
    shortcut_summary: str,
    *,
    generator: Any,
    slot_id: str = "VDC_BREAK",
    temperature: float = 0.8,
    timeout_s: float = 75.0,
    sandbox_timeout_s: float = 5.0,
) -> tuple[GeneratedCandidate | None, ShortcutBreakReport]:
    """Invent a natural twist that breaks *shortcut_summary* and verify ``true_ans != naive_ans``."""
    sol_txt = "\n".join(solution) if isinstance(solution, list) else str(solution)
    messages = [
        {"role": "system", "content": _BREAK_SYSTEM},
        {
            "role": "user",
            "content": (
                f"[ĐỀ BÀI NỀN]:\n{stem.strip()}\n\n"
                f"[LỜI GIẢI NỀN]:\n{sol_txt.strip()}\n\n"
                f"[ĐƯỜNG TẮT CẦN PHÁ]:\n{shortcut_summary.strip()}\n\n"
                "Hãy sáng tạo 1 biến đổi tự nhiên để làm gãy đường tắt này và kiểm chứng cứng bằng Python."
            ),
        },
    ]

    data: dict[str, Any] | None = None
    sympy_code = ""
    sb_ok, sb_out, sb_err, sb_ans, naive_ans = False, "", "missing_sympy_code", "", ""
    for code_try in range(2):
        raw = generator.generate_text(
            messages,
            max_new_tokens=8192 if code_try == 0 else 4096,
            temperature=temperature if code_try == 0 else 0.25,
            timeout=timeout_s,
            enable_thinking=(code_try == 0),
        )
        data = _parse_json_payload(raw)
        if not data:
            continue
        sympy_code = str(data.get("sympy_code") or "").strip()
        sb_ok, sb_out, sb_err, sb_ans, naive_ans = False, "", "missing_sympy_code", "", ""
        if sympy_code:
            sb = run_python_sandbox(sympy_code, timeout_s=sandbox_timeout_s)
            sb_ok, sb_out, sb_err = sb.ok, sb.stdout, sb.stderr
            if sb_ok:
                sb_ans = _extract_verified_stdout(sb_out)
                naive_ans = _extract_naive_stdout(sb_out)
        if sb_ok and sb_ans:
            break
        if code_try == 0:
            messages.append({"role": "assistant", "content": raw})
            messages.append(
                {
                    "role": "user",
                    "content": (
                        f"`sympy_code` chạy lỗi hoặc thiếu `VERIFIED_ANSWER:`.\n"
                        f"STDERR:\n{sb_err[:500]}\nSTDOUT:\n{sb_out[:400]}\n"
                        "Hãy sửa lại `sympy_code` (đảm bảo `assert true_ans != naive_ans`) rồi trả đúng 1 khối JSON."
                    ),
                }
            )

    if not data:
        return None, ShortcutBreakReport(shortcut_summary, "", "", "", False)

    final_ans = sb_ans if (sb_ok and sb_ans) else str(data.get("answer") or "").strip()
    broken = bool(sb_ok and sb_ans and naive_ans and sb_ans.strip() != naive_ans.strip())
    sol = data.get("compact_solution") if isinstance(data.get("compact_solution"), list) else []

    # Pass 2: Grounded Solution Writer — rewrite compact_solution strictly from verified Python STDOUT
    if sb_ok and sb_ans:
        try:
            sol_prompt = (
                f"ĐỀ BÀI:\n{data.get('stem', '')}\n\n"
                f"KẾT QUẢ CHÍNH XÁC ĐÃ CHẠY PYTHON (TUYỆT ĐỐI KHÔNG TỰ TÍNH LẠI):\n"
                f"ĐÁP SỐ CUỐI = {final_ans}\n"
                f"STDOUT (gồm các STEP trung gian đã kiểm chứng):\n{sb_out[:1800]}\n\n"
                "Hãy viết lời giải mẫu ngắn gọn (3–5 bước) dưới dạng mảng JSON string bọc trong ```json ... ```.\n"
                "QUY TẮC CỨNG:\n"
                "- Mọi con số trung gian và kết quả cuối BẮT BUỘC chép đúng từ `STDOUT` / `ĐÁP SỐ CUỐI`.\n"
                "- KHÔNG viết chữ kỹ thuật `VERIFIED_ANSWER`, `NAIVE_ANSWER`, `STDOUT`, `critical_points` hay 'quét lưới Python' / 'tìm kiếm trên lưới' vào lời giải.\n"
                "- Bước cuối PHẢI nêu rõ đúng đáp số cuối."
            )
            sol_raw = generator.generate_text(
                [
                    {"role": "system", "content": "Bạn là giáo viên Toán viết lời giải mẫu súc tích, chính xác tuyệt đối theo kết quả Python đã kiểm chứng. Trả về duy nhất 1 mảng JSON các chuỗi bước giải."},
                    {"role": "user", "content": sol_prompt},
                ],
                max_new_tokens=1024,
                temperature=0.1,
                timeout=25.0,
                enable_thinking=False,
            )
            m = re.search(r"```(?:json)?\s*\n(.*?)```", sol_raw or "", re.DOTALL | re.IGNORECASE)
            raw_arr = m.group(1).strip() if m else (sol_raw or "").strip()
            s_i, e_i = raw_arr.find("["), raw_arr.rfind("]")
            if s_i != -1 and e_i > s_i:
                parsed_sol = json.loads(raw_arr[s_i : e_i + 1])
                if isinstance(parsed_sol, list) and parsed_sol:
                    sol = [str(x) for x in parsed_sol]
        except Exception:  # noqa: BLE001
            pass

    mistakes = data.get("common_mistakes") if isinstance(data.get("common_mistakes"), list) else []
    cand = GeneratedCandidate(
        slot_id=slot_id,
        item_type="short_answer",
        stem=_sanitize_math_text(str(data.get("stem") or "")),
        answer=final_ans,
        core_insight=_sanitize_math_text(str(data.get("core_insight") or "")),
        sympy_code=sympy_code,
        sandbox_ok=sb_ok,
        sandbox_stdout=sb_out,
        sandbox_stderr=sb_err,
        statements=[],
        compact_solution=[_sanitize_math_text(str(s)) for s in sol],
        common_mistakes=[_sanitize_math_text(str(m)) for m in mistakes],
        visual_intent=str(data.get("visual_intent") or "").strip(),
        raw_text="",
    )
    report = ShortcutBreakReport(
        shortcut_found=shortcut_summary,
        break_strategy=str(data.get("break_strategy") or "").strip(),
        naive_answer=naive_ans,
        true_answer=final_ans,
        shortcut_broken=broken,
    )
    return cand, report
