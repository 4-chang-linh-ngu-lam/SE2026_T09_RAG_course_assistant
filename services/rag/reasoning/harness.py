"""General-purpose Test-Time Compute STEM Reasoning Harness.

Elevates weak or non-thinking LLMs on complex STEM problems WITHOUT overfitting
to any specific problem pattern or Knowledge Graph trick:
  Stage 1: Parallel Diverse Branches (K=3 concurrent perspectives):
           - Branch A (structural): algebraic/calculus/ODE structural transforms
           - Branch B (inequality_symmetry): Cauchy-Schwarz/Holder/AM-GM equality, symmetry, invariance
           - Branch C (oracle_symbolic): pure PAL SymPy direct constraint solving (no hand-guessing)
  Stage 2: Symbolic Consensus + Independent SymPy Spec-Verifier (never lets a solver grade itself)
  Stage 3: Backward Refinement (when Oracle finds exact answer) or Verifier-Guided Self-Correction
"""
from __future__ import annotations

import concurrent.futures
import json
import re
import time
from dataclasses import dataclass
from typing import Any

from rag.reasoning.sandbox import SandboxResult, run_python_sandbox
from rag.reasoning.tir import TirTrajectoryResult, run_tir_trajectory
from rag.reasoning.verifier import (
    VerificationOutcome,
    _parse_json_lenient,
    are_answers_equivalent,
    verify_candidate_independently,
)

_REASONER_SYSTEM = r"""Bạn là bộ máy suy luận toán học & STEM chính xác tuyệt đối (dùng nội bộ phía server để kiểm chứng, KHÔNG nói chuyện trực tiếp với học sinh).
Xuất đúng MỘT đối tượng JSON hợp lệ (không bọc markdown ```):
{
  "analysis": "Nháp suy luận toán học NGẮN GỌN, chặt chẽ từng bước (<= 10 dòng, đi thẳng vào quan hệ/bất biến chính)",
  "python_code": "Đoạn mã Python/SymPy ngắn (<= 40 dòng, đã import sẵn sp=sympy, math, fractions, itertools) để KIỂM CHỨNG ĐẦY ĐỦ mọi giả thiết bằng assert và TÍNH ĐÁP SỐ chính xác. Bỏ trống nếu câu hỏi thuần chứng minh định tính.",
  "strategy": "2–3 câu tóm tắt phương pháp giải ngắn gọn, đẹp nhất chuẩn chương trình phổ thông (KHÔNG nêu cách thử số brute-force làm phương pháp giảng)",
  "answer": "Đáp số rút gọn chính xác nhất (vd: 3*ln(2), 1/32, 9/2)"
}

NGUYÊN TẮC SUY LUẬN TỔNG QUÁT:
1. PHÂN TÍCH BẬC TỰ DO & BẤT BIẾN: Nếu số ẩn/tham số tự do nhiều hơn số phương trình giả thiết, kết quả bất biến theo tham số thừa.
2. BẮT BUỘC KIỂM TRA ĐỦ 100% GIẢ THIẾT (ASSERT): Trong python_code, mọi hàm số / tham số tìm được PHẢI qua `assert` khớp đủ tất cả điều kiện đề bài (giá trị biên, dấu đạo hàm, mọi tích phân, cực trị, giao điểm).
3. Dòng cuối python_code luôn in: `print("VERIFIED_ANSWER:", sp.simplify(ans))` và (nếu là số thực) `print("NUMERIC:", float(sp.N(ans)))`.
4. Không dùng os, sys, open, eval, exec."""

