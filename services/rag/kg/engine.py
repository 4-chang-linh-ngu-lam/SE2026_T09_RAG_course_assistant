"""In-memory sub-millisecond Knowledge & Strategy Graph traversal engine."""

from __future__ import annotations

import math
import re
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from rag.kg.schema import KgEdge, KgNode, load_graph_json, validate_graph

DEFAULT_SEED_DIR = Path(__file__).with_name("seeds")
_TOKEN_RE = re.compile(r"[0-9a-zA-ZÀ-ỹ]+")

_PREREQ_INTENT_RE = re.compile(
    r"\b(?:tại\s+sao|tai\s+sao|vì\s+sao|vi\s+sao|ở\s+đâu\s+ra|o\s+dau\s+ra|"
    r"không\s+nhớ|khong\s+nho|quên|quen|mất\s+gốc|mat\s+goc|công\s+thức|cong\s+thuc|"
    r"tính\s+như\s+thế\s+nào|tinh\s+nhu\s+the\s+nao|làm\s+sao\s+ra|lam\s+sao\s+ra|"
    r"đạo\s+hàm|dao\s+ham|f'\s*\(|giới\s+hạn|gioi\s+han)\b",
    re.IGNORECASE,
)
_STRATEGY_INTENT_RE = re.compile(
    r"\b(?:giải\s+nhanh|giai\s+nhanh|tối\s+ưu|toi\s+uu|cách\s+nhanh|cach\s+nhanh|"
    r"tìm\s+m|tim\s+m|tham\s+số|tham\s+so|giá\s+trị\s+nguyên|gia\s+tri\s+nguyen|"
    r"cực\s+trị|cuc\s+tri|hàm\s+hợp|ham\s+hop|trị\s+tuyệt\s+đối|tri\s+tuyet\s+doi|"
    r"ghép\s+trục|ghep\s+truc|hàm\s+đặc\s+trưng|ham\s+dac\s+trung|"
    r"tọa\s+độ\s+hóa|toa\s+do\s+hoa|bayes|xác\s+suất\s+có\s+điều\s+kiện|"
    r"cặp\s+số\s+nguyên|trả\s+lời\s+ngắn|lợi\s+nhuận|chi\s+phí)\b",
    re.IGNORECASE,
)


def _fold_accents(text: str) -> str:
    nfd = unicodedata.normalize("NFD", text or "")
    out = "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn")
    return out.replace("đ", "d").replace("Đ", "D").lower()


def _tokenize_ordered(text: str) -> list[str]:
    folded = _fold_accents(text)
    return [tok for tok in _TOKEN_RE.findall(folded) if len(tok) >= 2]


def _tokenize(text: str) -> set[str]:
    return set(_tokenize_ordered(text))


def _bigrams(tokens: list[str]) -> set[str]:
    return {f"{tokens[i]} {tokens[i + 1]}" for i in range(len(tokens) - 1)}


@dataclass
class KgQueryResult:
    entry_nodes: list[KgNode] = field(default_factory=list)
    prerequisites: list[KgNode] = field(default_factory=list)
    methods: list[KgNode] = field(default_factory=list)
    pitfalls: list[KgNode] = field(default_factory=list)
    intent: str = "general"
    elapsed_ms: float = 0.0

    @property
    def is_empty(self) -> bool:
        return not (self.entry_nodes or self.prerequisites or self.methods or self.pitfalls)

    def format_context(self, *, max_chars: int = 1800) -> str:
        """Render a compact Tier-2 background block strictly separated from class docs."""
        if self.is_empty:
            return ""
        sections: list[str] = ["[KIẾN THỨC NỀN & CHIẾN LƯỢC BỔ TRỢ — CTGDPT 2018]"]

        if self.prerequisites:
            sections.append("Kiến thức nền tiền đề:")
            for n in self.prerequisites:
                sections.append(f"- {n.title} (Lớp {n.grade}): {n.summary_card}")

        if self.methods:
            sections.append("Chiến lược giải tối ưu cho kỳ thi:")
            for m in self.methods:
                line = f"- {m.title}: {m.summary_card}"
                if m.valid_when:
                    line += f" | Áp dụng khi: {m.valid_when}"
                if m.invalid_when:
                    line += f" | Tránh dùng khi: {m.invalid_when}"
                sections.append(line)

        if self.pitfalls:
            sections.append("Lưu ý tránh bẫy:")
            for p in self.pitfalls:
                sections.append(f"- {p.title}: {p.summary_card}")

        if not self.prerequisites and not self.methods and self.entry_nodes:
            for n in self.entry_nodes[:2]:
                sections.append(f"- {n.title} (Lớp {n.grade}): {n.summary_card}")

        rendered = "\n".join(sections)
        return rendered[:max_chars].rstrip()


