"""Beauty & Fidelity Gate: 3-tier automated validator for generated exam items.

1. Blind Round-Trip Fidelity: solves the generated ``stem`` from scratch with the
   3-phase TIR engine (NO insight or generator code leaked) and checks exact match.
2. Pairwise Insight Difficulty Judge: compares the candidate's *conceptual leap*
   (ignoring mechanical algebra/computation steps) against a real 9–10pt anchor
   from ``difficulty_anchors.json``.
3. Elegance & Format Check: checks solution conciseness (<= 7 steps),
   ``thpt_4char_numeric`` length for short-answer items, and truth diversity for
   ``true_false_4``.
"""
from __future__ import annotations

import json
import re
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from rag.reasoning import tir as tir_mod
from rag.reasoning.verifier import are_answers_equivalent

from .architect import ExamSlotPlan
from .insight_gen import GeneratedCandidate

_DIRECT_SIM_HINT = (
    "GÓC NHÌN 4 (MÔ PHỎNG TRỰC TIẾP / BRUTE-FORCE / LƯỚI SỐ): KHÔNG dùng công thức tắt hay suy luận mồm! "
    "Dịch sát lời văn gốc sang code Python, kiểm tra kỹ đơn vị và ràng buộc."
)

_JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)

_PAIRWISE_JUDGE_SYSTEM = """Bạn là giám khảo trưởng kiêm giáo viên phản biện đề thi tốt nghiệp THPT môn Toán (thang 10).
Trong MỘT lần đọc [CÂU MỚI] (kèm lời giải nếu có) và [CÂU NEO 9–10 ĐIỂM THẬT], hãy làm ĐÚNG 2 VIỆC:

VIỆC 1 — THẨM ĐỊNH TÍNH HỢP LỆ & TÍNH GIẢI ĐƯỢC (`data_complete`, `model_well_posed`, `hand_solvable`):
1. `data_complete`: Đề có **đầy đủ mọi dữ kiện** để giải được không và **không tự mâu thuẫn**?
   - Ví dụ `false`: nói "biết giá trị của 15 ống trụ" nhưng không liệt kê số nào; nói "ban đầu tổng = 0" nhưng lại nói "bảo toàn = 48"; lời giải có bước tự tính mâu thuẫn nhau (vd: viết 64.76 nhưng đáp án 56.97, hoặc 63000 thay vì 59000).
2. `model_well_posed`: Mô hình toán học có **tường minh & chặt chẽ** không?
   - Ví dụ `false`: không viết rõ hàm mục tiêu `F(M)` là gì mà hỏi chi phí tối thiểu; hỏi "giá trị nhỏ nhất/lớn nhất" nhưng lại cấm đặt trên biên (miền mở chỉ có cận dưới `infimum`, không có `min`); hoặc dựng bối cảnh hình học/tổ hợp rỗng (vd: "bao lồi 5 điểm trên lưới 6x6") nhưng lại **cho sẵn luôn xác suất** ở đề nên bối cảnh không hề tham gia vào phép tính.
3. `hand_solvable`: Học sinh giỏi THPT có thể **giải tay trong phòng thi** bằng giải tích/hình học/tổ hợp chuẩn không (KHÔNG cần máy tính/Python)?
   - Ví dụ `false`: bài chỉ giải được bằng "quét lưới", "tìm kiếm số", "mô phỏng Python", hoặc không có phương pháp giải tay xác định.
4. `within_gdpt2018`: **CÓ TỒN TẠI** lời giải bằng kiến thức Toán THPT (GDPT 2018 lớp 10–12) không?
   - Trả `true` NẾU vẫn có cách giải sơ cấp THPT (dù đề nhìn lạ, vd: tách 2 tam thức bậc hai thay vì `∇f = 0`, hoặc xoay/hình học thay vì `Jacobian`).
   - Chỉ trả `false` khi bài **BẮT BUỘC** dùng kiến thức Đại học (không có lời giải THPT nào khả thi: tích phân kép/Jacobian không quy về 1 biến, ma trận/trị riêng/hạng trên `F_2`, chuỗi Markov hấp thụ, phương trình vi phân tách biến ngoài chương trình).

VIỆC 2 — SO SÁNH ĐỘ SÂU TƯ DUY VỚI [CÂU NEO 9–10 ĐIỂM THẬT]:
- **KHÔNG** tính các bước biến đổi cơ học là độ khó (thay số, đạo hàm theo mẫu, liệt kê dài dòng, hoặc bối cảnh khoa học rỗng phủ lên công thức dễ như `3 * 2^6`).
- **CHỈ** tính: (1) Ẩn công cụ, (2) Chuyển đổi góc nhìn (Representation Shift), (3) Bẫy hiểu sai bản chất.

Trả về DUY NHẤT 1 khối JSON bọc trong ```json ... ```:
{
  "data_complete": true,
  "model_well_posed": true,
  "hand_solvable": true,
  "within_gdpt2018": true,
  "audit_issues": ["ghi rõ từng lỗi cụ thể nếu có trường nào false, mảng rỗng nếu sạch"],
  "verdict": "at_least_anchor" | "slightly_below" | "clearly_easier",
  "conceptual_leap": "1 câu mô tả cú nhảy tư duy thật sự của CÂU MỚI",
  "reason": "1-2 câu giải thích ngắn gọn so sánh trực tiếp với CÂU NEO"
}"""