_BRANCH_PROMPTS: tuple[tuple[str, float, str], ...] = (
    (
        "structural",
        0.2,
        "GÓC NHÌN 1 (BIẾN ĐỔI CẤU TRÚC): Tìm quan hệ đạo hàm, đổi biến số, tích phân từng phần, phương trình vi phân tách biến, hoàn thành bình phương hoặc tách nhân tử để giải tổng quát rồi kiểm chứng bằng SymPy.",
    ),
    (
        "inequality_symmetry",
        0.35,
        "GÓC NHÌN 2 (BẤT ĐẲNG THỨC / ĐỐI XỨNG / BẤT BIẾN): Kiểm tra xem bài toán có dùng Cauchy-Schwarz, Hölder, AM-GM (dấu bằng xảy ra khi nào?), hoàn thành bình phương tích phân $\\int (A - kB)^2 dx = 0$, tính đối xứng hoặc bất biến hình học/đại số hay không rồi kiểm chứng bằng SymPy.",
    ),
    (
        "oracle_symbolic",
        0.15,
        "GÓC NHÌN 3 (PURE PAL / SYMPY ORACLE): KHÔNG nhẩm tay tham số! Dùng `sp.solve` hoặc thử lớp hàm giải tích chuẩn (đa thức, phân thức $(x+a)^n$, lượng giác, mũ) với hệ số ẩn rồi bắt SymPy giải chính xác hệ điều kiện của đề bài, `assert` đủ mọi giả thiết và tính đáp số chính xác.",
    ),
    (
        "direct_simulation",
        0.2,
        "GÓC NHÌN 4 (MÔ PHỎNG TRỰC TIẾP / BRUTE-FORCE / LƯỚI SỐ): KHÔNG dùng công thức tắt hay suy luận hình học mồm! Dịch sát lời văn gốc sang code Python: nếu tổ hợp/xác suất hãy duyệt toàn bộ cấu hình (`itertools.product`/`combinations`); nếu diện tích miền bất đẳng thức hãy tích phân/quét lưới mịn trực tiếp từ bất đẳng thức gốc; nếu cực trị/phương trình hãy giải chính xác và kiểm tra trên miền thực tế.",
    ),
)

_REASONER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["analysis", "python_code", "strategy", "answer"],
    "properties": {
        "analysis": {"type": "string", "minLength": 1, "maxLength": 6000},
        "python_code": {"type": "string", "maxLength": 4500},
        "strategy": {"type": "string", "minLength": 1, "maxLength": 1200},
        "answer": {"type": "string", "maxLength": 400},
    },
}

_BACKWARD_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["strategy", "analysis"],
    "properties": {
        "analysis": {"type": "string", "minLength": 1, "maxLength": 3000},
        "strategy": {"type": "string", "minLength": 1, "maxLength": 1200},
    },
}

_VERIFIED_LINE_RE = re.compile(r"VERIFIED_ANSWER\s*:\s*(.+)", re.IGNORECASE)
_NUMERIC_LINE_RE = re.compile(r"NUMERIC\s*:\s*(.+)", re.IGNORECASE)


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
class _BranchCandidate:
    branch: str
    analysis: str
    strategy: str
    claimed_answer: str
    sandbox_ok: bool
    sandbox_answer: str
    sandbox_stdout: str
    sandbox_stderr: str
    code: str

    @property
    def best_answer(self) -> str:
        return self.sandbox_answer or self.claimed_answer


@dataclass(frozen=True)
class ReasoningHarnessResult:
    verified: bool
    answer: str
    strategy: str
    analysis: str
    sandbox_stdout: str
    attempts: int
    elapsed_ms: float
    winning_branch: str = ""
    consensus_count: int = 0
    independent_verified: bool = False

    def format_internal_context(self) -> str:
        """Format verified strategy + hidden answer for Tutor Presenter (NEVER shown directly)."""
        if not self.verified:
            return (
                "[SUY LUẬN & KIỂM CHỨNG NỘI BỘ (CHƯA XÁC MINH ĐƯỢC ĐÁP SỐ)] "
                "Hệ thống đã thử suy luận nhiều hướng và kiểm chứng độc lập bằng Python/SymPy nhưng CHƯA xác nhận chắc chắn được đáp số cuối cùng. "
                "QUY TẮC TRUNG THỰC: TUYỆT ĐỐI KHÔNG tự bịa bước biến đổi hay dẫn học sinh theo hướng chưa chắc chắn; "
                "chỉ gợi mở nguyên lý chung an toàn và nói thẳng với học sinh rằng bài này nâng cao, cần cùng em kiểm tra từng bước hoặc hỏi thêm giáo viên nếu cần."
            )
        if not self.strategy and not self.answer:
            return ""
        lines = [
            "[SUY LUẬN & KIỂM CHỨNG NỘI BỘ (ĐÃ KIỂM CHỨNG PYTHON/SYMPY) — CHỈ DÙNG ĐỂ ĐỊNH HƯỚNG, CẤM LỘ ĐÁP SỐ RA CLAIMS]"
        ]
        if self.strategy:
            lines.append(f"- Chiến lược giải chuẩn (dùng để gợi mở học sinh): {self.strategy}")
        if self.answer:
            lines.append(
                f"- Đáp số kiểm chứng (CHỈ ghi vào hidden_answer, TUYỆT ĐỐI KHÔNG viết vào claims): {self.answer}"
            )
        return "\n".join(lines)


