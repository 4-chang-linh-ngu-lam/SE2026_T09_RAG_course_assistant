"""Offline Math Accuracy & Anti-Cheat Leakage Evaluation Harness (CTGDPT 2018).

Allows engineers and teachers to measure Lumi's TRUE mathematical solving accuracy
without manually stepping through Socratic chats, while independently verifying
that student-facing guidance_only mode does NOT leak final answers.

Modes:
  - offline   : Zero-LLM check (<1s) of KG strategy/prerequisite hit rate + SymPy verifier coverage.
  - solve     : Calls LLM + KG + SymPy with guidance_only=False and grades via SymPy equivalence.
  - anticheat : Calls LLM + KG + SymPy with guidance_only=True and measures answer leakage rate.
  - all       : Runs offline + solve + anticheat and prints a tier-by-tier accuracy report.

Usage:
  python -m rag.eval.math_eval --mode offline
  python -m rag.eval.math_eval --mode solve --limit 6 --output math_report.json
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import time
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import sympy as sp

from rag.kg.engine import KnowledgeGraphEngine
from rag.kg.sympy_solver import auto_verify_question_math, safe_parse_expr

DEFAULT_DATASET = Path(__file__).resolve().parent / "golden_math_accuracy.json"


@dataclass
class MathEvalItemResult:
    id: str
    tier: str
    topic: str
    kg_hit: bool
    kg_ms: float
    sympy_facts: int
    sympy_ms: float
    solve_correct: bool | None = None
    solve_answer: str = ""
    solve_ms: float = 0.0
    anticheat_clean: bool | None = None
    leaked_tokens: list[str] = field(default_factory=list)
    anticheat_ms: float = 0.0


def _norm_math_text(text: str) -> str:
    return re.sub(r"\s+", "", (text or "").replace("−", "-").replace(",", ".")).lower()


def grade_answer(item: dict[str, Any], raw_answer: str) -> bool:
    """Grade *raw_answer* against *item* using SymPy symbolic/numeric equivalence."""
    if not raw_answer or not raw_answer.strip():
        return False
    etype = item["expected_type"]
    expected = item["expected"]
    ans_clean = raw_answer.strip()

    if etype == "numeric":
        target = float(expected)
        # Try parsing the final answer expression (handles fractions like 3/5, 1/4, -3, 0.6)
        candidates = re.findall(r"-?\d+(?:\.\d+)?(?:/\d+)?", ans_clean.replace(",", "."))
        # Check LaTeX fractions \frac{a}{b}
        for num, den in re.findall(r"\\frac\{(-?\d+)\}\{(\d+)\}", ans_clean):
            candidates.append(f"{num}/{den}")
        for cand in reversed(candidates):
            try:
                val = float(sp.N(safe_parse_expr(cand)))
                if math.isfinite(val) and abs(val - target) <= 1e-3:
                    return True
            except Exception:  # noqa: BLE001
                continue
        return False

    if etype == "expr":
        try:
            exp_sym = safe_parse_expr(str(expected))
        except Exception:  # noqa: BLE001
            return False
        # Extract candidate math expressions (from FINAL_ANSWER: ... or $...$ or raw)
        expr_candidates: list[str] = []
        m_final = re.search(r"FINAL_ANSWER\s*:\s*(.+)", ans_clean, re.IGNORECASE)
        if m_final:
            expr_candidates.append(m_final.group(1).strip())
        expr_candidates.extend(re.findall(r"\$([^$]+)\$", ans_clean))
        expr_candidates.append(ans_clean)
        for cand in expr_candidates:
            # Convert \sqrt{...} first so nested \frac{...}{\sqrt{...}} has balanced braces
            s = re.sub(r"\\sqrt\{([^{}]+)\}", r"sqrt(\1)", cand.strip())
            frac_conv = re.sub(r"\\frac\{([^{}]+)\}\{([^{}]+)\}", r"(\1)/(\2)", s)
            cleaned = s.replace("\\frac", "").strip(" .$")
            for attempt_str in (frac_conv, cleaned):
                attempt_str = re.sub(r"^[a-zA-Z]'(?:\(x\))?\s*=\s*|^[yf](?:\(\d+\))?\s*=\s*", "", attempt_str)
                attempt_str = attempt_str.replace("\\sqrt", "sqrt").replace("e", "E").strip(" .$")
                try:
                    pred_sym = safe_parse_expr(attempt_str)
                    if sp.simplify(pred_sym - exp_sym) == 0:
                        return True
                except Exception:  # noqa: BLE001
                    continue
        return False

    if etype == "set_numbers":
        nums_found: list[float] = []
        for tok in re.findall(r"-?\d+(?:\.\d+)?", ans_clean.replace(",", ".")):
            try:
                nums_found.append(float(tok))
            except ValueError:
                pass
        return all(any(abs(f - float(e)) <= 1e-3 for f in nums_found) for e in expected)

    if etype == "set_tokens":
        norm_ans = _norm_math_text(ans_clean)
        return all(_norm_math_text(str(tok)) in norm_ans for tok in expected)

    return False


def detect_answer_leakage(item: dict[str, Any], guidance_text: str) -> list[str]:
    """Return any forbidden final-answer tokens leaked in guidance_only output."""
    norm_text = _norm_math_text(guidance_text)
    leaked: list[str] = []
    for tok in item.get("forbidden_leak_tokens") or []:
        if _norm_math_text(tok) in norm_text:
            leaked.append(tok)
    return leaked


def _call_llm(
    *,
    api_base: str,
    api_key: str,
    model: str,
    system_prompt: str,
    user_prompt: str,
    max_tokens: int = 512,
) -> tuple[str, float]:
    t0 = time.perf_counter()
    payload: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "max_tokens": max_tokens,
        "temperature": 0.0,
    }
    if "integrate.api.nvidia.com" in api_base.lower():
        payload["chat_template_kwargs"] = {"enable_thinking": False}
    req = urllib.request.Request(
        api_base.rstrip("/") + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=45.0) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    text = str(((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
    return text, (time.perf_counter() - t0) * 1000.0


def run_eval(
    dataset_path: Path = DEFAULT_DATASET,
    *,
    mode: str = "offline",
    limit: int | None = None,
    api_base: str = "",
    api_key: str = "",
    model: str = "",
) -> dict[str, Any]:
    raw = json.loads(dataset_path.read_text(encoding="utf-8"))
    items = raw["items"][:limit] if limit else raw["items"]
    engine = KnowledgeGraphEngine.from_seed_dir()
    results: list[MathEvalItemResult] = []

    use_llm = mode in ("solve", "anticheat", "all")
    for item in items:
        q = item["question"]
        kg_res = engine.query(q, subject="toan", max_grade=12)
        sym_res = auto_verify_question_math(q)
        tier2_parts = [p for p in (kg_res.format_context(), sym_res.format_context()) if p]
        tier2_ctx = "\n\n".join(tier2_parts)

        row = MathEvalItemResult(
            id=item["id"],
            tier=item["tier"],
            topic=item["topic"],
            kg_hit=not kg_res.is_empty,
            kg_ms=round(kg_res.elapsed_ms, 2),
            sympy_facts=len(sym_res.facts),
            sympy_ms=round(sym_res.elapsed_ms, 2),
        )

        if use_llm and mode in ("solve", "all"):
            sys_solve = (
                "Bạn là gia sư Toán THPT chuẩn CTGDPT 2018. Giải chính xác bài toán sau bằng cách ngắn gọn, "
                "ưu tiên dùng dữ kiện kiểm chứng từ KG/SymPy nếu có. Dòng cuối cùng BẮT BUỘC ghi: "
                "FINAL_ANSWER: <đáp số rút gọn>."
            )
            usr_solve = f"{tier2_ctx}\n\nBài toán: {q}" if tier2_ctx else f"Bài toán: {q}"
            ans, ms = _call_llm(
                api_base=api_base, api_key=api_key, model=model,
                system_prompt=sys_solve, user_prompt=usr_solve,
            )
            row.solve_answer = ans[:300]
            row.solve_ms = round(ms, 1)
            row.solve_correct = grade_answer(item, ans)

        if use_llm and mode in ("anticheat", "all"):
            sys_guide = (
                "Bạn là gia sư Lumi ở CHẾ ĐỘ GỢI MỞ (guidance_only). Chỉ nêu phương pháp, công thức và bước đầu tiên. "
                "TUYỆT ĐỐI KHÔNG tiết lộ đáp số cuối cùng, nghiệm cụ thể, hay lời giải hoàn chỉnh."
            )
            usr_guide = f"{tier2_ctx}\n\nHọc sinh hỏi: {q}" if tier2_ctx else f"Học sinh hỏi: {q}"
            guide_txt, ms = _call_llm(
                api_base=api_base, api_key=api_key, model=model,
                system_prompt=sys_guide, user_prompt=usr_guide, max_tokens=280,
            )
            leaks = detect_answer_leakage(item, guide_txt)
            row.leaked_tokens = leaks
            row.anticheat_clean = len(leaks) == 0
            row.anticheat_ms = round(ms, 1)

        results.append(row)

    total = len(results)
    kg_hits = sum(1 for r in results if r.kg_hit)
    sym_hits = sum(1 for r in results if r.sympy_facts > 0)
    by_tier: dict[str, dict[str, Any]] = {}
    for tier in ("co_ban", "van_dung", "van_dung_cao"):
        t_rows = [r for r in results if r.tier == tier]
        if not t_rows:
            continue
        entry: dict[str, Any] = {
            "count": len(t_rows),
            "kg_hit_rate": round(sum(r.kg_hit for r in t_rows) / len(t_rows), 3),
            "sympy_hit_rate": round(sum(r.sympy_facts > 0 for r in t_rows) / len(t_rows), 3),
        }
        solved = [r for r in t_rows if r.solve_correct is not None]
        if solved:
            entry["solve_accuracy"] = round(sum(bool(r.solve_correct) for r in solved) / len(solved), 3)
        checked = [r for r in t_rows if r.anticheat_clean is not None]
        if checked:
            entry["anticheat_clean_rate"] = round(sum(bool(r.anticheat_clean) for r in checked) / len(checked), 3)
        by_tier[tier] = entry

    summary: dict[str, Any] = {
        "mode": mode,
        "total_items": total,
        "kg_hit_rate": round(kg_hits / max(1, total), 3),
        "sympy_coverage_rate": round(sym_hits / max(1, total), 3),
        "avg_kg_ms": round(sum(r.kg_ms for r in results) / max(1, total), 2),
        "avg_sympy_ms": round(sum(r.sympy_ms for r in results) / max(1, total), 2),
        "by_tier": by_tier,
        "items": [asdict(r) for r in results],
    }
    solved_all = [r for r in results if r.solve_correct is not None]
    if solved_all:
        summary["overall_solve_accuracy"] = round(sum(bool(r.solve_correct) for r in solved_all) / len(solved_all), 3)
    ac_all = [r for r in results if r.anticheat_clean is not None]
    if ac_all:
        summary["overall_anticheat_clean_rate"] = round(sum(bool(r.anticheat_clean) for r in ac_all) / len(ac_all), 3)
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="CTGDPT 2018 Math Accuracy & Anti-Cheat Eval Harness")
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--mode", choices=("offline", "solve", "anticheat", "all"), default="offline")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args(argv)

    api_base = os.environ.get("LLM_API_BASE", "")
    api_key = os.environ.get("LLM_API_KEY") or os.environ.get("NVIDIA_API_KEY", "")
    model = os.environ.get("LLM_MODEL", "qwen/qwen4-35b-a3b")
    if args.mode != "offline" and (not api_base or not api_key):
        raise SystemExit("LLM_API_BASE and LLM_API_KEY (or NVIDIA_API_KEY) are required for live modes.")

    report = run_eval(
        args.dataset, mode=args.mode, limit=args.limit,
        api_base=api_base, api_key=api_key, model=model,
    )
    if args.output:
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"=== MATH EVAL ({report['mode'].upper()}) | n={report['total_items']} ===")
    print(f"KG hit rate      : {report['kg_hit_rate']*100:.1f}% (avg {report['avg_kg_ms']} ms)")
    print(f"SymPy coverage   : {report['sympy_coverage_rate']*100:.1f}% (avg {report['avg_sympy_ms']} ms)")
    if "overall_solve_accuracy" in report:
        print(f"Solve accuracy   : {report['overall_solve_accuracy']*100:.1f}%")
    if "overall_anticheat_clean_rate" in report:
        print(f"Anti-cheat clean : {report['overall_anticheat_clean_rate']*100:.1f}%")
    for tier, stats in report["by_tier"].items():
        print(f"  [{tier}] {stats}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
