"""Token-budget multi-need packing with per-branch coverage floor."""
from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping, Sequence

NEED_COVERAGE_VERSION = "need-coverage-1"


def _default_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, (len(text) + 1) // 2)


def pack_need_coverage(
    branch_records: Sequence[Sequence[dict]],
    *,
    max_records: int = 10,
    max_tokens: int = 2400,
    per_source: int = 6,
    token_counter: Callable[[str], int] | None = None,
) -> list[dict]:
    """Pack retrieved branch results guaranteeing at least 1 hit per covered need within token budget."""
    non_empty = [list(branch) for branch in (branch_records or ()) if branch]
    if not non_empty or max_records <= 0 or max_tokens <= 0 or per_source <= 0:
        return []

    count_tokens = token_counter or _default_tokens
    packed: list[dict] = []
    per_src_counts: Counter[str] = Counter()
    seen_keys: set[tuple[str, str]] = set()
    cursors = [0] * len(non_empty)
    used_tokens = 0

    def _take_next(branch_idx: int) -> bool:
        nonlocal used_tokens
        branch = non_empty[branch_idx]
        while cursors[branch_idx] < len(branch):
            raw = branch[cursors[branch_idx]]
            cursors[branch_idx] += 1
            if not isinstance(raw, Mapping):
                continue
            rec = dict(raw)
            sid = str(rec.get("source_id") or "")
            if per_src_counts[sid] >= per_source:
                continue
            cid = rec.get("id")
            text = str(rec.get("text") or "")
            key = (sid, cid) if isinstance(cid, str) and cid else (sid, text[:120])
            if key in seen_keys:
                continue
            tok = max(0, int(count_tokens(text)))
            if packed and used_tokens + tok > max_tokens:
                continue
            seen_keys.add(key)
            per_src_counts[sid] += 1
            used_tokens += tok
            packed.append(rec)
            return True
        return False

    # Pass 1: coverage floor — take top eligible item from each non-empty branch.
    for b_idx in range(len(non_empty)):
        if len(packed) >= max_records:
            return packed
        _take_next(b_idx)

    # Pass 2: round-robin remaining token & count budget across branches.
    while len(packed) < max_records:
        progressed = False
        for b_idx in range(len(non_empty)):
            if len(packed) >= max_records:
                return packed
            if _take_next(b_idx):
                progressed = True
        if not progressed:
            break
    return packed