@dataclass(frozen=True)
class PairwiseJudgeResult:
    verdict: str  # at_least_anchor | slightly_below | clearly_easier | error
    anchor_id: str
    conceptual_leap: str
    reason: str
    data_complete: bool = True
    model_well_posed: bool = True
    hand_solvable: bool = True
    within_gdpt2018: bool = True
    audit_issues: tuple[str, ...] = ()

    @property
    def audit_ok(self) -> bool:
        return self.data_complete and self.model_well_posed and self.hand_solvable and self.within_gdpt2018


@dataclass(frozen=True)
class QualityGateResult:
    passed: bool
    fidelity_ok: bool
    blind_answer: str
    difficulty_gap_ok: bool
    oneshot_answer: str  # holds pairwise verdict ("at_least_anchor" / "slightly_below" / "clearly_easier")
    elegance_ok: bool
    reasons: list[str] = field(default_factory=list)


def load_difficulty_anchors(path: str | Path | None = None) -> list[dict[str, Any]]:
    p = Path(path) if path else Path(__file__).with_name("difficulty_anchors.json")
    if not p.exists():
        return []
    data = json.loads(p.read_text(encoding="utf-8"))
    anchors = data.get("anchors") if isinstance(data, dict) else []
    return [a for a in anchors if isinstance(a, dict)]


def _fold_ascii(text: str) -> str:
    s = (text or "").lower().replace("đ", "d")
    s = unicodedata.normalize("NFKD", s)
    return "".join(ch for ch in s if not unicodedata.combining(ch))


