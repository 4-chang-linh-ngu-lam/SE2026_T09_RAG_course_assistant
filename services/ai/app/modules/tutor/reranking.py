"""Cross-encoder group scoring and soft-deadline-aware candidate reranking."""

from __future__ import annotations

import inspect
import math
import time
from threading import Event

from rag.search.text_reranking import PairBudgetError
from rag.serving.circuit_breaker import CircuitOpenError

from app.common.errors import AppError


def _call_reranker_score(reranker, query: str, docs: list[str], *, deadline: float | None):
    params = inspect.signature(reranker.score).parameters
    accepts_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    if deadline is not None and (accepts_kw or "deadline" in params):
        return reranker.score(query, docs, deadline=deadline)
    return reranker.score(query, docs)


def _rerank_texts(record: dict, retrievers: dict) -> list[str]:
    """Texts to score for one fused record: its children (each fits the pair budget)."""
    retriever = retrievers.get(record.get("source_id"))
    child_ids = record.get("child_ids") or ()
    if retriever is not None and child_ids:
        texts = [
            retriever.children[cid]["search_text"]
            for cid in child_ids
            if cid in retriever.children and retriever.children[cid].get("search_text", "").strip()
        ]
        if texts:
            return texts
    text = record.get("search_text") or record.get("text") or ""
    return [text] if text.strip() else []


def _score_groups_with_status(
    reranker,
    question: str,
    groups: list[list[str]],
    *,
    deadline: float | None = None,
    cancelled: Event | None = None,
) -> tuple[list[float | None], bool]:
    """Max cross-encoder score per group and whether soft deadline cut scoring short."""
    if cancelled is not None and cancelled.is_set():
        raise AppError(409)
    flat_positions = [(gi, txt) for gi, grp in enumerate(groups) for txt in grp]
    if not flat_positions:
        return [None] * len(groups), False
    if deadline is not None and time.monotonic() >= deadline:
        return [None] * len(groups), True

    flat = [txt for _, txt in flat_positions]
    try:
        scores, _ = _call_reranker_score(reranker, question, flat, deadline=deadline)
        values = [float(x) for x in scores]
        if len(values) != len(flat):
            raise ValueError("reranker output length")
        out: list[float | None] = []
        cursor = 0
        for group in groups:
            chunk = values[cursor : cursor + len(group)]
            cursor += len(group)
            out.append(max(chunk) if chunk and all(math.isfinite(v) for v in chunk) else None)
        return out, False
    except CircuitOpenError:
        raise
    except TimeoutError:
        return [None] * len(groups), True
    except PairBudgetError:
        pass  # One over-budget text must not cancel the reranking of every other candidate.

    fits_fn = getattr(reranker, "fits_pair_budget", None)
    if callable(fits_fn):
        if cancelled is not None and cancelled.is_set():
            raise AppError(409)
        if deadline is not None and time.monotonic() >= deadline:
            return [None] * len(groups), True
        fitting_positions = [(gi, txt) for gi, txt in flat_positions if fits_fn(question, txt)]
        if fitting_positions:
            try:
                f_scores, _ = _call_reranker_score(
                    reranker, question, [txt for _, txt in fitting_positions], deadline=deadline
                )
                f_vals = [float(x) for x in f_scores]
                if len(f_vals) != len(fitting_positions):
                    raise ValueError("reranker output length")
                per_group: list[list[float]] = [[] for _ in groups]
                for (gi, _), val in zip(fitting_positions, f_vals):
                    if math.isfinite(val):
                        per_group[gi].append(val)
                return [max(vals) if vals else None for vals in per_group], False
            except CircuitOpenError:
                raise
            except TimeoutError:
                return [None] * len(groups), True
            except PairBudgetError:
                pass

    out = [None] * len(groups)
    deadline_hit = False
    for gi, group in enumerate(groups):
        if cancelled is not None and cancelled.is_set():
            raise AppError(409)
        if deadline is not None and time.monotonic() >= deadline:
            deadline_hit = True
            break
        if not group:
            continue
        try:
            scores, _ = _call_reranker_score(reranker, question, group, deadline=deadline)
            values = [float(x) for x in scores]
            if len(values) != len(group):
                raise ValueError("reranker output length")
            out[gi] = max(values) if values and all(math.isfinite(v) for v in values) else None
        except CircuitOpenError:
            raise
        except TimeoutError:
            deadline_hit = True
            break
        except PairBudgetError:
            if len(group) > 1:
                child_vals: list[float] = []
                for txt in group:
                    if cancelled is not None and cancelled.is_set():
                        raise AppError(409)
                    if deadline is not None and time.monotonic() >= deadline:
                        deadline_hit = True
                        break
                    try:
                        c_scores, _ = _call_reranker_score(
                            reranker, question, [txt], deadline=deadline
                        )
                        c_vals = [float(x) for x in c_scores]
                        if len(c_vals) == 1 and math.isfinite(c_vals[0]):
                            child_vals.append(c_vals[0])
                    except CircuitOpenError:
                        raise
                    except TimeoutError:
                        deadline_hit = True
                        break
                    except (PairBudgetError, ValueError, RuntimeError):
                        pass
                if child_vals:
                    out[gi] = max(child_vals)
                if deadline_hit:
                    break
        except (ValueError, RuntimeError):
            out[gi] = None
    return out, deadline_hit