def _call_gen(
    generator: Any,
    messages: list[dict[str, str]],
    schema: dict[str, Any],
    *,
    max_new_tokens: int,
    timeout: float,
    temperature: float = 0.2,
    use_thinking: bool = True,
) -> dict[str, Any] | None:
    kwargs: dict[str, Any] = {
        "max_new_tokens": max_new_tokens,
        "timeout": max(2.0, timeout),
        "profile": {"temperature": temperature},
    }
    if use_thinking and getattr(generator, "output_ceiling", 0) >= max_new_tokens:
        kwargs["enable_thinking"] = True
    try:
        raw = generator.generate(messages, schema, **kwargs)
    except TypeError:
        # Fallback for fake/mock generators in unit tests that don't accept profile/enable_thinking
        kwargs.pop("profile", None)
        kwargs.pop("enable_thinking", None)
        raw = generator.generate(messages, schema, **kwargs)
    text = raw.get("text") if isinstance(raw, dict) else ""
    return _parse_json_lenient(str(text or ""))


def _run_branch(
    branch_name: str,
    temperature: float,
    angle_hint: str,
    *,
    question: str,
    kg_context: str,
    generator: Any,
    timeout_s: float,
    sandbox_timeout_s: float,
    use_thinking: bool,
) -> _BranchCandidate | None:
    user_msg = f"Bài toán cần giải và kiểm chứng:\n{question.strip()}\n\n{angle_hint}"
    if kg_context:
        user_msg += f"\n\nKiến thức nền tham khảo (CTGDPT 2018):\n{kg_context[:800]}"
    messages = [
        {"role": "system", "content": _REASONER_SYSTEM},
        {"role": "user", "content": user_msg},
    ]
    max_tok = 8192 if (use_thinking and getattr(generator, "output_ceiling", 0) >= 8192) else (5120 if (use_thinking and getattr(generator, "output_ceiling", 0) >= 5120) else 2048)
    try:
        parsed = _call_gen(
            generator,
            messages,
            _REASONER_SCHEMA,
            max_new_tokens=max_tok,
            timeout=timeout_s,
            temperature=temperature,
            use_thinking=use_thinking,
        )
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(parsed, dict):
        return None

    analysis = str(parsed.get("analysis") or "").strip()
    code = str(parsed.get("python_code") or "").strip()
    strategy = str(parsed.get("strategy") or "").strip()
    claimed = str(parsed.get("answer") or "").strip()

    if not code:
        return _BranchCandidate(
            branch=branch_name,
            analysis=analysis,
            strategy=strategy,
            claimed_answer=claimed,
            sandbox_ok=False,
            sandbox_answer="",
            sandbox_stdout="",
            sandbox_stderr="no_code",
            code="",
        )

    sb: SandboxResult = run_python_sandbox(code, timeout_s=sandbox_timeout_s)
    sb_ans = _extract_verified_answer(sb.stdout) if (sb.ok and sb.stdout) else ""
    return _BranchCandidate(
        branch=branch_name,
        analysis=analysis,
        strategy=strategy,
        claimed_answer=claimed,
        sandbox_ok=bool(sb.ok and sb_ans),
        sandbox_answer=sb_ans,
        sandbox_stdout=sb.stdout,
        sandbox_stderr=sb.stderr,
        code=code,
    )


def _cluster_consensus(candidates: list[_BranchCandidate]) -> list[tuple[list[_BranchCandidate], str]]:
    """Group sandbox-passing candidates by symbolic answer equivalence, largest cluster first."""
    clusters: list[tuple[list[_BranchCandidate], str]] = []
    for cand in candidates:
        if not cand.sandbox_ok or not cand.sandbox_answer:
            continue
        placed = False
        for group, rep_ans in clusters:
            if are_answers_equivalent(cand.sandbox_answer, rep_ans):
                group.append(cand)
                placed = True
                break
        if not placed:
            clusters.append(([cand], cand.sandbox_answer))
    # Sort by cluster size desc, preferring non-oracle analytic branches when tied
    clusters.sort(
        key=lambda item: (
            len(item[0]),
            any(c.branch != "oracle_symbolic" for c in item[0]),
        ),
        reverse=True,
    )
    return clusters


