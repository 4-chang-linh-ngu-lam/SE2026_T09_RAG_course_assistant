"""Free-Form Multi-Turn Tool-Integrated Reasoning (TIR) Engine.

Eliminates the "JSON tax" during mathematical problem solving:
- Lets the LLM reason freely in plain text (no json_object constraint).
- Interleaves up to N turns of Python/SymPy sandbox execution (```python ... ```)
  so even small/weak non-thinking models can explore hypotheses, inspect exact
  symbolic results, and backtrack on contradictions (rStar-Math / OpenMath TIR pattern).
- Supports dynamic state-driven Knowledge Graph lookup (~1ms) when intermediate
  transformations reveal new mathematical structures.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any

from rag.reasoning.sandbox import SandboxResult, run_python_sandbox

_TIR_SYSTEM = r"""Bạn là nhà toán học & chuyên gia STEM giải toán chính xác tuyệt đối bằng phương pháp suy luận tương tác kết hợp Python/SymPy (Tool-Integrated Reasoning).

CÁCH LÀM VIỆC (KHÔNG CẦN JSON — SUY LUẬN TỰ DO):
0. TRƯỚC KHI viết bất kỳ công thức hay dòng code nào, hãy ghi ngắn gọn mục `MODELING_SPEC:` gồm 3 dòng:
   - Đối tượng/biến & đại lượng cần tìm.
   - Ràng buộc ngầm định từ lời văn (cố định hay quay được, có thứ tự hay không, miền dấu bất đẳng thức, phía của tâm/điểm so với đường biên, đơn vị & quy tắc làm tròn).
   - Cách kiểm tra trực tiếp từ định nghĩa gốc (tránh suy luận tắt dễ nhầm dấu/đối xứng).
1. Hãy phân tích bài toán tự do, tự nhiên từng bước (nhận diện bậc tự do, bất biến, phép biến đổi tích phân từng phần, đổi biến, đạo hàm, bất đẳng thức Cauchy-Schwarz/Hölder/AM-GM, phương trình vi phân...).
2. BẤT KỲ LÚC NÀO cần thử giả thuyết, tính tích phân, giải hệ phương trình, đếm tổ hợp, tính diện tích miền bất đẳng thức, hoặc kiểm chứng hàm số đề xuất, hãy viết MỘT khối mã Python (đã import sẵn `sp=sympy`, `math`, `fractions`, `itertools`):
```python
# Mã kiểm chứng hoặc khám phá (dùng assert kiểm tra ĐỦ mọi giả thiết đề bài)
```
   Hệ thống sẽ chạy ngay khối mã đó và trả về `STDOUT`/`STDERR` cho bạn ở lượt tiếp theo để bạn tiếp tục suy luận hoặc quay lui nếu sai!
3. KHI ĐÃ CHẮC CHẮN 100% (đã kiểm chứng bằng Python/SymPy khớp đủ mọi giả thiết đề bài), hãy kết thúc bằng ĐÚNG 2 dòng cuối cùng theo mẫu:
STRATEGY: <2-3 câu tóm tắt phương pháp giải ngắn gọn, đẹp và tối ưu nhất cho học sinh đi thi — KHÔNG dùng cách thử số brute-force làm phương pháp giảng>
FINAL_ANSWER: <đáp số rút gọn chính xác nhất, vd: 1/32 hoặc 3*ln(2) hoặc 0>