def _rerank_candidates_with_status(
    reranker,
    question: str,
    candidates: list[dict],
    retrievers: dict,
    *,
    deadline: float | None = None,
    cancelled: Event | None = None,
) -> tuple[list[dict] | None, str]:
    """Order fused candidates by cross-encoder score; unscorable ones follow in RRF order."""
    try:
        scores, deadline_hit = _score_groups_with_status(
            reranker,
            question,
            [_rerank_texts(rec, retrievers) for rec in candidates],
            deadline=deadline,
            cancelled=cancelled,
        )
    except (CircuitOpenError, ValueError, RuntimeError):
        return None, "failed_fallback_rrf"
    scored = [idx for idx, score in enumerate(scores) if score is not None]
    if len(scored) < 2:
        return None, ("skipped_soft_deadline" if deadline_hit else "failed_fallback_rrf")
    scored_rows = [
        {**candidates[idx], "_rerank_score": float(scores[idx])}
        for idx in sorted(scored, key=lambda idx: (-scores[idx], idx))
    ]
    unscored_rows = [candidates[idx] for idx in range(len(candidates)) if scores[idx] is None]
    status = "applied_partial" if len(scored) < len(candidates) else "applied"
    return scored_rows + unscored_rows, status


def select_dynamic_topk(
    rows: list[dict],
    *,
    min_k: int = 2,
    focused_k: int = 3,
    max_k: int = 4,
) -> list[dict]:
    """Scale-invariant score-gated dynamic Top-K using cross-encoder score gaps.

    Works across probability-like [0, 1] scores, standard logits, and compressed
    logit scales (e.g. ``nemotron-3.5-rerank-1b``). Prunes trailing low-relevance
    chunks down to ``[min_k, focused_k]`` when top hits clearly separate from the
    tail, while preserving up to ``max_k`` when scores are flat/tied or unavailable.
    """
    if len(rows) <= min_k:
        return rows
    scores: list[float] = []
    for row in rows[:max_k]:
        val = row.get("_rerank_score")
        if val is None:
            val = row.get("rerank_score")
        if val is None:
            val = row.get("reranker_score")
        if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val):
            scores.append(float(val))
        else:
            break
    if len(scores) >= min_k:
        top1 = scores[0]
        tail = scores[-1]
        span = top1 - tail
        is_prob = 0.0 <= top1 <= 1.0 and all(0.0 <= s <= 1.0 for s in scores)
        for idx in range(min_k, min(len(scores), focused_k + 1)):
            gap = top1 - scores[idx]
            if is_prob:
                if top1 >= 0.65 and (gap >= 0.25 or scores[idx] < 0.30):
                    return rows[:idx]
            else:
                if gap >= 2.5 or (span >= 0.12 and gap >= 0.65 * span):
                    return rows[:idx]
        if len(scores) >= focused_k:
            if (is_prob and top1 >= 0.65 and span >= 0.20) or (not is_prob and span >= 0.10):
                return rows[:focused_k]
    return rows[:max_k]