def _pick_best_strategy(group: list[_BranchCandidate]) -> _BranchCandidate:
    for c in group:
        if c.branch in ("structural", "inequality_symmetry") and c.strategy:
            return c
    return group[0]


def _backward_refine_strategy(
    question: str,
    verified_answer: str,
    oracle_analysis: str,
    *,
    generator: Any,
    timeout_s: float,
    use_thinking: bool,
) -> tuple[str, str]:
    """Given a verified answer from the Oracle, synthesize the cleanest human exam strategy."""
    messages = [
        {
            "role": "system",
            "content": (
                "Bạn là chuyên gia luyện thi Toán THPT. Đáp số chính xác đã được SymPy kiểm chứng. "
                "Hãy suy luận ngược để trình bày chiến lược giải ngắn gọn, đẹp và tối ưu nhất cho học sinh đi thi "
                "(KHÔNG dùng cách thử số hay brute-force). Xuất JSON {\"analysis\", \"strategy\"}."
            ),
        },
        {
            "role": "user",
            "content": (
                f"Đề bài:\n{question.strip()}\n\n"
                f"Đáp số đã kiểm chứng SymPy: {verified_answer}\n"
                f"Ghi chú tham khảo từ kiểm chứng: {oracle_analysis[:600]}\n\n"
                "Hãy chỉ ra chiến lược giải tích/đại số/hình học gọn đẹp nhất dẫn tới đáp số này."
            ),
        },
    ]
    try:
        parsed = _call_gen(
            generator,
            messages,
            _BACKWARD_SCHEMA,
            max_new_tokens=1536,
            timeout=timeout_s,
            temperature=0.2,
            use_thinking=use_thinking,
        )
        if isinstance(parsed, dict) and str(parsed.get("strategy") or "").strip():
            return str(parsed["strategy"]).strip(), str(parsed.get("analysis") or "").strip()
    except Exception:  # noqa: BLE001
        pass
    return "", ""