def _pick_anchor(slot: ExamSlotPlan, anchors: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not anchors:
        return None
    topic = _fold_ascii(slot.primary_topic)
    for a in anchors:
        if _fold_ascii(str(a.get("topic_cluster") or "")) == topic:
            return a
    # Match partial keyword overlap after Vietnamese diacritic folding
    toks = {t for t in re.split(r"[^a-z0-9]+", topic) if len(t) >= 3}
    # Explicit domain aliases for common Vietnamese topic labels
    if any(k in topic for k in ("tich phan", "dien tich", "the tich", "tron xoay", "nguyen ham")):
        toks.update(("tich", "phan", "hinh", "phang"))
    if any(k in topic for k in ("hinh non", "hinh tru", "mat cau", "cau", "non", "tru")) and "oxyz" not in topic:
        toks.update(("cau", "non", "tru", "toi", "uu"))
    if any(k in topic for k in ("dao ham", "chi phi", "van toc", "toc do bien thien", "cuc tri thuc te", "toi uu thuc te")):
        toks.update(("dao", "ham", "toi", "uu", "thuc", "te"))
    if any(k in topic for k in ("oxyz", "mat phang", "khong gian")) and "hinh non" not in topic and "hinh tru" not in topic:
        toks.update(("oxyz", "cuc", "tri"))
    if any(k in topic for k in ("xac suat", "bernoulli", "bayes", "do thi", "vong tron")):
        toks.update(("xac", "suat", "bernoulli"))
    if any(k in topic for k in ("lap phuong", "to mau", "to hop", "khong ke")):
        toks.update(("hop", "logic", "khong", "gian"))
    best, best_score = anchors[0], 0
    for a in anchors:
        atoks = {t for t in re.split(r"[^a-z0-9]+", _fold_ascii(str(a.get("topic_cluster") or ""))) if len(t) >= 3}
        score = len(toks & atoks)
        if score > best_score:
            best, best_score = a, score
    return best


def pairwise_insight_judge(
    candidate_stem: str,
    *,
    anchor: dict[str, Any],
    generator: Any,
    candidate_solution: str = "",
    timeout_s: float = 20.0,
) -> PairwiseJudgeResult:
    """Compare *candidate_stem* against a real 9–10pt *anchor* ignoring mechanical algebra."""
    anchor_id = str(anchor.get("id") or "unknown")
    sol_block = (
        f"\n(Tóm tắt lời giải đã kiểm chứng của CÂU MỚI:\n{candidate_solution.strip()[:1200]})\n"
        if (candidate_solution or "").strip()
        else ""
    )
    user_prompt = (
        f"[CÂU NEO 9–10 ĐIỂM THẬT — {anchor_id}]:\n{anchor.get('stem', '')}\n"
        f"(Cú nhảy tư duy cốt lõi của câu neo: {anchor.get('core_leap', '')})\n\n"
        f"[CÂU MỚI CẦN CHẤM]:\n{candidate_stem.strip()}{sol_block}\n"
        "Hãy gạt bỏ các bước tính toán cơ học và so sánh công tâm cú nhảy tư duy của CÂU MỚI so với CÂU NEO."
    )
    try:
        reply = generator.generate_text(
            [
                {"role": "system", "content": _PAIRWISE_JUDGE_SYSTEM},
                {"role": "user", "content": user_prompt},
            ],
            max_new_tokens=1024,
            temperature=0.0,
            timeout=timeout_s,
            enable_thinking=False,
        )
        m = _JSON_BLOCK_RE.search(reply or "")
        raw = m.group(1).strip() if m else (reply or "").strip()
        s_i, e_i = raw.find("{"), raw.rfind("}")
        if s_i != -1 and e_i > s_i:
            obj = json.loads(raw[s_i : e_i + 1])
            verdict = str(obj.get("verdict") or "error").strip()
            if verdict in ("at_least_anchor", "slightly_below", "clearly_easier"):
                issues_raw = obj.get("audit_issues") if isinstance(obj.get("audit_issues"), list) else []
                return PairwiseJudgeResult(
                    verdict=verdict,
                    anchor_id=anchor_id,
                    conceptual_leap=str(obj.get("conceptual_leap") or "").strip(),
                    reason=str(obj.get("reason") or "").strip(),
                    data_complete=bool(obj.get("data_complete", True)),
                    model_well_posed=bool(obj.get("model_well_posed", True)),
                    hand_solvable=bool(obj.get("hand_solvable", True)),
                    within_gdpt2018=bool(obj.get("within_gdpt2018", True)),
                    audit_issues=tuple(str(x).strip() for x in issues_raw if str(x).strip()),
                )
    except Exception as exc:  # noqa: BLE001
        return PairwiseJudgeResult("error", anchor_id, "", f"judge_exception: {exc}")
    return PairwiseJudgeResult("error", anchor_id, "", "invalid_judge_json")


def _format_tf_answer(raw: str) -> str:
    s = (raw or "").upper().replace(" ", "").replace(",", "")
    if re.fullmatch(r"[ĐDS]{4}", s):
        return s.replace("D", "Đ")
    tokens = re.findall(r"(TRUE|FALSE|ĐÚNG|SAI|Đ|S)", (raw or "").upper())
    if len(tokens) == 4:
        return "".join("Đ" if t in ("TRUE", "ĐÚNG", "Đ") else "S" for t in tokens)
    return s


def _rounded_numeric_match(expected: str, predicted: str) -> bool:
    """Accept exact fraction/float matching a 1- or 2-decimal rounded answer (e.g. 0.27 == 231/853)."""
    exp_s = (expected or "").strip().replace(",", ".")
    if not re.fullmatch(r"-?\d+\.\d{1,2}", exp_s):
        return False
    decimals = len(exp_s.split(".")[1])
    tol = 0.055 if decimals == 1 else 0.0055
    try:
        ev = float(exp_s)
        from rag.kg.sympy_solver import safe_parse_expr
        import sympy as sp

        pv_str = (predicted or "").strip().replace(",", ".")
        pv = float(sp.N(safe_parse_expr(pv_str)))
        return abs(pv - ev) <= tol
    except Exception:  # noqa: BLE001
        return False


def _answers_match(item_type: str, expected: str, predicted: str) -> bool:
    if not expected or not predicted:
        return False
    if item_type == "true_false_4":
        return _format_tf_answer(expected) == _format_tf_answer(predicted)
    return are_answers_equivalent(expected, predicted) or _rounded_numeric_match(expected, predicted)


def _prompt_for_candidate(cand: GeneratedCandidate) -> str:
    if cand.item_type == "true_false_4" and cand.statements:
        lines = [cand.stem, "Xác định Đúng hay Sai cho từng ý (trả về chuỗi 4 ký tự Đ/S, vd ĐĐSĐ):"]
        for st in cand.statements:
            lbl = st.get("label", "")
            txt = st.get("text", "")
            lines.append(f"{lbl}) {txt}")
        return "\n".join(lines)
    return cand.stem


def _check_thpt_4char(ans: str) -> bool:
    s = (ans or "").strip().replace(",", ".")
    return len(s) <= 4 or bool(re.fullmatch(r"-?\d+(?:\.\d{1,2})?", s) and len(s) <= 5)


_HYGIENE_BAD_RE = re.compile(
    r"(chỉnh\s+lại\s+tọa\s+độ|chỉnh\s+lại\s+số\s+liệu|kiểm\s+tra\s+lại\s*:|"
    r"khoan\s*,|đợi\s+đã|xin\s+lỗi|tự\s+sửa|mâu\s+thuẫn|đồng\s*\?|vnd\s*\?|"
    r"tùy\s+theo\s+hệ\s+số|hoặc\s+tính\s+chính\s+xác|"
    r"quét\s+lưới|quét\s+số\s+liệu|tìm\s+kiếm\s+trên\s+lưới|thư\s+viện\s+chuẩn\s+python|"
    r"tránh\s+dùng\s+scipy|vét\s+cạn\s+mặt\s+nạ\s+bit|critical_points\s*=|"
    r"total\s+subsets\s*:|valid\s+subsets\s+count\s*:|"
    r"đạo\s+hàm\s+riêng|\\nabla\s*f|jacobian|tích\s+phân\s+kép|\\iint|"
    r"hạng\s+ma\s+trận|trị\s+riêng|vector\s+riêng|trường\s+galois|chuỗi\s+markov)",
    re.IGNORECASE,
)


def _check_solution_hygiene(cand: GeneratedCandidate) -> str:
    """Return offending phrase if solution/stem contains self-talk or inconsistency artifacts."""
    blob = "\n".join([cand.stem, *cand.compact_solution])
    m = _HYGIENE_BAD_RE.search(blob)
    if m:
        return m.group(0)
    # Catch unrounded machine floats leaked into student-facing solution steps (e.g. 7.73832462503951)
    m_flt = re.search(r"\b\d+\.\d{6,}\b", "\n".join(cand.compact_solution))
    if m_flt:
        return f"unrounded_float({m_flt.group(0)})"
    # Programmatic guard: for true_false_4, every verdict claimed in solution prose
    # (e.g. "Khẳng định b đúng", "ý c sai") MUST match the 4-char answer string.
    if cand.item_type == "true_false_4":
        tf_norm = _format_tf_answer(cand.answer)
        if len(tf_norm) == 4:
            sol_txt = "\n".join(cand.compact_solution)
            for idx, lbl in enumerate(("a", "b", "c", "d")):
                expected_true = tf_norm[idx] == "Đ"
                m_v = re.search(
                    rf"(?:khẳng\s+định|mệnh\s+đề|ý)\s*\(?{lbl}\)?\s*(?:là\s*)?(đúng|sai)\b",
                    sol_txt,
                    re.IGNORECASE,
                )
                if m_v:
                    stated_true = m_v.group(1).lower() == "đúng"
                    if stated_true != expected_true:
                        return f"tf_solution_answer_mismatch({lbl}: ans={'Đ' if expected_true else 'S'}, prose={m_v.group(1)})"
    # Programmatic guard: last step of a numeric short-answer solution must agree with verified answer
    if cand.item_type == "short_answer" and cand.compact_solution:
        ans_s = (cand.answer or "").strip().replace("{,}", ".").replace(",", ".")
        if re.fullmatch(r"-?\d+(?:\.\d+)?", ans_s):
            last_step = cand.compact_solution[-1].replace("{,}", ".").replace(",", ".")
            alt = ans_s.rstrip("0").rstrip(".") if "." in ans_s else ans_s
            if ans_s not in last_step and (not alt or alt not in last_step):
                # Also accept LaTeX spacing / trailing sentence punctuation variations
                compact_last = re.sub(r"[\s\$\\]", "", last_step)
                if ans_s not in compact_last and (not alt or alt not in compact_last):
                    return f"final_step_answer_mismatch({ans_s})"
    return ""


def evaluate_candidate(
    slot: ExamSlotPlan,
    cand: GeneratedCandidate,
    *,
    generator: Any,
    blind_timeout_s: float = 55.0,
    run_difficulty_probe: bool = True,
) -> QualityGateResult:
    """Validate *cand* through Blind Round-Trip Fidelity, Pairwise Insight Judge, and Elegance/Hygiene checks."""
    reasons: list[str] = []

    if not cand.stem:
        return QualityGateResult(False, False, "", False, "", False, ["empty_stem"])
    if not cand.sandbox_ok:
        reasons.append(f"generator_sandbox_failed: {cand.sandbox_stderr[:180]}")

    # Elegance & Hygiene check
    elegance_ok = True
    if len(cand.compact_solution) == 0 or len(cand.compact_solution) > 7:
        elegance_ok = False
        reasons.append(f"solution_length_out_of_range: {len(cand.compact_solution)}")
    bad_phrase = _check_solution_hygiene(cand)
    if bad_phrase:
        elegance_ok = False
        reasons.append(f"solution_hygiene_failed: {bad_phrase!r}")
    if cand.item_type == "short_answer" and slot.answer_format == "thpt_4char_numeric":
        if not _check_thpt_4char(cand.answer):
            elegance_ok = False
            reasons.append(f"answer_not_4char_numeric: {cand.answer!r}")
    if cand.item_type == "true_false_4":
        tf_norm = _format_tf_answer(cand.answer)
        if len(tf_norm) == 4 and len(set(tf_norm)) < 2:
            elegance_ok = False
            reasons.append(f"tf_all_same_truth: {tf_norm!r}")

    # Tier 1: Blind Round-Trip Fidelity (3-phase TIR engine, NO insight/code leaked)
    prompt = _prompt_for_candidate(cand)
    blind_res = tir_mod.run_tir_trajectory(
        prompt,
        branch_name="blind_round_trip",
        angle_hint=_DIRECT_SIM_HINT,
        generator=generator,
        max_steps=4,
        temperature=0.1,
        timeout_s=blind_timeout_s,
        sandbox_timeout_s=4.5,
        use_thinking=False,
    )
    blind_ans = blind_res.answer if blind_res is not None else ""
    fidelity_ok = bool(
        blind_res is not None
        and blind_res.sandbox_ok
        and _answers_match(cand.item_type, cand.answer, blind_ans)
    )
    if not fidelity_ok:
        reasons.append(f"blind_mismatch: expected={cand.answer!r}, blind={blind_ans!r}")

    # Tier 2: Pairwise Insight Judge + Problem Audit (same 1 LLM call, 0 extra calls)
    judge_verdict = ""
    difficulty_gap_ok = True
    audit_ok = True
    if run_difficulty_probe and slot.role in ("discriminator", "bridge"):
        anchors = load_difficulty_anchors()
        anchor = _pick_anchor(slot, anchors)
        if anchor is not None:
            sol_summary = "\n".join(cand.compact_solution[:6]) if fidelity_ok else ""
            jr = pairwise_insight_judge(
                prompt,
                anchor=anchor,
                generator=generator,
                candidate_solution=sol_summary,
            )
            judge_verdict = f"{jr.verdict} (vs {jr.anchor_id})"
            audit_ok = jr.audit_ok
            if not audit_ok:
                detail = "; ".join(jr.audit_issues) if jr.audit_issues else (
                    f"data_complete={jr.data_complete}, model_well_posed={jr.model_well_posed}, hand_solvable={jr.hand_solvable}"
                )
                reasons.append(f"problem_audit_failed: {detail}")
            if slot.role == "discriminator":
                difficulty_gap_ok = jr.verdict == "at_least_anchor"
            else:
                difficulty_gap_ok = jr.verdict != "clearly_easier"
            if not difficulty_gap_ok:
                reasons.append(f"below_difficulty_anchor: {jr.verdict} vs {jr.anchor_id} — {jr.reason}")

    passed = cand.sandbox_ok and fidelity_ok and elegance_ok and audit_ok and difficulty_gap_ok
    return QualityGateResult(
        passed=passed,
        fidelity_ok=fidelity_ok,
        blind_answer=blind_ans,
        difficulty_gap_ok=difficulty_gap_ok,
        oneshot_answer=judge_verdict,
        elegance_ok=elegance_ok,
        reasons=reasons,
    )


def _build_retry_feedback(gate: QualityGateResult, slot: ExamSlotPlan) -> str:
    """Translate gate failure reasons into sharp, actionable feedback for regeneration."""
    tips: list[str] = []
    for r in gate.reasons:
        if r.startswith("generator_sandbox_failed"):
            tips.append(f"- Lỗi chạy `sympy_code`: {r}. Hãy viết code tự kiểm tra bằng `assert` và luôn in `VERIFIED_ANSWER:`.")
        elif r.startswith("blind_mismatch"):
            tips.append(
                f"- LỖI KHỚP TOÁN ({r}): Bộ giải mù đọc đề và giải độc lập ra khác đáp số của bạn! "
                "Đảm bảo 100% giả thiết trong `stem` khớp 1-1 với biến trong `sympy_code`, không mơ hồ đơn vị/quy tắc làm tròn."
            )
        elif r.startswith("problem_audit_failed"):
            tips.append(
                f"- LỖI THẨM ĐỊNH ĐỀ ({r}): Đảm bảo (1) đủ mọi dữ kiện & không mâu thuẫn, "
                "(2) nêu rõ hàm mục tiêu & dùng miền đóng (`≥`/`≤`) khi hỏi min/max, "
                "(3) PHẢI giải tay được theo toán THPT (cấm bài chỉ giải bằng quét lưới Python)."
            )
        elif r.startswith("solution_hygiene_failed"):
            tips.append(f"- Lỗi văn phong lời giải ({r}): TUYỆT ĐỐI không viết tự thoại/tự sửa số liệu; lời giải phải sạch như đáp án chính thức.")
        elif r.startswith("below_difficulty_anchor"):
            tips.append(
                f"- ĐỘ KHÓ CHƯA ĐẠT ({r}): Với vai trò `{slot.role}`, BẮT BUỘC tăng độ sâu tư duy: "
                "TĂNG QUY MÔ để KHÔNG thể liệt kê tay (≥ 100 trạng thái/đường đi, vd ≥ 7 bước hoặc ≥ 12 đỉnh/điểm), "
                "ẩn công cụ, thêm ràng buộc ngầm định hoặc đổi góc nhìn (3D↔2D / đại số↔hình học / đếm bù / bất biến)."
            )
        else:
            tips.append(f"- Cần sửa: {r}")
    return "\n".join(tips)


def _is_rate_limit_error(exc: BaseException) -> bool:
    msg = str(exc)
    return "429" in msg or "rate limit" in msg.lower() or "quota" in msg.lower()


def _call_with_429_backoff(fn, *, retries: int = 3, base_delay_s: float = 15.0):
    for i in range(retries + 1):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001
            if i >= retries or not _is_rate_limit_error(exc):
                raise
            time.sleep(base_delay_s * (2 ** i))


def generate_and_gate_slot(
    slot: ExamSlotPlan,
    *,
    generator: Any,
    max_attempts: int = 2,
    blind_timeout_s: float = 55.0,
    run_difficulty_probe: bool = True,
    retry_pause_s: float = 4.0,
) -> tuple[GeneratedCandidate | None, QualityGateResult | None, int]:
    """Generate and strictly gate *slot* with targeted retry feedback and 429 backoff."""
    from .insight_gen import generate_insight_item

    feedback = ""
    best_pair: tuple[GeneratedCandidate, QualityGateResult, tuple[int, int, int, int]] | None = None
    for attempt in range(1, max(1, max_attempts) + 1):
        if attempt > 1 and retry_pause_s > 0:
            time.sleep(retry_pause_s)
        cand = _call_with_429_backoff(
            lambda: generate_insight_item(
                slot,
                generator=generator,
                feedback=feedback,
                temperature=0.65 if attempt == 1 else 0.5,
            )
        )
        if cand is None:
            feedback = "- Lần trước trả JSON lỗi hoặc rỗng. Hãy trả đúng 1 khối ```json ... ``` hợp lệ."
            continue
        gate = _call_with_429_backoff(
            lambda: evaluate_candidate(
                slot,
                cand,
                generator=generator,
                blind_timeout_s=blind_timeout_s,
                run_difficulty_probe=run_difficulty_probe,
            )
        )
        if gate.passed:
            return cand, gate, attempt
        score = (
            1 if cand.sandbox_ok else 0,
            1 if gate.fidelity_ok else 0,
            1 if gate.elegance_ok else 0,
            1 if gate.difficulty_gap_ok else 0,
        )
        if best_pair is None or score > best_pair[2]:
            best_pair = (cand, gate, score)
        feedback = _build_retry_feedback(gate, slot)

    if best_pair is not None:
        return best_pair[0], best_pair[1], max_attempts
    return None, None, max_attempts


_IDEA_RANK_SYSTEM = """Bạn là giám khảo trưởng chọn Ý TƯỞNG CÂU 9–10 ĐIỂM để đưa vào đề thi THPT Quốc gia môn Toán.
Nhiệm vụ: So sánh danh sách [CÁC Ý TƯỞNG] với [CÂU NEO 9–10 ĐIỂM THẬT].

QUY TRÌNH BẮT BUỘC TRƯỚC KHI CHẤM (chống bị lừa bởi văn phong):
1. Với mỗi ý tưởng, tự **bóc bỏ mọi lớp vỏ ngôn từ / thuật ngữ hoa mỹ** (vd: "đồng dư", "vòng quay", "lượng tử", "cảm biến"...) và viết ra **khung toán học trần trụi** (`stripped_core`) trong 1 câu ngắn.
   - Ví dụ: nếu chỉ là "chia 3-4 trường hợp X ∈ {0,1,2,3} rồi áp công thức Bayes" → `stripped_core` phải nói thẳng điều đó và chấm `clearly_easier`!
2. Chỉ chấm `verdict = "at_least_anchor"` nếu **khung toán học trần trụi** đó thực sự đòi hỏi một cú chuyển đổi góc nhìn / liên kết cấu trúc sâu tương đương CÂU NEO, khiến học sinh 8.5 điểm phải khựng lại dù đã đọc qua lớp vỏ ngôn từ.

Trả về DUY NHẤT 1 khối JSON bọc trong ```json ... ```:
{
  "best_index": 0,
  "stripped_core": "Khung toán học trần trụi của ý tưởng được chọn sau khi bóc bỏ mọi thuật ngữ hoa mỹ",
  "verdict": "at_least_anchor" | "slightly_below" | "clearly_easier",
  "reason": "1-2 câu nhận xét sắc bén so sánh trực tiếp stripped_core với CÂU NEO",
  "mutation_hint": "Nếu chưa đạt at_least_anchor, chỉ rõ 1 phép biến đổi cấu trúc cụ thể để leo thang độ khó"
}"""


def judge_ideas(
    ideas: list[Any],
    *,
    anchor: dict[str, Any],
    generator: Any,
    timeout_s: float = 25.0,
) -> tuple[int, str, str, str]:
    """Rank Phase A ideas against *anchor* in ONE lightweight call.

    Returns ``(best_index, verdict, reason, mutation_hint)``.
    """
    if not ideas:
        return -1, "error", "empty_ideas", "Sinh 3 ý tưởng ghép 2 cấu trúc toán khác nhau."
    idea_lines = []
    for i, it in enumerate(ideas):
        idea_lines.append(
            f"[{i}] {it.title}\n"
            f"  - Cấu trúc ẩn: {it.hidden_structure}\n"
            f"  - Cú nhảy tư duy: {it.conceptual_leap}\n"
            f"  - Vì sao làm chay tắc: {it.why_brute_force_fails}\n"
            f"  - Phác thảo: {it.sketch_math}"
        )
    user_prompt = (
        f"[CÂU NEO 9–10 ĐIỂM THẬT — {anchor.get('id', '')}]:\n{anchor.get('stem', '')}\n"
        f"(Cú nhảy cốt lõi: {anchor.get('core_leap', '')})\n\n"
        "[CÁC Ý TƯỞNG CẦN CHẤM]:\n" + "\n\n".join(idea_lines)
    )
    reply = generator.generate_text(
        [
            {"role": "system", "content": _IDEA_RANK_SYSTEM},
            {"role": "user", "content": user_prompt},
        ],
        max_new_tokens=1024,
        temperature=0.0,
        timeout=timeout_s,
        enable_thinking=False,
    )
    m = _JSON_BLOCK_RE.search(reply or "")
    raw = m.group(1).strip() if m else (reply or "").strip()
    s_i, e_i = raw.find("{"), raw.rfind("}")
    if s_i != -1 and e_i > s_i:
        try:
            obj = json.loads(raw[s_i : e_i + 1])
            idx = int(obj.get("best_index", 0))
            if not (0 <= idx < len(ideas)):
                idx = 0
            verdict = str(obj.get("verdict") or "error").strip()
            stripped = str(obj.get("stripped_core") or "").strip()
            reason = str(obj.get("reason") or "").strip()
            if stripped:
                reason = f"[CORE: {stripped}] {reason}"
            return idx, verdict, reason, str(obj.get("mutation_hint") or "").strip()
        except Exception:  # noqa: BLE001
            pass
    return 0, "error", "invalid_idea_judge_json", ""


def generate_deep_and_gate_slot(
    slot: ExamSlotPlan,
    *,
    generator: Any,
    max_ideation_rounds: int = 2,
    max_formalize_attempts: int = 2,
    blind_timeout_s: float = 55.0,
) -> tuple[GeneratedCandidate | None, QualityGateResult | None, dict[str, Any]]:
    """Two-phase deep generator: Phase A (Ideate & Judge ideas) -> Phase B (Formalize winning idea & Gate)."""
    from .insight_gen import generate_insight_item, propose_deep_ideas

    anchors = load_difficulty_anchors()
    anchor = _pick_anchor(slot, anchors)
    trace: dict[str, Any] = {
        "anchor_id": anchor.get("id", "") if anchor else "",
        "ideation_rounds": 0,
        "idea_verdict": "",
        "idea_title": "",
        "idea_reason": "",
        "formalize_attempts": 0,
    }

    best_idea = None
    best_rank = -1
    escalation_hint = ""
    rank_map = {"at_least_anchor": 3, "slightly_below": 2, "clearly_easier": 1, "error": 0}

    for r in range(1, max(1, max_ideation_rounds) + 1):
        trace["ideation_rounds"] = r
        ideas = _call_with_429_backoff(
            lambda: propose_deep_ideas(
                slot,
                generator=generator,
                anchor=anchor,
                escalation_hint=escalation_hint,
                count=3,
            )
        )
        if not ideas:
            escalation_hint = "Lần trước không trả JSON mảng 3 ý tưởng hợp lệ. Hãy trả đúng ```json [...] ```."
            continue
        if not anchor:
            best_idea = ideas[0]
            trace["idea_title"] = best_idea.title
            trace["idea_verdict"] = "no_anchor"
            break
        idx, verdict, reason, mutation_hint = _call_with_429_backoff(
            lambda: judge_ideas(ideas, anchor=anchor, generator=generator)
        )
        rv = rank_map.get(verdict, 0)
        if best_idea is None or rv > best_rank:
            best_idea = ideas[idx]
            best_rank = rv
            trace["idea_title"] = best_idea.title
            trace["idea_verdict"] = verdict
            trace["idea_reason"] = reason
        if verdict == "at_least_anchor":
            break
        escalation_hint = f"Chưa đạt câu neo ({verdict}): {reason}\nYêu cầu đột biến: {mutation_hint}"
        time.sleep(3.0)

    if best_idea is None:
        return None, None, trace

    feedback = ""
    best_pair: tuple[GeneratedCandidate, QualityGateResult, tuple[int, int, int, int]] | None = None
    for attempt in range(1, max(1, max_formalize_attempts) + 1):
        trace["formalize_attempts"] = attempt
        if attempt > 1:
            time.sleep(4.0)
        cand = _call_with_429_backoff(
            lambda: generate_insight_item(
                slot,
                generator=generator,
                feedback=feedback,
                selected_idea=best_idea,
                temperature=0.45 if attempt == 1 else 0.3,
            )
        )
        if cand is None:
            feedback = "- Lần trước trả JSON lỗi. Trả lại đúng 1 khối ```json ... ``` khớp ý tưởng đã duyệt."
            continue
        # Guard against Phase B silently abandoning a novel idea to fall back to generic urn/card problems
        idea_blob = f"{best_idea.title} {best_idea.hidden_structure} {best_idea.conceptual_leap}".lower()
        stem_low = cand.stem.lower()
        urn_words = ("thẻ đỏ", "thẻ xanh", "bi đỏ", "bi trắng", "phế phẩm", "chính phẩm", "lô hàng", "lô thứ nhất")
        if any(w in stem_low for w in urn_words) and not any(w in idea_blob for w in ("thẻ", "bi ", "phế phẩm", "chính phẩm", "lô hàng")):
            feedback = (
                f"- LỖI BỎ RƠI Ý TƯỞNG: Bạn vừa tự quay về bài rút thẻ/lô hàng thay vì hiện thực hóa "
                f"ý tưởng đã duyệt '{best_idea.title}'. BẮT BUỘC viết đúng đề bài theo '{best_idea.hidden_structure}'!"
            )
            continue
        gate = _call_with_429_backoff(
            lambda: evaluate_candidate(
                slot,
                cand,
                generator=generator,
                blind_timeout_s=blind_timeout_s,
                run_difficulty_probe=True,
            )
        )
        if gate.passed:
            return cand, gate, trace
        score = (
            1 if cand.sandbox_ok else 0,
            1 if gate.fidelity_ok else 0,
            1 if gate.elegance_ok else 0,
            1 if gate.difficulty_gap_ok else 0,
        )
        if best_pair is None or score > best_pair[2]:
            best_pair = (cand, gate, score)
        feedback = _build_retry_feedback(gate, slot)

    if best_pair is not None:
        return best_pair[0], best_pair[1], trace
    return None, None, trace
