"""RAGAS-style quality evaluation & Cross-Encoder Reranking A/B benchmark.

Runs against a live indexed corpus (e.g. inside ``lumi-ai-1``) and reports:
  - Retrieval A/B: WITHOUT reranking vs WITH reranking (latency, Hit@1, Hit@3, MRR)
  - Dynamic Top-K score-gap pruning impact (avg chunks, Context Precision, LLM latency)
  - 4 standard RAGAS metrics scored by an independent LLM judge:
      * Faithfulness
      * Answer Relevancy
      * Context Precision
      * Context Recall

Example usage (inside the AI container):
    python -m rag.eval.ragas_eval \
        --class-id <CLASS_UUID> \
        --doc-id <DOC_UUID> \
        --version-id <VER_UUID> \
        --title "nâng cao" \
        --output /tmp/ragas_report.json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any
from uuid import UUID

DEFAULT_DATASET = Path(__file__).with_name("golden_math12_sample.json")
DEFAULT_JUDGE_MODEL = "nvidia/nemotron-3.5-super-vl-120b-a12b"
DEFAULT_API_BASE = "https://integrate.api.nvidia.com/v1"


def chat_completion(
    *,
    api_base: str,
    api_key: str,
    model: str,
    prompt: str,
    max_tokens: int = 512,
    timeout: float = 45.0,
) -> str:
    payload: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.0,
        "max_tokens": max_tokens,
        "stream": False,
    }
    if any(k in model.lower() for k in ("nemotron", "qwen")):
        payload["chat_template_kwargs"] = {"enable_thinking": False}
    url = api_base.rstrip("/") + "/chat/completions"
    body = json.dumps(payload).encode("utf-8")
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    for attempt in range(4):
        req = urllib.request.Request(url, data=body, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            return str((data["choices"][0]["message"].get("content") or "")).strip()
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 502, 503) and attempt < 3:
                time.sleep(2.5 * (attempt + 1))
                continue
            raise
    raise RuntimeError("chat_completion retries exhausted")


def parse_judge_json(raw: str) -> dict[str, Any]:
    """Parse JSON from an LLM judge defensively (handles fenced blocks and stray backslashes)."""
    text = (raw or "").strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError(f"Judge response missing JSON object: {text[:160]}")
    snippet = text[start : end + 1]
    try:
        return json.loads(snippet)
    except json.JSONDecodeError:
        sanitized = re.sub(r'\\(?!["\\/bfnrtu])', r"\\\\", snippet)
        try:
            return json.loads(sanitized)
        except json.JSONDecodeError:
            extracted: dict[str, Any] = {}
            for key in ("faithfulness", "answer_relevancy", "context_precision", "context_recall"):
                m = re.search(rf'"{key}"\s*:\s*([0-9]+(?:\.[0-9]+)?)', snippet)
                if m:
                    extracted[key] = float(m.group(1))
            if len(extracted) == 4:
                extracted["note"] = "parsed_via_regex_fallback"
                return extracted
            raise


def item_pages(rec: dict[str, Any]) -> set[int]:
    pages: set[int] = set()
    for p in rec.get("pages") or ():
        if isinstance(p, int):
            pages.add(p)
    if isinstance(rec.get("page"), int):
        pages.add(rec["page"])
    for sp in rec.get("source_spans") or ():
        if isinstance(sp, dict) and isinstance(sp.get("page"), int):
            pages.add(sp["page"])
    return pages


def rank_hit(
    items: list[dict[str, Any]],
    expected_pages: list[int],
    expected_terms: list[str],
    *,
    top_k: int = 5,
) -> int | None:
    exp_pages = set(expected_pages)
    for rank, rec in enumerate(items[:top_k], start=1):
        pages = item_pages(rec)
        txt = (rec.get("text") or "").lower()
        page_ok = bool(pages & exp_pages) if pages else False
        term_hits = sum(1 for t in expected_terms if t.lower() in txt)
        if page_ok or term_hits >= max(1, len(expected_terms) - 1):
            return rank
    return None


def score_ragas_case(
    *,
    api_base: str,
    api_key: str,
    judge_model: str,
    question: str,
    ground_truth: str,
    contexts: list[str],
    answer: str,
) -> dict[str, Any]:
    ctx_joined = "\n\n---\n\n".join(contexts)[:3800]
    prompt = (
        "You are a strict RAGAS evaluator. Score the RAG output on 4 standard RAGAS metrics in [0.0, 1.0].\n"
        "Return ONLY valid JSON with keys:\n"
        '- "faithfulness": float (fraction of atomic claims in Answer directly supported by Contexts)\n'
        '- "answer_relevancy": float (how directly and completely Answer addresses Question)\n'
        '- "context_precision": float (fraction of top Contexts actually relevant to Question, weighted toward earlier chunks)\n'
        '- "context_recall": float (fraction of key facts in Ground Truth covered by Contexts)\n'
        '- "note": short 1-sentence reason in plain ASCII/Vietnamese without LaTeX backslashes\n\n'
        f"Question: {question}\n"
        f"Ground Truth: {ground_truth}\n"
        f"Contexts ({len(contexts)} chunks):\n{ctx_joined}\n\n"
        f"Answer:\n{answer}\n\nJSON:"
    )
    raw = chat_completion(
        api_base=api_base,
        api_key=api_key,
        model=judge_model,
        prompt=prompt,
        max_tokens=320,
    )
    parsed = parse_judge_json(raw)
    return {
        "faithfulness": max(0.0, min(1.0, float(parsed.get("faithfulness", 0.0)))),
        "answer_relevancy": max(0.0, min(1.0, float(parsed.get("answer_relevancy", 0.0)))),
        "context_precision": max(0.0, min(1.0, float(parsed.get("context_precision", 0.0)))),
        "context_recall": max(0.0, min(1.0, float(parsed.get("context_recall", 0.0)))),
        "note": str(parsed.get("note", ""))[:160],
    }


def summarize_metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    def _mrr(ranks: list[int | None]) -> float:
        return sum((1.0 / r if r else 0.0) for r in ranks) / max(1, len(ranks))

    def _hit(ranks: list[int | None], k: int) -> float:
        return sum(1 for r in ranks if r is not None and r <= k) / max(1, len(ranks))

    ranks_no = [r["rank_no_rr"] for r in rows]
    ranks_rr = [r["rank_rr"] for r in rows]
    total_ms = sorted(r["total_ms"] for r in rows)
    p90_idx = min(len(total_ms) - 1, max(0, int(len(total_ms) * 0.9) - 1))

    ragas_summary: dict[str, dict[str, float]] = {}
    for metric in ("faithfulness", "answer_relevancy", "context_precision", "context_recall"):
        vals = [r["ragas"][metric] for r in rows]
        ragas_summary[metric] = {
            "mean": round(statistics.mean(vals), 4),
            "median": round(statistics.median(vals), 4),
            "min": round(min(vals), 4),
        }

    return {
        "count": len(rows),
        "reranking_ab": {
            "without_rerank": {
                "median_ms": round(statistics.median(r["ms_no_rr"] for r in rows), 1),
                "mean_ms": round(statistics.mean(r["ms_no_rr"] for r in rows), 1),
                "hit_at_1": round(_hit(ranks_no, 1), 4),
                "hit_at_3": round(_hit(ranks_no, 3), 4),
                "mrr": round(_mrr(ranks_no), 4),
            },
            "with_rerank": {
                "median_ms": round(statistics.median(r["ms_rr"] for r in rows), 1),
                "mean_ms": round(statistics.mean(r["ms_rr"] for r in rows), 1),
                "hit_at_1": round(_hit(ranks_rr, 1), 4),
                "hit_at_3": round(_hit(ranks_rr, 3), 4),
                "mrr": round(_mrr(ranks_rr), 4),
            },
            "median_overhead_ms": round(
                statistics.median(r["ms_rr"] - r["ms_no_rr"] for r in rows), 1
            ),
        },
        "avg_chunks_sent_to_llm": round(statistics.mean(r["chunks_sent"] for r in rows), 2),
        "e2e_latency_ms": {
            "median": round(statistics.median(total_ms), 1),
            "p90": round(total_ms[p90_idx], 1),
        },
        "ragas": ragas_summary,
    }


def run_live_eval(args: argparse.Namespace) -> dict[str, Any]:
    from app.common.db import Database
    from app.config import Settings
    from app.integrations.document_client import ActiveGrant, GrantSnapshot
    from app.modules.tutor.generation import _attach_trace_arms, _call_retrieve, active_corpora
    from app.modules.tutor.reranking import select_dynamic_topk
    from app.runtime.rag_runtime import RagRuntime
    from rag.retrieval.retrieval import SearchRequest

    dataset = json.loads(Path(args.dataset).read_text(encoding="utf-8"))
    settings = Settings()
    db = Database(settings)
    runtime = RagRuntime(settings, database=db, process_role="api")
    api_key = settings.llm_api_key.get_secret_value()
    api_base = args.api_base or os.environ.get("LLM_API_URL") or DEFAULT_API_BASE
    if api_base.endswith("/chat/completions"):
        api_base = api_base[: -len("/chat/completions")]
    gen_model = args.gen_model or settings.llm_model
    judge_model = args.judge_model or DEFAULT_JUDGE_MODEL

    grant = ActiveGrant(
        document_id=UUID(args.doc_id),
        document_version_id=UUID(args.version_id),
        source_id=str(UUID(args.version_id)),
        title=args.title,
        status="READY",
        version_number=1,
        canonical_sha256=None,
    )
    scope = GrantSnapshot(
        school_id=UUID(args.school_id),
        class_id=UUID(args.class_id),
        grants=(grant,),
    )
    active = list(active_corpora(db, runtime, scope))
    if not active:
        raise RuntimeError(f"No active indexed retriever found for version {args.version_id}")
    _, retriever = active[0]
    allowed = {k for k, c in retriever.children.items() if c["source_id"] == grant.source_id}

    rows: list[dict[str, Any]] = []
    for case in dataset:
        q = case["question"]
        req = SearchRequest(q, scope_source_ids=frozenset({grant.source_id}))

        t0 = time.perf_counter()
        resp_no_rr = _call_retrieve(
            retriever,
            req,
            authorize=lambda ids=allowed: ids,
            query_vector_cache={},
            skip_rerank=True,
            include_trace=True,
            soft_deadline_ms=8000.0,
        )
        ms_no_rr = (time.perf_counter() - t0) * 1000.0
        items_no_rr = resp_no_rr["context"]["items"]

        t0 = time.perf_counter()
        resp_rr = _call_retrieve(
            retriever,
            req,
            authorize=lambda ids=allowed: ids,
            query_vector_cache={},
            skip_rerank=False,
            include_trace=True,
            soft_deadline_ms=8000.0,
        )
        ms_rr = (time.perf_counter() - t0) * 1000.0
        items_rr_raw = _attach_trace_arms(resp_rr["context"]["items"], resp_rr, retriever=retriever)
        items_rr = (
            select_dynamic_topk(items_rr_raw, min_k=args.min_k, focused_k=args.focused_k, max_k=args.max_k)
            if args.dynamic_topk
            else items_rr_raw[: args.focused_k]
        )

        passes = (resp_rr.get("trace") or {}).get("passes") or ()
        rr_status = (passes[-1].get("rerank") or {}).get("status") if passes else "unknown"
        scores_preview = [round(float(r["_rerank_score"]), 2) for r in items_rr_raw[:4] if "_rerank_score" in r]

        contexts = [
            f"[Đoạn {i + 1}, Trang {sorted(item_pages(rec))}]\n{(rec.get('text') or '')[:1200]}"
            for i, rec in enumerate(items_rr)
            if rec.get("text")
        ]
        gen_prompt = (
            "Bạn là trợ lý học tập Lumi. CHỈ sử dụng thông tin trong tài liệu dưới đây để trả lời ngắn gọn, "
            "chính xác, dùng LaTeX $...$ và ghi rõ trích dẫn [Trang X]. Không tự bịa thêm kiến thức ngoài tài liệu.\n\n"
            f"Tài liệu:\n{'\n\n---\n\n'.join(contexts)}\n\nCâu hỏi: {q}\nTrả lời:"
        )
        t_gen = time.perf_counter()
        answer = chat_completion(
            api_base=api_base,
            api_key=api_key,
            model=gen_model,
            prompt=gen_prompt,
            max_tokens=512,
        )
        gen_ms = (time.perf_counter() - t_gen) * 1000.0

        ragas = score_ragas_case(
            api_base=api_base,
            api_key=api_key,
            judge_model=judge_model,
            question=q,
            ground_truth=case["ground_truth"],
            contexts=contexts,
            answer=answer,
        )
        row = {
            "id": case["id"],
            "question": q,
            "ms_no_rr": round(ms_no_rr, 1),
            "ms_rr": round(ms_rr, 1),
            "gen_ms": round(gen_ms, 1),
            "total_ms": round(ms_rr + gen_ms, 1),
            "rank_no_rr": rank_hit(items_no_rr, case["expected_pages"], case["expected_terms"]),
            "rank_rr": rank_hit(items_rr_raw, case["expected_pages"], case["expected_terms"]),
            "rerank_status": rr_status,
            "rerank_scores_top4": scores_preview,
            "chunks_sent": len(contexts),
            "ragas": ragas,
        }
        rows.append(row)
        print(
            f"{row['id']} | no_rr={row['ms_no_rr']:.0f}ms(r={row['rank_no_rr']}) | "
            f"rr={row['ms_rr']:.0f}ms(r={row['rank_rr']},{rr_status}) | k={row['chunks_sent']} scores={scores_preview} | "
            f"gen={row['gen_ms']:.0f}ms | F={ragas['faithfulness']:.2f} AR={ragas['answer_relevancy']:.2f} "
            f"CP={ragas['context_precision']:.2f} CR={ragas['context_recall']:.2f}"
        )

    report = {
        "generator_model": gen_model,
        "judge_model": judge_model,
        "dynamic_topk": args.dynamic_topk,
        "summary": summarize_metrics(rows),
        "cases": rows,
    }
    if args.output:
        Path(args.output).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Run RAGAS evaluation and Reranking A/B benchmark.")
    p.add_argument("--dataset", default=str(DEFAULT_DATASET), help="Path to golden evaluation JSON.")
    p.add_argument("--class-id", required=True, help="Class UUID for GrantSnapshot.")
    p.add_argument("--doc-id", required=True, help="Document UUID.")
    p.add_argument("--version-id", required=True, help="Document version UUID.")
    p.add_argument("--school-id", default="00000000-0000-0000-0000-000000000001")
    p.add_argument("--title", default="nâng cao")
    p.add_argument("--api-base", default=None)
    p.add_argument("--gen-model", default=None)
    p.add_argument("--judge-model", default=DEFAULT_JUDGE_MODEL)
    p.add_argument("--dynamic-topk", action=argparse.BooleanOptionalAction, default=True)
    p.add_argument("--min-k", type=int, default=2)
    p.add_argument("--focused-k", type=int, default=3)
    p.add_argument("--max-k", type=int, default=4)
    p.add_argument("--min-faithfulness", type=float, default=None, help="Fail with exit code 2 if below threshold.")
    p.add_argument("--output", default=None, help="Optional JSON report output path.")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    report = run_live_eval(args)
    s = report["summary"]
    print("\n================ RAGAS + RERANKING SUMMARY ================")
    print(json.dumps(s, ensure_ascii=False, indent=2))
    if args.min_faithfulness is not None:
        mean_f = s["ragas"]["faithfulness"]["mean"]
        if mean_f < args.min_faithfulness:
            print(f"FAIL: mean faithfulness {mean_f:.4f} < {args.min_faithfulness:.4f}", file=sys.stderr)
            return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