def _solve_adaptive_tir(
    question: str,
    *,
    generator: Any,
    kg_context: str,
    timeout_s: float,
    sandbox_timeout_s: float,
    use_thinking: bool,
    use_independent_verifier: bool,
    parallel_branches: int,
) -> ReasoningHarnessResult | None:
    """Adaptive Free-Form Multi-Turn TIR:
    Level 1 (Fast Path, 1 trajectory) -> Early Exit on Independent Verifier pass.
    Level 2 (Deep Path, 2 parallel diverse TIR trajectories with Level-1 failure feedback) on escalation.
    """
    t0 = time.perf_counter()
    deadline = t0 + timeout_s
    kg_engine = None
    try:
        from rag.kg.engine import KnowledgeGraphEngine

        kg_engine = KnowledgeGraphEngine.from_seed_dir()
    except Exception:  # noqa: BLE001
        kg_engine = None

    # --- LEVEL 1: Fast-Path Free-Form TIR ---
    l1_budget = min(deadline - time.perf_counter(), max(12.0, timeout_s * 0.45))
    t1 = run_tir_trajectory(
        question,
        branch_name="tir_structural",
        angle_hint=_BRANCH_PROMPTS[0][2],
        generator=generator,
        kg_context=kg_context,
        kg_engine=kg_engine,
        max_steps=3,
        temperature=0.2,
        timeout_s=l1_budget,
        sandbox_timeout_s=sandbox_timeout_s,
        use_thinking=use_thinking,
    )

    feedback_notes: list[str] = []
    if t1 is not None and t1.sandbox_ok and t1.answer:
        rem = deadline - time.perf_counter()
        if not use_independent_verifier or rem < 5.0:
            return ReasoningHarnessResult(
                verified=True,
                answer=t1.answer,
                strategy=t1.strategy,
                analysis=t1.transcript[:2500],
                sandbox_stdout=t1.sandbox_stdout,
                attempts=t1.steps_used,
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                winning_branch="tir_structural",
                consensus_count=1,
                independent_verified=False,
            )
        v1 = verify_candidate_independently(
            question,
            candidate_answer=t1.answer,
            candidate_summary="",
            generator=generator,
            timeout_s=min(15.0, rem * 0.4),
            sandbox_timeout_s=sandbox_timeout_s,
            blind=True,
        )
        if v1.passed:
            return ReasoningHarnessResult(
                verified=True,
                answer=v1.verified_answer or t1.answer,
                strategy=t1.strategy,
                analysis=t1.transcript[:2500],
                sandbox_stdout=t1.sandbox_stdout,
                attempts=t1.steps_used,
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                winning_branch="tir_structural",
                consensus_count=1,
                independent_verified=True,
            )
        feedback_notes.append(
            f"Nhánh 1 đề xuất {t1.answer!r} nhưng BỊ TRỌNG TÀI BÁC BỎ: {v1.failure_reason[:350]}"
        )
        if v1.verified_answer and not v1.failure_reason.startswith("verifier_"):
            ref_s, ref_a = _backward_refine_strategy(
                question, v1.verified_answer, t1.transcript[-800:],
                generator=generator, timeout_s=min(12.0, max(5.0, deadline - time.perf_counter())),
                use_thinking=use_thinking,
            )
            return ReasoningHarnessResult(
                verified=True,
                answer=v1.verified_answer,
                strategy=ref_s or t1.strategy,
                analysis=ref_a or t1.transcript[:2500],
                sandbox_stdout=f"VERIFIED_ANSWER: {v1.verified_answer}",
                attempts=t1.steps_used,
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                winning_branch="independent_verifier",
                consensus_count=1,
                independent_verified=True,
            )
    elif t1 is not None:
        feedback_notes.append(
            f"Nhánh 1 chưa kiểm chứng được (stderr={t1.sandbox_stderr[:250]}, ans={t1.answer!r})."
        )

    # --- LEVEL 2: Deep Escalation (2 Parallel Diverse Free-Form TIR Branches) ---
    rem = deadline - time.perf_counter()
    if parallel_branches <= 1 or rem < 10.0:
        if t1 is not None:
            return ReasoningHarnessResult(
                verified=False,
                answer=t1.answer,
                strategy=t1.strategy,
                analysis=t1.transcript[:2500],
                sandbox_stdout=t1.sandbox_stdout,
                attempts=t1.steps_used,
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                winning_branch="unverified",
                consensus_count=0,
                independent_verified=False,
            )
        return None

    prior_fb = "\n".join(feedback_notes)
    deep_specs = [
        ("tir_simulation", 0.2, _BRANCH_PROMPTS[3][2]),
        ("tir_inequality", 0.35, _BRANCH_PROMPTS[1][2]),
    ]
    deep_budget = min(rem - 6.0, max(12.0, rem * 0.72))
    deep_results: list[TirTrajectoryResult] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        futs = [
            pool.submit(
                run_tir_trajectory,
                question,
                branch_name=b_name,
                angle_hint=b_hint,
                generator=generator,
                kg_context=kg_context,
                prior_feedback=prior_fb,
                kg_engine=kg_engine,
                max_steps=4,
                temperature=b_temp,
                timeout_s=deep_budget,
                sandbox_timeout_s=sandbox_timeout_s,
                use_thinking=use_thinking,
            )
            for b_name, b_temp, b_hint in deep_specs
        ]
        for fut in concurrent.futures.as_completed(futs):
            try:
                r = fut.result()
                if r is not None:
                    deep_results.append(r)
            except Exception:  # noqa: BLE001
                continue

    # Check consensus among passing deep trajectories (+ t1 if it passed sandbox)
    passing = [r for r in deep_results if r.sandbox_ok and r.answer]
    # Prefer analytic branch (tir_inequality) before oracle
    passing.sort(key=lambda r: (0 if r.branch == "tir_inequality" else 1))

    for cand in passing:
        cons_n = 1 + sum(
            1 for other in passing if other is not cand and are_answers_equivalent(cand.answer, other.answer)
        )
        rem_v = deadline - time.perf_counter()
        if not use_independent_verifier or rem_v < 5.0:
            if cons_n >= 2 or not use_independent_verifier:
                return ReasoningHarnessResult(
                    verified=True,
                    answer=cand.answer,
                    strategy=cand.strategy,
                    analysis=cand.transcript[:2500],
                    sandbox_stdout=cand.sandbox_stdout,
                    attempts=(t1.steps_used if t1 else 0) + cand.steps_used,
                    elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                    winning_branch=cand.branch,
                    consensus_count=cons_n,
                    independent_verified=False,
                )
            continue

        v2 = verify_candidate_independently(
            question,
            candidate_answer=cand.answer,
            candidate_summary="",
            generator=generator,
            timeout_s=min(15.0, rem_v),
            sandbox_timeout_s=sandbox_timeout_s,
            blind=True,
        )
        if v2.passed:
            final_ans = v2.verified_answer or cand.answer
            strategy = cand.strategy
            analysis = cand.transcript[:2500]
            if cand.branch == "tir_oracle" and (deadline - time.perf_counter()) >= 6.0:
                ref_s, ref_a = _backward_refine_strategy(
                    question, final_ans, cand.transcript[-800:],
                    generator=generator, timeout_s=min(12.0, deadline - time.perf_counter()),
                    use_thinking=use_thinking,
                )
                if ref_s:
                    strategy, analysis = ref_s, ref_a or analysis
            return ReasoningHarnessResult(
                verified=True,
                answer=final_ans,
                strategy=strategy,
                analysis=analysis,
                sandbox_stdout=cand.sandbox_stdout,
                attempts=(t1.steps_used if t1 else 0) + cand.steps_used,
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                winning_branch=cand.branch,
                consensus_count=cons_n,
                independent_verified=True,
            )

    best_any = (passing[0] if passing else None) or (deep_results[0] if deep_results else t1)
    if best_any is not None:
        return ReasoningHarnessResult(
            verified=False,
            answer=best_any.answer,
            strategy=best_any.strategy,
            analysis=best_any.transcript[:2500],
            sandbox_stdout=best_any.sandbox_stdout,
            attempts=(t1.steps_used if t1 else 0) + sum(r.steps_used for r in deep_results),
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            winning_branch="unverified",
            consensus_count=0,
            independent_verified=False,
        )
    return None


