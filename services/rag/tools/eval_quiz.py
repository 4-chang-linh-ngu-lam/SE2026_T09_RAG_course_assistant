"""Offline/live quiz generation evaluation CLI for GroundedTaskPipeline + run_job."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

from rag.chunking.chunking import chunk_text
from rag.generation.eval.metrics import quiz_report
from rag.generation.openai_compatible import OpenAICompatibleGenerator
from rag.generation.pipeline import GroundedTaskPipeline
from rag.generation.rag_generation import LlamaGenerator
from rag.generation.tasks.quiz.blueprint import ITEM_TYPES, parse_quiz_spec
from rag.generation.tasks.quiz.facts import LEVELS
from rag.generation.tasks.quiz.job import run_job
from rag.generation.tasks.quiz.knowledge_units import (
    KnowledgeUnit,
    build_knowledge_units,
    is_exercise_record,
    resolve_topic_units,
)
from rag.indexing.canonical_text import canonical_to_markdown
from rag.retrieval.canonical_harness import LexicalTokenBudget

DEFAULT_SAMPLE_RECORDS = [
    {
        "id": "sample-phys-1",
        "source_id": "sgk-vat-li-8",
        "document_version_id": "sgk-vat-li-8",
        "section_path": ["Chương 1", "Bài 2. Vận tốc"],
        "text": (
            "Vận tốc cho biết mức độ nhanh hay chậm của chuyển động. "
            "Công thức tính vận tốc là v = s / t, trong đó s là quãng đường đi được và t là thời gian đi hết quãng đường đó. "
            "Đơn vị hợp pháp của vận tốc là m/s và km/h. "
            "Một ô tô đi quãng đường 120 km trong 2 giờ thì có vận tốc là 60 km/h."
        ),
    },
    {
        "id": "sample-math-1",
        "source_id": "sgk-vat-li-8",
        "document_version_id": "sgk-vat-li-8",
        "section_path": ["Chương 2", "Bài 1. Định lý Pythagore"],
        "text": (
            "Trong một tam giác vuông, bình phương độ dài của cạnh huyền bằng tổng bình phương độ dài của hai cạnh góc vuông. "
            "Nếu tam giác ABC vuông tại A thì BC^2 = AB^2 + AC^2. "
            "Nếu một tam giác có bình phương một cạnh bằng tổng bình phương hai cạnh kia thì tam giác đó là tam giác vuông."
        ),
    },
    {
        "id": "sample-ex-1",
        "source_id": "sgk-vat-li-8",
        "document_version_id": "sgk-vat-li-8",
        "section_path": ["Chương 1", "Bài tập"],
        "unit_kind": "exercise",
        "text": "Bài 1. Một người đi xe đạp đi được 15 km trong 1 giờ. Tính vận tốc của người đó.",
    },
]


def _normalize_records(raw_records: list[dict[str, Any]], *, source_id: str) -> list[dict[str, Any]]:
    normalized = []
    offset = 0
    for idx, rec in enumerate(raw_records):
        text = str(rec.get("text", "")).strip()
        if not text:
            continue
        spans = rec.get("source_spans") or [
            {"start": 0, "end": len(text), "source_start": offset, "source_end": offset + len(text)}
        ]
        offset += len(text) + 2
        normalized.append(
            {
                "id": str(rec.get("id") or f"rec-{idx + 1}"),
                "source_id": str(rec.get("source_id") or source_id),
                "document_version_id": str(rec.get("document_version_id") or source_id),
                "section_path": list(rec.get("section_path") or ["Nội dung tài liệu"]),
                "text": text,
                "source_spans": spans,
                **({"unit_kind": rec["unit_kind"]} if rec.get("unit_kind") else {}),
            }
        )
    return normalized


def load_fixture_units(
    fixture: Path | None,
    *,
    count_tokens,
) -> tuple[list[KnowledgeUnit], str]:
    if fixture is None:
        records = _normalize_records(DEFAULT_SAMPLE_RECORDS, source_id="sgk-vat-li-8")
        units = build_knowledge_units(
            records,
            count_tokens=count_tokens,
            max_tokens=450,
            is_exercise=is_exercise_record,
        )
        return units, "sgk-vat-li-8"

    source_id = fixture.stem
    suffix = fixture.suffix.lower()
    raw_text = fixture.read_text(encoding="utf-8")
    if suffix == ".json":
        parsed = json.loads(raw_text)
        if isinstance(parsed, dict) and "records" in parsed:
            records = _normalize_records(list(parsed["records"]), source_id=source_id)
            units = build_knowledge_units(
                records,
                count_tokens=count_tokens,
                max_tokens=450,
                is_exercise=is_exercise_record,
            )
            return units, records[0]["document_version_id"] if records else source_id
        if isinstance(parsed, list):
            records = _normalize_records(parsed, source_id=source_id)
            units = build_knowledge_units(
                records,
                count_tokens=count_tokens,
                max_tokens=450,
                is_exercise=is_exercise_record,
            )
            return units, records[0]["document_version_id"] if records else source_id
        markdown, _ = canonical_to_markdown(parsed)
        fmt = "markdown"
        text = markdown
    else:
        fmt = "markdown" if suffix == ".md" else "text"
        text = raw_text

    bundle = chunk_text(
        text,
        source_id=source_id,
        counter=LexicalTokenBudget(),
        format=fmt,
        max_tokens=384,
    )
    records = [
        {**c, "document_version_id": source_id, "section_path": c.get("section_path") or ["Nội dung tài liệu"]}
        for c in bundle["children"]
        if c.get("retrieval_eligible")
    ]
    units = build_knowledge_units(
        records,
        count_tokens=count_tokens,
        max_tokens=450,
        is_exercise=is_exercise_record,
    )
    return units, source_id


class OfflineFakeQuizGenerator:
    """Self-contained deterministic fake generator for offline quiz evaluation."""

    context_tokens = 16_384
    output_ceiling = 1024

    def __init__(self) -> None:
        self.identity = {"adapter": "offline-fake-quiz-eval-1"}

    @staticmethod
    def count_messages(messages: list[dict[str, str]]) -> int:
        return sum(len(m.get("content", "")) for m in messages) // 4 + 16

    @staticmethod
    def count_text(text: str) -> int:
        return len(text) // 4 + 1

    @staticmethod
    def _contains_key(node: object, target: str) -> bool:
        if isinstance(node, dict):
            return target in node or any(OfflineFakeQuizGenerator._contains_key(v, target) for v in node.values())
        if isinstance(node, list):
            return any(OfflineFakeQuizGenerator._contains_key(v, target) for v in node)
        return False

    @staticmethod
    def _quote_enums(schema: dict) -> list[str]:
        out: list[str] = []

        def walk(node: object) -> None:
            if isinstance(node, dict):
                if "enum" in node and node.get("maxLength") == 160 and isinstance(node["enum"], list):
                    out.extend(s for s in node["enum"] if isinstance(s, str))
                for v in node.values():
                    walk(v)
            elif isinstance(node, list):
                for v in node:
                    walk(v)

        walk(schema)
        return out

    @staticmethod
    def _sentence_ids(source: dict) -> list[tuple[str, str]]:
        sentences = source.get("sentences")
        if not isinstance(sentences, str):
            return []
        return [(sid, txt.strip()) for sid, txt in re.findall(r"^\[(S\d+\.\d+)\]\s+(.+)$", sentences, re.MULTILINE)]

    def generate(self, messages: list[dict[str, str]], schema: dict, *, profile, max_new_tokens: int, seed: int) -> dict:
        del profile, max_new_tokens, seed
        payload = json.loads(messages[-1]["content"])
        task = payload["task"]
        if task == "quiz.fact_extract":
            source = payload["evidence"][0]
            use_cite = self._contains_key(schema, "cite")
            facts = []
            if use_cite:
                for idx, (sid, txt) in enumerate(self._sentence_ids(source)[:4]):
                    if len(txt) < 8:
                        continue
                    facts.append({
                        "statement": txt[:280],
                        "kind": "definition" if idx == 0 else "property",
                        "level_hint": LEVELS[idx % len(LEVELS)],
                        "cite": [sid],
                    })
            else:
                for idx, quote in enumerate(self._quote_enums(schema)[:4]):
                    if len(quote) < 8:
                        continue
                    facts.append({
                        "statement": quote[:280],
                        "kind": "definition" if idx == 0 else "property",
                        "level_hint": LEVELS[idx % len(LEVELS)],
                        "quotes": [{"id": source["id"], "quote": quote}],
                    })
            return {"text": json.dumps({"facts": facts}, ensure_ascii=False), "finish_reason": "stop"}

        if task.startswith("quiz.item."):
            source = payload["evidence"][0]
            use_cite = self._contains_key(schema, "cite")
            if use_cite:
                sids = self._sentence_ids(source)
                sid, quote = max(sids, key=lambda pair: len(pair[1]))
                cite_key, cite_val = "cite", [sid]
            else:
                quote = self._quote_enums(schema)[0]
                cite_key, cite_val = "evidence", [{"id": source["id"], "quote": quote}]
            facts = payload.get("facts") or []
            stmt = facts[0]["statement"] if facts else quote
            key_text = stmt[:160].strip()
            item_type = task.removeprefix("quiz.item.")
            pad_len = max(24, min(len(key_text), 110))
            filler = " trong ngữ cảnh kiểm thử học liệu" * 4
            if item_type == "single_choice":
                k = int((schema.get("properties") or {}).get("distractors", {}).get("minItems", 3))
                out = {
                    "stem": "Theo tài liệu lớp học, phát biểu nào sau đây đúng?",
                    "correct_answer": key_text,
                    "distractors": [
                        {"text": (f"Phương án nhiễu số {i + 1} không đúng với tài liệu{filler}")[:pad_len],
                         "misconception": f"Nhầm lẫn số {i + 1}"}
                        for i in range(k)
                    ],
                    "explanation": "Thông tin này được nêu trực tiếp trong tài liệu.",
                    cite_key: cite_val,
                }
            elif item_type == "multiple_choice":
                branch = (schema.get("oneOf") or [schema])[0]
                props = branch.get("properties") or {}
                c_min = int((props.get("correct_answers") or {}).get("minItems", 2))
                d_count = int((props.get("distractors") or {}).get("maxItems", 2))
                out = {
                    "stem": "Chọn các phát biểu đúng dựa trên tài liệu lớp học.",
                    "correct_answers": [
                        key_text,
                        *[
                            (f"Ý đúng bổ sung {('A', 'B', 'C')[i - 1]} từ tài liệu{filler}")[:pad_len]
                            for i in range(1, c_min)
                        ],
                    ],
                    "distractors": [
                        {"text": (f"Phương án nhiễu số {i + 1} trái tài liệu{filler}")[:pad_len],
                         "misconception": f"Nhầm lẫn số {i + 1}"}
                        for i in range(d_count)
                    ],
                    "explanation": "Các lựa chọn đúng phù hợp nội dung tài liệu.",
                    cite_key: cite_val,
                }
            elif item_type == "true_false_4":
                out = {
                    "context": "Xét các nhận định sau dựa trên tài liệu lớp học.",
                    "statements": [
                        {"text": key_text, "truth": True, cite_key: cite_val},
                        {"text": "Nội dung trên được trích dẫn từ phần kiến thức của tài liệu.", "truth": True, cite_key: cite_val},
                        {"text": "Tài liệu khẳng định điều này hoàn toàn không đúng.", "truth": False, "perturbation": "negation", cite_key: cite_val},
                        {"text": "Mọi trường hợp nêu trong bài đều bị loại trừ hoàn toàn.", "truth": False, "perturbation": "scope_change", cite_key: cite_val},
                    ],
                    "explanation": "Hai ý đầu đúng theo tài liệu; hai ý sau bị phủ định.",
                }
            elif item_type == "short_answer":
                out = {
                    "stem": "Nêu ngắn gọn khái niệm trọng tâm trong đoạn tài liệu.",
                    "answer": {"kind": "text", "value": "Nội dung chuẩn trong tài liệu", "accepted": ["nội dung tài liệu"]},
                    "explanation": "Bám sát nội dung trọng tâm của bài.",
                    cite_key: cite_val,
                }
            else:
                out = {
                    "stem": "Giải thích ý nghĩa và nội dung chính của đoạn tài liệu trên.",
                    "rubric": "Giáo viên xem xét việc học sinh nêu đúng ý chính và lập luận từ tài liệu.",
                    cite_key: cite_val,
                }
            return {"text": json.dumps(out, ensure_ascii=False), "finish_reason": "stop"}

        if task == "quiz.verify_item":
            q = payload["question"]
            if q["type"] in ("single_choice", "multiple_choice"):
                out = {
                    "key_verdicts": ["entailed" for _ in q["key_options"]],
                    "distractor_verdicts": ["contradicted" for _ in q["distractors"]],
                }
            elif q["type"] == "true_false_4":
                out = {
                    "statement_verdicts": [
                        "contradicted" if ("hoàn toàn không" in s.lower() or "loại trừ hoàn toàn" in s.lower()) else "entailed"
                        for s in q["statements"]
                    ]
                }
            else:
                out = {"key_verdict": "entailed"}
            return {"text": json.dumps(out, ensure_ascii=False), "finish_reason": "stop"}

        if task == "judge.entailment":
            stmt = payload["statement"].lower()
            verdict = "contradicted" if ("hoàn toàn không" in stmt or "loại trừ hoàn toàn" in stmt or "nhiễu" in stmt) else "entailed"
            return {"text": json.dumps({"verdict": verdict}), "finish_reason": "stop"}

        if task == "quiz.solver":
            q = payload["question"]
            if q["type"] == "single_choice":
                choice = next((o["label"] for o in q["options"] if not o["text"].startswith("Phương án nhiễu")), q["options"][0]["label"])
                out = {"choice": choice}
            elif q["type"] == "multiple_choice":
                out = {"choices": [o["label"] for o in q["options"] if not o["text"].startswith("Phương án nhiễu")]}
            elif q["type"] == "true_false_4":
                out = {"answers": [not ("hoàn toàn không" in s.lower() or "loại trừ hoàn toàn" in s.lower()) for s in q["statements"]]}
            else:
                out = {"answer": "Nội dung chuẩn trong tài liệu"}
            return {"text": json.dumps(out, ensure_ascii=False), "finish_reason": "stop"}

        raise AssertionError(f"unexpected task: {task}")


def run_quiz_evaluation(
    *,
    generator,
    units: list[KnowledgeUnit],
    document_version_id: str,
    topic: str,
    item_types: list[str],
    level: str,
    count: int,
    verify: str,
    use_sentence_ids: bool,
    metadata: dict[str, Any],
) -> dict[str, Any]:
    pipeline = GroundedTaskPipeline(generator)
    resolved_units = resolve_topic_units(units, topic)
    matched_units_by_row = {idx: resolved_units for idx in range(len(item_types))}
    quotient, remainder = divmod(count, len(item_types))
    matrix = []
    for idx, item_type in enumerate(item_types):
        row_count = quotient + (1 if idx < remainder else 0)
        if row_count:
            matrix.append({"section": topic, "type": item_type, "level": level, "count": row_count})
    spec = parse_quiz_spec(
        {
            "class_id": "eval-class",
            "purpose": "PRACTICE",
            "grade": 8,
            "subject": "Khoa học tự nhiên",
            "language": "vi",
            "scope": [{"document_version_id": document_version_id, "section_paths": []}],
            "matrix": matrix,
        }
    )
    started = time.perf_counter()
    job_result = run_job(
        pipeline,
        spec,
        units,
        job_id="eval-quiz-job",
        verify=verify,
        use_sentence_ids=use_sentence_ids,
        matched_units_by_row=matched_units_by_row,
        focus_topic=topic,
        allow_fact_reuse=True,
    )
    latency_ms = round((time.perf_counter() - started) * 1000, 2)
    items_summary = []
    for draft in job_result["drafts"]:
        item = draft.get("item") or {}
        items_summary.append(
            {
                "slot_id": draft["slot_id"],
                "type": draft["type"],
                "level": draft["level"],
                "status": draft["status"],
                "flags": draft["flags"],
                "attempts": draft["attempts"],
                "error_code": draft["error_code"],
                "stem": item.get("stem") or item.get("context"),
            }
        )
    return {
        "metadata": {
            **metadata,
            "verify": verify,
            "sentence_ids": use_sentence_ids,
            "topic": topic,
            "types": item_types,
            "level": level,
            "requested_count": count,
        },
        "latency_ms": latency_ms,
        "resolved_units": len(resolved_units),
        "total_units": len(units),
        "status_counts": job_result["status_counts"],
        "shortages": job_result["shortages"],
        "key_positions": job_result["key_positions"],
        "fact_errors": job_result["fact_errors"],
        "items": items_summary,
        "quiz_report": quiz_report(job_result["drafts"]),
        "manual_audit_required": True,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate RAG quiz generation pipeline.")
    parser.add_argument("--backend", choices=["fake", "openai_compatible", "local"], default="fake")
    parser.add_argument("--fixture", type=Path, help="Optional .json/.md/.txt fixture file.")
    parser.add_argument("--verify", choices=["batched", "full", "solver", "basic"], default="batched")
    parser.add_argument("--sentence-ids", action="store_true", help="Enable Sentence-ID V2 prompts & schemas.")
    parser.add_argument("--count", type=int, default=4, help="Total quiz items to generate.")
    parser.add_argument("--types", default="single_choice,multiple_choice,true_false_4,short_answer",
                        help="Comma-separated item types.")
    parser.add_argument("--level", choices=list(LEVELS), default="hieu")
    parser.add_argument("--topic", default="Vận tốc và chuyển động")
    parser.add_argument("--api-base", help="OpenAI-compatible API base URL.")
    parser.add_argument("--api-key-env", default="LLM_API_KEY")
    parser.add_argument("--model", default="deepseek-chat")
    parser.add_argument("--llama-url", help="Loopback llama.cpp HTTP origin.")
    parser.add_argument("--llama-model-path", type=Path)
    parser.add_argument("--llama-server-path", type=Path)
    parser.add_argument("--llama-model-repo")
    parser.add_argument("--llama-model-revision")
    parser.add_argument("--llama-model-variant")
    parser.add_argument("--context-tokens", type=int, default=8192)
    parser.add_argument("--max-new-tokens", type=int, default=768)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)

    item_types = [t.strip() for t in args.types.split(",") if t.strip()]
    if not item_types or any(t not in ITEM_TYPES for t in item_types):
        parser.error(f"--types must be a comma-separated subset of {ITEM_TYPES}")
    if args.count < 1 or args.count > 100:
        parser.error("--count must be in 1..100")

    if args.backend == "fake":
        generator = OfflineFakeQuizGenerator()
        count_tokens = generator.count_text
    elif args.backend == "openai_compatible":
        if not args.api_base:
            parser.error("--backend openai_compatible requires --api-base")
        api_key = os.environ.get(args.api_key_env, "")
        if not api_key.strip():
            parser.error(f"Environment variable {args.api_key_env} is empty")
        generator = OpenAICompatibleGenerator(
            args.api_base,
            api_key,
            model=args.model,
            context_tokens=args.context_tokens,
            max_new_tokens=args.max_new_tokens,
            output_ceiling=max(768, args.max_new_tokens),
        )
        count_tokens = generator.counter.count
    else:
        if not args.llama_url:
            parser.error("--backend local requires --llama-url")
        generator = LlamaGenerator(
            args.llama_url,
            model_path=args.llama_model_path,
            server_path=args.llama_server_path,
            provenance={
                "repo": args.llama_model_repo or "local",
                "revision": args.llama_model_revision or "local",
                "variant": args.llama_model_variant or "local",
            },
            context_tokens=args.context_tokens,
            max_new_tokens=args.max_new_tokens,
            output_ceiling=max(768, args.max_new_tokens),
        )
        count_tokens = generator.counter.count

    units, doc_version_id = load_fixture_units(args.fixture, count_tokens=count_tokens)
    report = run_quiz_evaluation(
        generator=generator,
        units=units,
        document_version_id=doc_version_id,
        topic=args.topic,
        item_types=item_types,
        level=args.level,
        count=args.count,
        verify=args.verify,
        use_sentence_ids=args.sentence_ids,
        metadata={"backend": args.backend, "model": getattr(generator, "model", None)},
    )
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(rendered, encoding="utf-8")
    print(rendered)
    return 0


if __name__ == "__main__":
    sys.exit(main())