class KnowledgeGraphEngine:
    """Fast in-memory Knowledge & Strategy Graph with strict subject/grade/class scoping."""

    def __init__(self, nodes: list[KgNode], edges: list[KgEdge]) -> None:
        errs = validate_graph(nodes, edges)
        if errs:
            raise ValueError(f"Invalid knowledge graph: {'; '.join(errs[:5])}")
        self.nodes: dict[str, KgNode] = {n.id: n for n in nodes}
        self.edges: list[KgEdge] = list(edges)

        self._out_edges: dict[str, list[KgEdge]] = {}
        self._in_edges: dict[str, list[KgEdge]] = {}
        for edge in self.edges:
            self._out_edges.setdefault(edge.src_id, []).append(edge)
            self._in_edges.setdefault(edge.dst_id, []).append(edge)

        # Precompute normalized token sets, bigrams, and IDF weights for sub-ms entry retrieval.
        self._node_tokens: dict[str, set[str]] = {}
        self._node_bigrams: dict[str, set[str]] = {}
        self._node_phrases: dict[str, tuple[str, ...]] = {}
        df: dict[str, int] = {}
        for nid, node in self.nodes.items():
            text_blob = " ".join([
                node.title,
                " ".join(node.keywords),
                node.trigger_pattern,
                node.summary_card,
            ])
            ordered = _tokenize_ordered(text_blob)
            toks = set(ordered)
            self._node_tokens[nid] = toks
            self._node_bigrams[nid] = _bigrams(ordered)
            self._node_phrases[nid] = tuple(
                _fold_accents(p) for p in (node.title, *node.keywords) if p.strip()
            )
            for t in toks:
                df[t] = df.get(t, 0) + 1
        total_docs = max(1, len(self.nodes))
        self._idf: dict[str, float] = {
            t: math.log((total_docs + 1.0) / (cnt + 1.0)) + 1.0 for t, cnt in df.items()
        }

    @classmethod
    def from_seed_dir(cls, seed_dir: str | Path = DEFAULT_SEED_DIR) -> KnowledgeGraphEngine:
        all_nodes: list[KgNode] = []
        all_edges: list[KgEdge] = []
        for path in sorted(Path(seed_dir).glob("*.json")):
            nodes, edges = load_graph_json(path, strict=True)
            all_nodes.extend(nodes)
            all_edges.extend(edges)
        return cls(all_nodes, all_edges)

    def _allowed(
        self,
        node: KgNode,
        *,
        subject: str | None,
        max_grade: int | None,
        class_id: str | None,
    ) -> bool:
        if subject and node.subject != subject.strip().lower():
            return False
        if max_grade is not None and node.grade > max_grade:
            return False
        if node.scope == "class" and node.class_id != class_id:
            return False
        return True

    def _score_node(
        self,
        node: KgNode,
        q_tokens: set[str],
        q_folded: str,
        q_bigrams: set[str] | None = None,
    ) -> float:
        toks = self._node_tokens.get(node.id, set())
        overlap = q_tokens & toks
        if not overlap:
            return 0.0
        score = sum(self._idf.get(t, 1.0) for t in overlap)
        # Boost contiguous Vietnamese bigram matches (e.g. "xac suat", "dieu kien", "tich phan").
        if q_bigrams:
            bg_overlap = q_bigrams & self._node_bigrams.get(node.id, set())
            score += 2.0 * len(bg_overlap)
        # Boost exact keyword / title phrase hits proportional to phrase length.
        for phrase in self._node_phrases.get(node.id, ()):
            if len(phrase) >= 4 and phrase in q_folded:
                n_words = max(1, len(phrase.split()))
                score += min(9.0, 2.2 * n_words)
        return score

    def query(
        self,
        question: str,
        *,
        subject: str | None = "toan",
        max_grade: int | None = 12,
        class_id: str | None = None,
        context_excerpt: str = "",
        max_entries: int = 3,
        max_prereqs: int = 3,
        max_methods: int = 2,
    ) -> KgQueryResult:
        t0 = time.perf_counter()
        combined = f"{question}\n{context_excerpt[:600]}" if context_excerpt else question
        q_ordered = _tokenize_ordered(combined)
        q_tokens = set(q_ordered)
        q_bigrams = _bigrams(q_ordered)
        q_folded = _fold_accents(combined)
        if not q_tokens:
            return KgQueryResult(elapsed_ms=0.0)

        wants_prereq = bool(_PREREQ_INTENT_RE.search(question))
        wants_strategy = bool(_STRATEGY_INTENT_RE.search(question))
        if wants_strategy and wants_prereq:
            intent = "both"
        elif wants_strategy:
            intent = "strategy"
        elif wants_prereq:
            intent = "prerequisite"
        else:
            intent = "general"

        # 1. Rank Entry Nodes inside the scoped subgraph.
        scored_concepts: list[tuple[float, KgNode]] = []
        scored_methods: list[tuple[float, KgNode]] = []
        for node in self.nodes.values():
            if not self._allowed(node, subject=subject, max_grade=max_grade, class_id=class_id):
                continue
            sc = self._score_node(node, q_tokens, q_folded, q_bigrams)
            if sc <= 1.5:
                continue
            if node.node_type == "method":
                scored_methods.append((sc, node))
            elif node.node_type != "pitfall":
                scored_concepts.append((sc, node))

        scored_concepts.sort(key=lambda x: (-x[0], -x[1].grade, x[1].id))
        best_concept_score = scored_concepts[0][0] if scored_concepts else 0.0
        min_entry_score = max(1.5, 0.35 * best_concept_score)
        entry_nodes = [n for sc, n in scored_concepts if sc >= min_entry_score][:max_entries]
        entry_ids = {n.id for n in entry_nodes}

        # 2. Traverse REQUIRES (1-2 hops backward) for prerequisite gap filling.
        prereq_scores: dict[str, float] = {}
        frontier: list[tuple[str, float, int]] = [(n.id, 1.0, 0) for n in entry_nodes]
        visited_req: set[str] = set(entry_ids)
        while frontier:
            cur_id, cur_w, depth = frontier.pop(0)
            if depth >= 2:
                continue
            for edge in self._out_edges.get(cur_id, ()):
                if edge.relation != "REQUIRES":
                    continue
                target = self.nodes.get(edge.dst_id)
                if target is None or not self._allowed(
                    target, subject=subject, max_grade=max_grade, class_id=class_id
                ):
                    continue
                # Score prerequisites by graph weight + lexical affinity to the question.
                q_aff = self._score_node(target, _tokenize(question), _fold_accents(question))
                rank_w = cur_w * edge.weight * (0.7 ** depth) + 0.35 * q_aff
                if target.id not in entry_ids:
                    prereq_scores[target.id] = max(prereq_scores.get(target.id, 0.0), rank_w)
                if target.id not in visited_req:
                    visited_req.add(target.id)
                    frontier.append((target.id, cur_w * edge.weight, depth + 1))

        prereq_ranked = sorted(
            prereq_scores.items(),
            key=lambda kv: (-kv[1], self.nodes[kv[0]].grade, kv[0]),
        )
        prerequisites = [self.nodes[nid] for nid, _ in prereq_ranked[:max_prereqs]]

        # 3. Multi-Seed Bridge for Exam Strategy Methods (FAST_METHOD_FOR) + Pitfalls.
        method_scores: dict[str, float] = {n.id: sc for sc, n in scored_methods}
        seed_pool = entry_ids | {p.id for p in prerequisites[:2]}
        for sid in seed_pool:
            for edge in self._in_edges.get(sid, ()):
                if edge.relation not in {"FAST_METHOD_FOR", "STANDARD_METHOD_FOR"}:
                    continue
                mnode = self.nodes.get(edge.src_id)
                if mnode is None or not self._allowed(
                    mnode, subject=subject, max_grade=max_grade, class_id=class_id
                ):
                    continue
                fast_bonus = 2.0 if edge.relation == "FAST_METHOD_FOR" else 0.5
                method_scores[mnode.id] = method_scores.get(mnode.id, 0.0) + fast_bonus * edge.weight

        methods: list[KgNode] = []
        if intent in {"strategy", "both"} or scored_methods:
            ranked_methods = sorted(
                method_scores.items(),
                key=lambda kv: (-kv[1], 0 if self.nodes[kv[0]].exam_cost == "fast" else 1, kv[0]),
            )
            methods = [self.nodes[mid] for mid, sc in ranked_methods[:max_methods] if sc >= 2.0]

        pitfall_ids: list[str] = []
        for m in methods:
            for edge in self._out_edges.get(m.id, ()):
                if edge.relation == "HAS_PITFALL" and edge.dst_id not in pitfall_ids:
                    pnode = self.nodes.get(edge.dst_id)
                    if pnode is not None and self._allowed(
                        pnode, subject=subject, max_grade=max_grade, class_id=class_id
                    ):
                        pitfall_ids.append(pnode.id)
        pitfalls = [self.nodes[pid] for pid in pitfall_ids[:2]]

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return KgQueryResult(
            entry_nodes=entry_nodes,
            prerequisites=prerequisites,
            methods=methods,
            pitfalls=pitfalls,
            intent=intent,
            elapsed_ms=round(elapsed_ms, 3),
        )
