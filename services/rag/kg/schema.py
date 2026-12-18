"""Schema and structural/DAG/LaTeX invariants for the Knowledge & Strategy Graph."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

VALID_NODE_TYPES = frozenset({"concept", "theorem", "formula", "method", "pitfall"})
VALID_RELATIONS = frozenset({
    "REQUIRES",
    "PART_OF",
    "FAST_METHOD_FOR",
    "STANDARD_METHOD_FOR",
    "HAS_PITFALL",
    "CROSS_SUBJECT_USES",
})
VALID_SCOPES = frozenset({"global", "class"})
VALID_EXAM_COSTS = frozenset({"fast", "standard", ""})


class GraphValidationError(ValueError):
    """Raised when a Knowledge Graph violates structural, DAG, or LaTeX invariants."""


@dataclass(frozen=True)
class KgNode:
    id: str
    subject: str
    grade: int
    node_type: str
    title: str
    summary_card: str
    curriculum_version: str = "gdpt_2018"
    scope: str = "global"
    class_id: str | None = None
    keywords: tuple[str, ...] = ()
    trigger_pattern: str = ""
    valid_when: str = ""
    invalid_when: str = ""
    exam_cost: str = ""
    source_ref: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> KgNode:
        return cls(
            id=str(data["id"]).strip(),
            subject=str(data["subject"]).strip().lower(),
            grade=int(data["grade"]),
            node_type=str(data["node_type"]).strip().lower(),
            title=str(data["title"]).strip(),
            summary_card=str(data["summary_card"]).strip(),
            curriculum_version=str(data.get("curriculum_version") or "gdpt_2018").strip(),
            scope=str(data.get("scope") or "global").strip().lower(),
            class_id=str(data["class_id"]).strip() if data.get("class_id") else None,
            keywords=tuple(str(k).strip() for k in (data.get("keywords") or ()) if str(k).strip()),
            trigger_pattern=str(data.get("trigger_pattern") or "").strip(),
            valid_when=str(data.get("valid_when") or "").strip(),
            invalid_when=str(data.get("invalid_when") or "").strip(),
            exam_cost=str(data.get("exam_cost") or "").strip().lower(),
            source_ref=str(data.get("source_ref") or "").strip(),
        )


@dataclass(frozen=True)
class KgEdge:
    src_id: str
    dst_id: str
    relation: str
    weight: float = 1.0
    source_ref: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> KgEdge:
        return cls(
            src_id=str(data["src_id"]).strip(),
            dst_id=str(data["dst_id"]).strip(),
            relation=str(data["relation"]).strip().upper(),
            weight=float(data.get("weight", 1.0)),
            source_ref=str(data.get("source_ref") or "").strip(),
        )


def _balanced_inline_dollars(text: str) -> bool:
    """Verify unescaped $ delimiters are balanced in a summary_card."""
    stripped = re.sub(r"\\\$", "", text)
    # Remove display $$...$$ pairs first
    stripped = re.sub(r"\$\$[^$]+\$\$", "", stripped)
    return stripped.count("$") % 2 == 0


def _balanced_braces(text: str) -> bool:
    depth = 0
    escaped = False
    for ch in text:
        if escaped:
            escaped = False
            continue
        if ch == "\\":
            escaped = True
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth < 0:
                return False
    return depth == 0


def validate_graph(nodes: list[KgNode], edges: list[KgEdge]) -> list[str]:
    """Validate structural invariants, DAG acyclicity on REQUIRES, and LaTeX balance.

    Returns a list of error strings (empty list means valid).
    """
    errors: list[str] = []
    by_id: dict[str, KgNode] = {}

    for node in nodes:
        if not node.id:
            errors.append("node missing id")
            continue
        if node.id in by_id:
            errors.append(f"duplicate node id: {node.id}")
        by_id[node.id] = node
        if node.node_type not in VALID_NODE_TYPES:
            errors.append(f"{node.id}: invalid node_type={node.node_type!r}")
        if node.scope not in VALID_SCOPES:
            errors.append(f"{node.id}: invalid scope={node.scope!r}")
        if node.scope == "class" and not node.class_id:
            errors.append(f"{node.id}: class-scoped node missing class_id")
        if not 1 <= node.grade <= 12:
            errors.append(f"{node.id}: grade out of range 1..12: {node.grade}")
        if not node.title or not node.summary_card:
            errors.append(f"{node.id}: empty title or summary_card")
        if node.exam_cost not in VALID_EXAM_COSTS:
            errors.append(f"{node.id}: invalid exam_cost={node.exam_cost!r}")
        if node.node_type == "method" and not node.valid_when:
            errors.append(f"{node.id}: method node must declare valid_when preconditions")
        if not _balanced_inline_dollars(node.summary_card):
            errors.append(f"{node.id}: unbalanced $ LaTeX delimiters in summary_card")
        if not _balanced_braces(node.summary_card):
            errors.append(f"{node.id}: unbalanced {{}} braces in summary_card")

    req_adj: dict[str, list[str]] = {}
    for edge in edges:
        if edge.relation not in VALID_RELATIONS:
            errors.append(f"edge {edge.src_id}->{edge.dst_id}: invalid relation={edge.relation!r}")
        if edge.src_id not in by_id:
            errors.append(f"dangling edge src_id={edge.src_id!r}")
        if edge.dst_id not in by_id:
            errors.append(f"dangling edge dst_id={edge.dst_id!r}")
        if edge.src_id == edge.dst_id:
            errors.append(f"self-loop edge on {edge.src_id!r}")
        if edge.relation == "REQUIRES" and edge.src_id in by_id and edge.dst_id in by_id:
            req_adj.setdefault(edge.src_id, []).append(edge.dst_id)

    # Cycle detection (DFS 3-color) on REQUIRES edges: prerequisite graph must be a strict DAG.
    color: dict[str, int] = {}

    def _has_cycle(u: str) -> bool:
        color[u] = 1
        for v in req_adj.get(u, ()):
            st = color.get(v, 0)
            if st == 1:
                errors.append(f"REQUIRES cycle detected involving {u} -> {v}")
                return True
            if st == 0 and _has_cycle(v):
                return True
        color[u] = 2
        return False

    for nid in req_adj:
        if color.get(nid, 0) == 0:
            _has_cycle(nid)

    return errors


def load_graph_json(path: str | Path, *, strict: bool = True) -> tuple[list[KgNode], list[KgEdge]]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    nodes = [KgNode.from_dict(item) for item in raw.get("nodes") or ()]
    edges = [KgEdge.from_dict(item) for item in raw.get("edges") or ()]
    if strict:
        errs = validate_graph(nodes, edges)
        if errs:
            raise GraphValidationError("; ".join(errs[:10]))
    return nodes, edges