QUY TẮC BẮT BUỘC:
- CẤM suy luận tắt bằng comment (vd: tự kết luận hai mảnh ghép thành 1 hình tròn nguyên vẹn, tự bỏ qua trường hợp biên). Mọi phép đếm, xét dấu, tính diện tích/xác suất PHẢI được tính trực tiếp từ bất đẳng thức/ràng buộc gốc trong Python (vd: kiểm tra lưới điểm, duyệt toàn bộ cấu hình, `assert` đủ mọi điều kiện).
- Nếu một giả thuyết/hàm thử bị `AssertionError` trong Python: lập tức từ bỏ hướng đó, phân tích vì sao sai và chuyển hướng khác.
- Trong khối mã kiểm chứng cuối cùng, luôn in `print("VERIFIED_ANSWER:", sp.simplify(ans))`.
- KHÔNG viết `FINAL_ANSWER:` khi chưa kiểm chứng xong trong Python (trừ câu chứng minh định tính thuần túy)."""

_PY_BLOCK_RE = re.compile(r"```(?:python|py)\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)
_FINAL_ANS_RE = re.compile(r"^\s*FINAL_ANSWER\s*:\s*(.+)$", re.MULTILINE | re.IGNORECASE)
_STRATEGY_RE = re.compile(
    r"^\s*STRATEGY\s*:\s*(.+?)(?=\n\s*FINAL_ANSWER\s*:|\Z)",
    re.DOTALL | re.MULTILINE | re.IGNORECASE,
)
_VERIFIED_OUT_RE = re.compile(r"VERIFIED_ANSWER\s*:\s*(.+)", re.IGNORECASE)


@dataclass(frozen=True)
class TirTrajectoryResult:
    branch: str
    answer: str
    strategy: str
    transcript: str
    last_code: str
    sandbox_ok: bool
    sandbox_answer: str
    sandbox_stdout: str
    sandbox_stderr: str
    steps_used: int
    elapsed_ms: float


def _extract_verified_stdout(stdout: str) -> str:
    m = _VERIFIED_OUT_RE.search(stdout or "")
    if m:
        return m.group(1).strip()
    return ""


def _dynamic_kg_lookup(kg_engine: Any, state_text: str, seen_ids: set[str]) -> str:
    """Fast (~1ms) state-driven KG lookup on intermediate math state."""
    if kg_engine is None or not state_text:
        return ""
    try:
        res = kg_engine.query(state_text[:500], subject="toan", max_grade=12)
        if res.is_empty:
            return ""
        new_nodes = [n for n in res.nodes if getattr(n, "id", "") not in seen_ids]
        if not new_nodes:
            return ""
        for n in new_nodes:
            seen_ids.add(getattr(n, "id", ""))
        snippets = []
        for n in new_nodes[:2]:
            title = getattr(n, "title", "")
            summary = getattr(n, "summary", "") or getattr(n, "content", "")
            if title and summary:
                snippets.append(f"- {title}: {str(summary)[:220]}")
        if snippets:
            return "\n[GỢI Ý KIẾN THỨC LIÊN QUAN TỪ TRẠNG THÁI TRUNG GIAN]:\n" + "\n".join(snippets)
    except Exception:  # noqa: BLE001
        pass
    return ""


def run_tir_trajectory(
    question: str,
    *,
    branch_name: str,
    angle_hint: str,
    generator: Any,
    kg_context: str = "",
    prior_feedback: str = "",
    kg_engine: Any = None,
    max_steps: int = 4,
    temperature: float = 0.25,
    timeout_s: float = 35.0,
    sandbox_timeout_s: float = 3.5,
    use_thinking: bool = True,
) -> TirTrajectoryResult | None:
    """Execute one Free-Form Multi-Turn TIR trajectory with interleaved Python/SymPy."""
    if generator is None or not hasattr(generator, "generate_text"):
        return None

    t0 = time.perf_counter()
    deadline = t0 + timeout_s

    user_parts = [f"BÀI TOÁN:\n{question.strip()}"]
    if angle_hint:
        user_parts.append(f"\nHƯỚNG TIẾP CẬN ƯU TIÊN:\n{angle_hint}")
    if kg_context:
        user_parts.append(f"\nKIẾN THỨC NỀN THAM KHẢO:\n{kg_context[:700]}")
    if prior_feedback:
        user_parts.append(f"\nCẢNH BÁO TỪ LẦN THỬ TRƯỚC (TRÁNH LẶP LẠI HƯỚNG SAI):\n{prior_feedback[:700]}")

    messages: list[dict[str, str]] = [
        {"role": "system", "content": _TIR_SYSTEM},
        {"role": "user", "content": "\n".join(user_parts)},
    ]

    transcript_parts: list[str] = []
    seen_kg_ids: set[str] = set()
    last_code = ""
    last_sb_ok = False
    last_sb_ans = ""
    last_sb_stdout = ""
    last_sb_stderr = ""
    final_ans = ""
    final_strategy = ""
    steps_used = 0

    for step in range(1, max(1, max_steps) + 1):
        rem = deadline - time.perf_counter()
        if rem < 2.5:
            break
        steps_used = step
        ceiling = getattr(generator, "output_ceiling", 0) or 0
        max_tok = min(8192, ceiling) if (use_thinking and ceiling >= 4096) else (4096 if use_thinking else 1800)
        try:
            reply = generator.generate_text(
                messages,
                max_new_tokens=max_tok,
                temperature=temperature,
                timeout=min(rem, 25.0),
                enable_thinking=use_thinking,
            )
        except Exception:  # noqa: BLE001
            break

        reply = (reply or "").strip()
        if not reply:
            break

        transcript_parts.append(f"[Step {step}]\n{reply}")
        messages.append({"role": "assistant", "content": reply})

        # Extract any FINAL_ANSWER / STRATEGY if present
        m_ans = _FINAL_ANS_RE.search(reply)
        m_strat = _STRATEGY_RE.search(reply)
        if m_ans:
            final_ans = m_ans.group(1).strip()
        if m_strat:
            final_strategy = " ".join(m_strat.group(1).split())[:1000]

        # Run all python code blocks emitted in this step (typically 1)
        blocks = _PY_BLOCK_RE.findall(reply)
        if blocks:
            code = blocks[-1].strip()
            last_code = code
            sb: SandboxResult = run_python_sandbox(code, timeout_s=sandbox_timeout_s)
            last_sb_stdout = sb.stdout
            last_sb_stderr = sb.stderr
            sb_ans = _extract_verified_stdout(sb.stdout) if sb.ok else ""
            if sb.ok and sb_ans:
                last_sb_ok = True
                last_sb_ans = sb_ans
            elif sb.ok and sb.stdout and not last_sb_ok:
                # Exploratory print succeeded — keep going
                pass
            else:
                last_sb_ok = False

            # Early exit if model gave FINAL_ANSWER AND this step's sandbox passed with VERIFIED_ANSWER
            if final_ans and last_sb_ok:
                break

            # Feed sandbox result back for next TIR turn (with optional dynamic state KG)
            dyn_kg = _dynamic_kg_lookup(kg_engine, reply + "\n" + sb.stdout, seen_kg_ids)
            fb_lines = [f"[KẾT QUẢ PYTHON/SYMPY — BƯỚC {step}]:"]
            if sb.ok:
                fb_lines.append(f"STDOUT:\n{sb.stdout[:1000] or '(trống)'}")
                if not final_ans:
                    fb_lines.append(
                        "Hãy dùng kết quả trên để suy luận tiếp. Nếu đã kiểm chứng đủ 100% giả thiết đề bài, hãy chốt STRATEGY: và FINAL_ANSWER:."
                    )
            else:
                fb_lines.append(f"LỖI / ASSERTION FAILED:\n{sb.stderr[:800]}")
                if sb.stdout:
                    fb_lines.append(f"STDOUT:\n{sb.stdout[:400]}")
                fb_lines.append(
                    "Giả thuyết/mã vừa rồi KHÔNG thỏa mãn. Hãy quay lui, kiểm tra lại điều kiện đề bài, đổi hướng giải khác và thử lại bằng Python/SymPy."
                )
            if dyn_kg:
                fb_lines.append(dyn_kg)
            messages.append({"role": "user", "content": "\n".join(fb_lines)})
            # Clear premature final_ans if sandbox just failed
            if not sb.ok:
                final_ans = ""
        else:
            # No code block emitted
            if final_ans and last_sb_ok:
                break
            if final_ans and not last_code:
                # Ask model to verify its claimed answer in Python/SymPy before accepting
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "Bạn chưa chạy mã Python/SymPy kiểm chứng giả thiết đề bài. "
                            "Hãy viết một khối ```python ... ``` dùng `assert` kiểm tra ĐỦ mọi giả thiết đề bài và in `VERIFIED_ANSWER:`."
                        ),
                    }
                )
                final_ans = ""
            else:
                # Prompt to either run Python or conclude
                messages.append(
                    {
                        "role": "user",
                        "content": "Hãy viết khối ```python ... ``` để kiểm chứng giả thiết và tính đáp số, sau đó chốt STRATEGY: và FINAL_ANSWER:.",
                    }
                )

    best_ans = last_sb_ans or final_ans
    if not best_ans and not transcript_parts:
        return None
    return TirTrajectoryResult(
        branch=branch_name,
        answer=best_ans,
        strategy=final_strategy,
        transcript="\n\n".join(transcript_parts)[:5000],
        last_code=last_code,
        sandbox_ok=last_sb_ok,
        sandbox_answer=last_sb_ans,
        sandbox_stdout=last_sb_stdout,
        sandbox_stderr=last_sb_stderr,
        steps_used=steps_used,
        elapsed_ms=(time.perf_counter() - t0) * 1000.0,
    )