def solve_with_reasoning_harness(
    question: str,
    *,
    generator: Any,
    kg_context: str = "",
    max_attempts: int = 2,
    timeout_s: float = 85.0,
    sandbox_timeout_s: float = 3.5,
    parallel_branches: int = 3,
    use_thinking: bool = True,
    use_independent_verifier: bool = True,
) -> ReasoningHarnessResult | None:
    """Run Test-Time Compute Reasoning Harness (Adaptive Free-Form TIR + Independent Verifier)."""
    if generator is None or not (question or "").strip():
        return None

    # Prefer Free-Form Multi-Turn TIR (zero JSON tax) whenever generator supports plain text
    if callable(getattr(generator, "generate_text", None)):
        return _solve_adaptive_tir(
            question,
            generator=generator,
            kg_context=kg_context,
            timeout_s=timeout_s,
            sandbox_timeout_s=sandbox_timeout_s,
            use_thinking=use_thinking,
            use_independent_verifier=use_independent_verifier,
            parallel_branches=parallel_branches,
        )

    t0 = time.perf_counter()
    deadline = t0 + timeout_s
    branches = _BRANCH_PROMPTS[: max(1, min(parallel_branches, len(_BRANCH_PROMPTS)))]

    # --- STAGE 1: Parallel Diverse Branches (or sequential single-branch when parallel_branches==1) ---
    stage1_budget = min(deadline - time.perf_counter(), max(8.0, timeout_s * 0.55))
    candidates: list[_BranchCandidate] = []

    if len(branches) == 1:
        b_name, b_temp, b_hint = branches[0]
        c = _run_branch(
            b_name,
            b_temp,
            b_hint,
            question=question,
            kg_context=kg_context,
            generator=generator,
            timeout_s=stage1_budget,
            sandbox_timeout_s=sandbox_timeout_s,
            use_thinking=use_thinking,
        )
        if c is not None:
            candidates.append(c)
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(branches)) as pool:
            futs = [
                pool.submit(
                    _run_branch,
                    b_name,
                    b_temp,
                    b_hint,
                    question=question,
                    kg_context=kg_context,
                    generator=generator,
                    timeout_s=stage1_budget,
                    sandbox_timeout_s=sandbox_timeout_s,
                    use_thinking=use_thinking,
                )
                for b_name, b_temp, b_hint in branches
            ]
            for fut in concurrent.futures.as_completed(futs):
                try:
                    c = fut.result()
                    if c is not None:
                        candidates.append(c)
                except Exception:  # noqa: BLE001
                    continue

    attempts = 1
    clusters = _cluster_consensus(candidates)
    verifier_feedback: list[str] = []

    # --- STAGE 2: Symbolic Consensus + Independent SymPy Verifier ---
    for group, rep_ans in clusters:
        best = _pick_best_strategy(group)
        consensus_n = len(group)

        # If >= 2 diverse branches independently computed the exact same symbolic answer in SymPy,
        # still run independent verifier if we have budget and only 2 branches, or accept on unanimous 3/3.
        if consensus_n >= 3 or not use_independent_verifier:
            strategy = best.strategy
            analysis = best.analysis
            if best.branch == "oracle_symbolic" and (deadline - time.perf_counter()) >= 8.0:
                ref_s, ref_a = _backward_refine_strategy(
                    question, rep_ans, best.analysis,
                    generator=generator, timeout_s=min(15.0, deadline - time.perf_counter()),
                    use_thinking=use_thinking,
                )
                if ref_s:
                    strategy, analysis = ref_s, ref_a or analysis
            return ReasoningHarnessResult(
                verified=True,
                answer=rep_ans,
                strategy=strategy,
                analysis=analysis,
                sandbox_stdout=best.sandbox_stdout,
                attempts=attempts,
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                winning_branch=best.branch,
                consensus_count=consensus_n,
                independent_verified=(consensus_n >= 3),
            )

        rem = deadline - time.perf_counter()
        if rem >= 6.0:
            v_out: VerificationOutcome = verify_candidate_independently(
                question,
                candidate_answer=rep_ans,
                candidate_summary=f"{best.analysis}\n{best.strategy}\nCode:\n{best.code[:500]}",
                generator=generator,
                timeout_s=min(18.0, rem * 0.5),
                sandbox_timeout_s=sandbox_timeout_s,
            )
            if v_out.passed:
                final_ans = v_out.verified_answer or rep_ans
                strategy = best.strategy
                analysis = best.analysis
                if best.branch == "oracle_symbolic" and (deadline - time.perf_counter()) >= 8.0:
                    ref_s, ref_a = _backward_refine_strategy(
                        question, final_ans, best.analysis,
                        generator=generator, timeout_s=min(15.0, deadline - time.perf_counter()),
                        use_thinking=use_thinking,
                    )
                    if ref_s:
                        strategy, analysis = ref_s, ref_a or analysis
                return ReasoningHarnessResult(
                    verified=True,
                    answer=final_ans,
                    strategy=strategy,
                    analysis=analysis,
                    sandbox_stdout=best.sandbox_stdout,
                    attempts=attempts,
                    elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                    winning_branch=best.branch,
                    consensus_count=consensus_n,
                    independent_verified=True,
                )
            # Verifier caught a flaw (e.g. candidate forgot a hypothesis!)
            verifier_feedback.append(
                f"Nhánh {best.branch} (đề xuất {rep_ans}) BỊ TRỌNG TÀI BÁC BỎ: {v_out.failure_reason[:350]}"
            )
            # If the independent verifier itself computed the true answer via SymPy, capture it as oracle!
            if v_out.verified_answer and not v_out.failure_reason.startswith("verifier_"):
                ref_s, ref_a = _backward_refine_strategy(
                    question,
                    v_out.verified_answer,
                    best.analysis,
                    generator=generator,
                    timeout_s=min(15.0, max(5.0, deadline - time.perf_counter())),
                    use_thinking=use_thinking,
                )
                return ReasoningHarnessResult(
                    verified=True,
                    answer=v_out.verified_answer,
                    strategy=ref_s or best.strategy,
                    analysis=ref_a or best.analysis,
                    sandbox_stdout=f"VERIFIED_ANSWER: {v_out.verified_answer}",
                    attempts=attempts,
                    elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                    winning_branch="independent_verifier",
                    consensus_count=1,
                    independent_verified=True,
                )
        elif consensus_n >= 2:
            # Budget tight, but >= 2 independent branches agreed in SymPy sandbox
            return ReasoningHarnessResult(
                verified=True,
                answer=rep_ans,
                strategy=best.strategy,
                analysis=best.analysis,
                sandbox_stdout=best.sandbox_stdout,
                attempts=attempts,
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                winning_branch=best.branch,
                consensus_count=consensus_n,
                independent_verified=False,
            )

    # --- STAGE 3: Verifier-Guided Self-Correction Round ---
    rem = deadline - time.perf_counter()
    if max_attempts >= 2 and rem >= 8.0:
        attempts = 2
        fail_notes: list[str] = list(verifier_feedback)
        for c in candidates:
            if not c.sandbox_ok and c.sandbox_stderr:
                fail_notes.append(f"Nhánh {c.branch} lỗi sandbox: {c.sandbox_stderr[:300]}")
        feedback_text = "\n".join(fail_notes[:4]) or "Các nhánh trước chưa vượt qua kiểm chứng SymPy."
        retry_messages = [
            {"role": "system", "content": _REASONER_SYSTEM},
            {
                "role": "user",
                "content": (
                    f"Bài toán cần giải và kiểm chứng:\n{question.strip()}\n\n"
                    f"LẦN THỬ TRƯỚC ĐÃ BỊ TỪ CHỐI VÌ:\n{feedback_text}\n\n"
                    "Hãy bỏ hướng sai trước đó, kiểm tra lại TẤT CẢ giả thiết trong đề bài, "
                    "tìm hướng biến đổi/bất đẳng thức/phương trình vi phân đúng và viết python_code kiểm chứng đủ 100% giả thiết bằng assert."
                ),
            },
        ]
        max_tok = 8192 if (use_thinking and getattr(generator, "output_ceiling", 0) >= 8192) else (5120 if (use_thinking and getattr(generator, "output_ceiling", 0) >= 5120) else 2048)
        try:
            parsed = _call_gen(
                generator,
                retry_messages,
                _REASONER_SCHEMA,
                max_new_tokens=max_tok,
                timeout=min(rem * 0.65, 35.0),
                temperature=0.2,
                use_thinking=use_thinking,
            )
        except Exception:  # noqa: BLE001
            parsed = None

        if isinstance(parsed, dict):
            code = str(parsed.get("python_code") or "").strip()
            analysis = str(parsed.get("analysis") or "").strip()
            strategy = str(parsed.get("strategy") or "").strip()
            claimed = str(parsed.get("answer") or "").strip()
            if code:
                sb = run_python_sandbox(code, timeout_s=sandbox_timeout_s)
                sb_ans = _extract_verified_answer(sb.stdout) if (sb.ok and sb.stdout) else ""
                if sb.ok and sb_ans:
                    rem2 = deadline - time.perf_counter()
                    if use_independent_verifier and rem2 >= 6.0:
                        v2 = verify_candidate_independently(
                            question,
                            candidate_answer=sb_ans,
                            candidate_summary=f"{analysis}\n{strategy}\nCode:\n{code[:500]}",
                            generator=generator,
                            timeout_s=min(15.0, rem2),
                            sandbox_timeout_s=sandbox_timeout_s,
                        )
                        if v2.passed:
                            return ReasoningHarnessResult(
                                verified=True,
                                answer=v2.verified_answer or sb_ans,
                                strategy=strategy,
                                analysis=analysis,
                                sandbox_stdout=sb.stdout,
                                attempts=attempts,
                                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                                winning_branch="self_correction",
                                consensus_count=1,
                                independent_verified=True,
                            )
                    else:
                        return ReasoningHarnessResult(
                            verified=True,
                            answer=sb_ans,
                            strategy=strategy,
                            analysis=analysis,
                            sandbox_stdout=sb.stdout,
                            attempts=attempts,
                            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                            winning_branch="self_correction",
                            consensus_count=1,
                            independent_verified=False,
                        )

    # Honest failure: do NOT mark verified=True when no candidate survived verification
    best_fallback = candidates[0] if candidates else None
    if best_fallback is not None:
        return ReasoningHarnessResult(
            verified=False,
            answer=best_fallback.best_answer,
            strategy=best_fallback.strategy,
            analysis=best_fallback.analysis,
            sandbox_stdout=best_fallback.sandbox_stdout,
            attempts=attempts,
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            winning_branch="unverified",
            consensus_count=0,
            independent_verified=False,
        )
    return None
