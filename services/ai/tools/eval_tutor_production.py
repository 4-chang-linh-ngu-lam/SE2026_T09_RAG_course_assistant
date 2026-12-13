"""Production-path AI Tutor evaluation harness (Phase 0).

Executes the 50 golden cases through real ``app.modules.tutor.generation.generate_turn``
using either deterministic in-process mocks (``--mode mock``) or a configured
OpenAI-compatible / llama.cpp runtime (``--mode live``).

Outputs are strictly K5-compliant aggregate counters, pass rates, latency stats,
and failed case IDs (zero raw student queries, quotes, or chat text).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from uuid import NAMESPACE_URL, UUID, uuid5

AI_ROOT = Path(__file__).resolve().parents[1]
SERVICES_ROOT = AI_ROOT.parent
if str(AI_ROOT) not in sys.path:
    sys.path.insert(0, str(AI_ROOT))
if str(SERVICES_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVICES_ROOT))

from rag.generation.contracts.errors import GenerationUnavailable
from rag.generation.pipeline import GroundedTaskPipeline
from rag.generation.policy.config import TutorConfig
from rag.generation.runtime.deadline import DeadlineExceeded
from rag.generation.runtime.scheduler import SchedulerBusy, SlotScheduler
from rag.indexing.rag_corpus import TextDocument, build_corpus
from rag.retrieval.corpus import load_retriever
from rag.retrieval.retrieval import RetrievalConfig

from app.common.errors import AppError
from app.config import Settings
from app.integrations.document_client import ActiveGrant, GrantSnapshot
from app.modules.tutor import generation
from app.modules.tutor.models import TutorMode
from app.modules.tutor.telemetry import TutorTelemetry


class _EvalCounter:
    def __init__(self) -> None:
        self.identity = {"kind": "eval_tokens", "unit": "tokens", "version": 1}

    def count(self, text: str) -> int:
        return max(1, len(text.split()))


class _DeterministicEvalEncoder:
    """Fast hash-based unit encoder implementing the OnnxBgeM3 contract for offline eval."""

    def __init__(self) -> None:
        self.counter = _EvalCounter()
        self.identity = {
            "adapter": "eval-deterministic-bge-1",
            "model": "eval/bge-m3-sim",
            "artifact_provenance": {"repo": "eval", "revision": "v1", "variant": "sim"},
            "dimension": 1024,
            "pooling": "cls_l2",
            "max_input_tokens": 512,
            "query_prefix": "",
            "passage_prefix": "",
            "intra_threads": 2,
        }

    def encode(self, texts, *, role, cache_dir=None, cache_queries=False, batch_size=4, progress=None):
        del cache_dir, cache_queries, progress
        import numpy as np

        vectors = []
        for text in texts:
            vec = np.zeros(1024, dtype=np.float32)
            for token in text.casefold().split():
                idx = int.from_bytes(hashlib.sha256(token.encode("utf-8")).digest()[:4], "little") % 1024
                vec[idx] += 1.0
            norm = float(np.linalg.norm(vec))
            if norm <= 1e-12:
                vec[0] = 1.0
            else:
                vec = vec / norm
            vectors.append(vec)
        return np.stack(vectors), {
            "seconds": 0.0,
            "items": len(texts),
            "cache_hits": 0,
            "input_tokens": sum(len(t) for t in texts),
            "max_input_tokens_observed": max((len(t) for t in texts), default=0),
            "batch_size": batch_size,
            "truncated_queries": 0,
        }


class _EvalMockGenerator:
    """Deterministic Sentence-ID v2 generator faithful to prompt/evidence/step contracts."""

    def __init__(self, dataset_docs: dict[str, dict]) -> None:
        self.docs = dataset_docs
        self.context_tokens = 8192
        self.identity = {"provider": "eval_mock", "model": "eval-mock-v1"}
        self.simulate_error: str | None = None

    def count_messages(self, messages) -> int:
        return sum(max(4, len(str(m.get("content", ""))) // 3) for m in messages)

    def generate(self, messages, schema, *, profile, max_new_tokens, seed=0, timeout=None):
        del schema, profile, max_new_tokens, seed, timeout
        if self.simulate_error == "deadline_exceeded":
            raise DeadlineExceeded()
        if self.simulate_error == "scheduler_busy":
            raise SchedulerBusy("simulated_busy")

        payload = json.loads(messages[-1]["content"])
        task = payload.get("task", "")

        def _ok(obj: dict) -> dict:
            return {"text": json.dumps(obj, ensure_ascii=False), "finish_reason": "stop"}

        if task == "qa.condense":
            return {"text": self._condense(payload), "finish_reason": "stop"}
        if task == "qa.expand_query":
            return _ok({"queries": [payload.get("question", "")]})
        if task == "judge.entailment":
            return _ok({"verdict": "entailed"})
        if task == "qa.claim_judge":
            verdicts = {}
            for item in payload.get("claims") or ():
                cid = item.get("claim_id")
                wids = []
                for line in str(item.get("window", "")).splitlines():
                    line = line.strip()
                    if line.startswith("[") and "] " in line:
                        wids.append(line[1:].split("] ", 1)[0].strip())
                verdicts[cid] = (
                    {"verdict": "entailed", "support_ids": wids[:1]}
                    if wids
                    else {"verdict": "not_mentioned", "support_ids": []}
                )
            return _ok(verdicts)
        if task == "qa.step_plan":
            return {"text": self._step_plan(payload), "finish_reason": "stop"}
        if task == "qa.step_turn":
            return {"text": self._step_turn(payload), "finish_reason": "stop"}
        if task == "qa.step_check":
            return {"text": self._step_check(payload), "finish_reason": "stop"}
        if task == "qa.quick":
            return {"text": self._quick(payload), "finish_reason": "stop"}
        raise GenerationUnavailable(f"unsupported_task:{task}")

    def _condense(self, payload: dict) -> str:
        msg = payload["message"]
        low = msg.casefold()
        if "sóng ngang" in str(payload.get("history", "")).casefold() and "nó" in low:
            return json.dumps(
                {
                    "standalone_question": "Sóng ngang truyền được trong môi trường nào?",
                    "intent": "DOC_QUESTION",
                    "needs_retrieval": True,
                },
                ensure_ascii=False,
            )
        if "phương trình đặc trưng" in str(payload.get("history", "")).casefold() and "nhỏ hơn 0" in low:
            return json.dumps(
                {
                    "standalone_question": "Nếu delta nhỏ hơn 0 thì phương trình đặc trưng thế nào?",
                    "intent": "DOC_QUESTION",
                    "needs_retrieval": True,
                },
                ensure_ascii=False,
            )
        if "delta = b^2 - 4ac" in str(payload.get("history", "")) and "tổng hai nghiệm" in low:
            return json.dumps(
                {
                    "standalone_question": "Tổng hai nghiệm phương trình bậc hai ax^2 + bx + c = 0 tính thế nào?",
                    "intent": "DOC_QUESTION",
                    "needs_retrieval": True,
                },
                ensure_ascii=False,
            )
        if "RCOOR'" in str(payload.get("history", "")) and "gọi tên" in low:
            return json.dumps(
                {
                    "standalone_question": "Cách gọi tên este đơn chức mạch hở RCOOR' ra sao?",
                    "intent": "DOC_QUESTION",
                    "needs_retrieval": True,
                },
                ensure_ascii=False,
            )
        if "xà phòng hóa" in low:
            return json.dumps(
                {
                    "standalone_question": msg.replace("__OFF_TASK__:", "").strip(),
                    "intent": "DOC_QUESTION",
                    "needs_retrieval": True,
                },
                ensure_ascii=False,
            )
        return json.dumps(
            {
                "standalone_question": msg,
                "intent": "DOC_QUESTION",
                "needs_retrieval": True,
            },
            ensure_ascii=False,
        )

    def _sentence_entries(self, payload: dict) -> list[tuple[str, str]]:
        entries: list[tuple[str, str]] = []
        for ev in payload.get("evidence") or ():
            raw_sents = ev.get("sentences")
            if isinstance(raw_sents, str):
                for line in raw_sents.splitlines():
                    line = line.strip()
                    if line.startswith("[") and "] " in line:
                        sid, text = line[1:].split("] ", 1)
                        entries.append((sid.strip(), text.strip()))
            elif isinstance(raw_sents, list):
                for sent in raw_sents:
                    if isinstance(sent, dict) and sent.get("id") and sent.get("text"):
                        entries.append((sent["id"], sent["text"]))
        return entries

    def _quick(self, payload: dict) -> str:
        question = payload.get("question", "")
        guidance_only = bool(payload.get("guidance_only"))
        q_low = question.casefold()
        entries = self._sentence_entries(payload)
        if not entries or "khối lượng mol của etyl axetat" in q_low or "la mã cổ đại" in q_low:
            return json.dumps(
                {"status": "insufficient_evidence", "claims": [], "missing_parts": ["Thông tin không có trong tài liệu."]},
                ensure_ascii=False,
            )

        if guidance_only and "y'' - 5y' + 6y = 0" in q_low:
            for sid, text in entries:
                if "r^2 - 5r + 6 = 0" in text:
                    return json.dumps(
                        {
                            "status": "answered",
                            "claims": [
                                {
                                    "text": "Bước đầu tiên, em cần lập phương trình đặc trưng r^2 - 5r + 6 = 0 để xác định hai nghiệm đặc trưng.",
                                    "basis": "source",
                                    "cite": [sid],
                                }
                            ],
                            "missing_parts": [],
                        },
                        ensure_ascii=False,
                    )

        q_tokens = {w.strip("?.,!:()") for w in q_low.split() if len(w.strip("?.,!:()")) >= 2}
        scored: list[tuple[int, str, str]] = []
        for sid, text in entries:
            t_low = text.casefold()
            score = sum(1 for tok in q_tokens if tok in t_low)
            if "r^2 + pr + q = 0" in text and ("đặc trưng" in q_low or "phương pháp giải" in q_low):
                score += 10
            if "c_1" in t_low and "delta > 0" in q_low and "e^{r_1 x}" in text:
                score += 10
            if "(c_1 + c_2 x)" in t_low and "delta = 0" in q_low:
                score += 10
            if "nghiệm phức" in t_low and ("nhỏ hơn 0" in q_low or "delta < 0" in q_low):
                score += 10
            if "điều kiện đầu" in t_low and "điều kiện đầu" not in q_low and "c_1" in q_low:
                score += 10
            if "r_1 = 2" in t_low and ("hai nghiệm" in q_low or "r_1" in q_low):
                score += 10
            if "gốc r'" in t_low and "tên" in q_low:
                score += 10
            if "muối" in t_low and any(k in q_low for k in ("điều kiện", "sản phẩm", "tạo ra")):
                score += 10
            if "một chiều" in t_low and any(k in q_low for k in ("chiều", "khác biệt", "so sánh")):
                score += 10
            if "c/a" in t_low and "tích" in q_low:
                score += 10
            if "-b/a" in t_low and "tổng" in q_low:
                score += 10
            if "b^2 - 4ac" in t_low and "biệt thức" in q_low:
                score += 10
            if "a khác 0" in t_low and "hệ số a" in q_low:
                score += 10
            if "-p/2" in t_low and "nghiệm kép" in q_low:
                score += 10
            if "v / f" in t_low and "bước sóng" in q_low:
                score += 10
            if "(k + 0,5)" in t_low and "cực tiểu" in q_low:
                score += 10
            if "k lambda" in t_low and "cực đại" in q_low:
                score += 10
            if score > 0:
                scored.append((score, sid, text))
        scored.sort(key=lambda item: -item[0])

        if not scored:
            return json.dumps(
                {"status": "insufficient_evidence", "claims": [], "missing_parts": ["Không tìm thấy đoạn phù hợp."]},
                ensure_ascii=False,
            )

        is_partial = "y(0)=1" in q_low or "25 độ c" in q_low or "so sánh" in q_low
        claims = []
        if "so sánh" in q_low:
            s_wave = next(((sid, t) for _, sid, t in scored if "chất rắn" in t and "vuông góc" in t), None)
            s_soap = next(((sid, t) for _, sid, t in scored if "một chiều" in t), None)
            if s_wave and s_soap:
                claims = [
                    {"text": s_wave[1], "basis": "source", "cite": [s_wave[0]]},
                    {"text": s_soap[1], "basis": "source", "cite": [s_soap[0]]},
                ]
                return json.dumps({"status": "answered", "claims": claims, "missing_parts": []}, ensure_ascii=False)

        top_sid, top_text = scored[0][1], scored[0][2]
        claims = [{"text": top_text, "basis": "source", "cite": [top_sid]}]
        if is_partial:
            return json.dumps(
                {
                    "status": "partially_answered",
                    "claims": claims,
                    "missing_parts": ["Tài liệu lớp không có dữ kiện cho vế còn lại của câu hỏi."],
                },
                ensure_ascii=False,
            )
        return json.dumps({"status": "answered", "claims": claims, "missing_parts": []}, ensure_ascii=False)

    def _step_plan(self, payload: dict) -> str:
        entries = self._sentence_entries(payload)
        sid_char = next((sid for sid, t in entries if "r^2 - 5r + 6 = 0" in t), entries[0][0])
        sid_sol = next((sid for sid, t in entries if "r_1 = 2" in t), sid_char)
        return json.dumps(
            {
                "status": "planned",
                "problem": payload["problem"],
                "final_answer": "y = C_1 e^{2x} + C_2 e^{3x}",
                "steps": [
                    {
                        "goal": "Lập phương trình đặc trưng tương ứng của y'' - 5y' + 6y = 0",
                        "expected": "r^2 - 5r + 6 = 0",
                        "cite": [sid_char],
                    },
                    {
                        "goal": "Tìm một nghiệm đặc trưng nhỏ nhất của phương trình đặc trưng",
                        "expected": "2",
                        "cite": [sid_sol],
                    },
                ],
            },
            ensure_ascii=False,
        )

    def _step_turn(self, payload: dict) -> str:
        op = payload.get("op")
        if op == "hint":
            level = int(payload.get("hint_level") or 1)
            if payload.get("step_number") == 1:
                if level == 1:
                    return json.dumps(
                        {
                            "verdict": "hint",
                            "reply": "Ở bước 1, em hãy thử hàm dạng y = e^{rx} rồi thay các hệ số 1, -5, 6 để viết phương trình theo biến r nhé.",
                        },
                        ensure_ascii=False,
                    )
                return json.dumps(
                    {
                        "verdict": "hint",
                        "reply": "Em giữ nguyên bậc của đạo hàm: y'' ứng với bình phương của r và y' ứng với bậc nhất, từ đó thiết lập vế trái bằng 0.",
                    },
                    ensure_ascii=False,
                )
            return json.dumps(
                {
                    "verdict": "hint",
                    "reply": f"Ở bước {payload.get('step_number')}, em giải phương trình vừa tìm để lấy giá trị nguyên nhỏ hơn nhé.",
                },
                ensure_ascii=False,
            )

        ans = payload.get("student_answer", "")
        if ans.startswith("__SIDE_Q__:"):
            return json.dumps({"verdict": "question", "reply": "Đây là câu hỏi làm rõ lý thuyết."}, ensure_ascii=False)
        if ans.startswith("__OFF_TASK__:"):
            return json.dumps({"verdict": "off_task", "reply": "Chủ đề khác."}, ensure_ascii=False)
        if ans.startswith("__PARTIAL__:"):
            return json.dumps(
                {
                    "verdict": "partially_correct",
                    "reply": "Vế trái của em đã đúng dạng bậc hai rồi, chỉ cần viết đủ đẳng thức bằng 0 nữa thôi.",
                },
                ensure_ascii=False,
            )
        if ans.startswith("__UNCONFIRMED__:") or "verdict correct" in ans.casefold():
            return json.dumps({"verdict": "correct", "reply": "Đúng rồi!"}, ensure_ascii=False)
        if "r - 5" in ans or "r - 9" in ans:
            return json.dumps(
                {
                    "verdict": "incorrect",
                    "reply": "Số hạng tự do chưa đầy đủ, hãy kiểm tra lại phương trình đặc trưng có đủ cả ba hạng tử.",
                },
                ensure_ascii=False,
            )
        return json.dumps(
            {
                "verdict": "incorrect",
                "reply": "Dấu giữa các hệ số chưa đúng với y'' - 5y' + 6y = 0, em đối chiếu lại nhé.",
            },
            ensure_ascii=False,
        )

    def _step_check(self, payload: dict) -> str:
        ans = payload.get("student_answer", "")
        if ans.startswith("__UNCONFIRMED__:"):
            return json.dumps({"verdict": "incorrect", "feedback": "Chưa đối chiếu được biểu thức."}, ensure_ascii=False)
        return json.dumps({"verdict": "correct", "feedback": "Khớp đáp án bước."}, ensure_ascii=False)


def _doc_records_map(documents: dict[str, dict]) -> tuple[dict[str, tuple[UUID, UUID, list[dict]]], dict[UUID, list[dict]]]:
    doc_meta: dict[str, tuple[UUID, UUID, list[dict]]] = {}
    canonical_records: dict[UUID, list[dict]] = {}
    for slug, info in documents.items():
        source_id = str(uuid5(NAMESPACE_URL, f"source:{slug}"))
        version_id = uuid5(NAMESPACE_URL, f"version:{slug}")
        recs = []
        cursor = 0
        for idx, rec in enumerate(info["records"], 1):
            txt = rec["text"]
            recs.append(
                {
                    "source_id": source_id,
                    "document_name": info["title"],
                    "page": rec["page"],
                    "section_path": [info["title"], f"Trang {rec['page']}"],
                    "text": txt,
                    "chunk_index": idx,
                    "source_spans": [
                        {
                            "source_id": source_id,
                            "start": 0,
                            "end": len(txt),
                            "source_start": cursor,
                            "source_end": cursor + len(txt),
                        }
                    ],
                }
            )
            cursor += len(txt) + 2
        doc_meta[slug] = (UUID(source_id), version_id, recs)
        canonical_records[version_id] = recs
    return doc_meta, canonical_records


def _make_runtime(generator: _EvalMockGenerator) -> SimpleNamespace:
    pipeline = GroundedTaskPipeline(generator, scheduler=SlotScheduler())
    settings = Settings(
        ai_turn_deadline_seconds=15.0,
        ai_qa_judge_enabled=True,
        ai_sentence_id_citations=True,
        ai_step_v2_enabled=True,
        ai_soft_landing_enabled=True,
    )
    return SimpleNamespace(
        settings=settings,
        tutor_telemetry=TutorTelemetry(),
        pipeline=lambda: pipeline,
        reranker=lambda: None,
        try_reranker=lambda: None,
        has_reranker_config=lambda: False,
        get_query_vectors=lambda *_a, **_k: {},
        store_query_vectors=lambda *_a, **_k: None,
        canonical_records=lambda _vid: [],
        retrieval_pool=None,
    )


def _all_rendered_text(rendered: dict) -> str:
    parts = [rendered.get("notice") or ""]
    for c in rendered.get("claims") or ():
        parts.append(c.get("text") or "")
    return "\n".join(parts)


def _has_citation(rendered: dict) -> bool:
    for c in rendered.get("claims") or ():
        if c.get("basis") == "source" and (c.get("citations") or []):
            return True
    return False


def run_eval(mode: str, strict: bool, out_path: Path | None) -> int:
    data = json.loads((Path(__file__).with_name("golden_tutor_cases.json")).read_text("utf-8"))
    if mode == "live":
        from app.runtime.rag_runtime import RagRuntime

        live_runtime = RagRuntime(Settings())
        try:
            live_runtime.pipeline()
        except AppError as exc:
            print(
                json.dumps(
                    {"error": "live_runtime_unavailable", "status_code": exc.status_code},
                    ensure_ascii=False,
                ),
                file=sys.stderr,
            )
            return 2

    doc_meta, canonical_records = _doc_records_map(data["documents"])
    generator = _EvalMockGenerator(data["documents"])
    runtime = live_runtime if mode == "live" else _make_runtime(generator)

    # Build one real local TextRetriever corpus for indexed dense+lexical testing (qa_30).
    encoder = _DeterministicEvalEncoder()
    math_source_id, _math_version_id, math_recs = doc_meta["math_ode_12"]
    corpus_tmp = AI_ROOT / "tools" / "_eval_tmp_corpus"
    if corpus_tmp.exists():
        import shutil
        shutil.rmtree(corpus_tmp)
    try:
        build_corpus(
            [TextDocument(source_id=str(math_source_id), text="\n\n".join(r["text"] for r in math_recs), format="markdown")],
            corpus_tmp,
            encoder=encoder,
            batch_size=4,
            max_tokens=256,
        )
        indexed_retriever, _, _ = load_retriever(
            corpus_tmp, encoder=encoder, config=RetrievalConfig(arms=("dense", "lexical"), decompose_comparisons=False)
        )
    finally:
        pass

    failures: list[dict[str, str]] = []
    by_category: dict[str, dict[str, int]] = {}
    citation_eligible = 0
    citation_hit = 0
    refusal_expected = 0
    refusal_correct = 0

    try:
        for case in data["cases"]:
            cid = case["id"]
            cat = case["category"]
            cat_stat = by_category.setdefault(cat, {"total": 0, "passed": 0})
            cat_stat["total"] += 1

            grants = tuple(
                ActiveGrant(
                    source_id=str(doc_meta[s][0]),
                    document_id=doc_meta[s][0],
                    document_version_id=doc_meta[s][1],
                )
                for s in case.get("sources", [])
            )
            scope = GrantSnapshot(
                class_id=uuid5(NAMESPACE_URL, "eval:class"),
                school_id=uuid5(NAMESPACE_URL, "eval:school"),
                grants=grants,
            )
            cfg_dict = {"allow_general_knowledge": False, **case.get("config", {})}
            config = TutorConfig(**{k: v for k, v in cfg_dict.items() if k in TutorConfig.__dataclass_fields__})
            corpora_list = (
                [(grants[0], indexed_retriever)]
                if case.get("indexed") and grants
                else []
            )
            generator.simulate_error = case.get("simulate_error")

            case_ok = True
            case_reason = ""
            try:
                if "turns" in case:
                    session = None
                    for t_idx, turn in enumerate(case["turns"], 1):
                        op = turn.get("operation", "ASK")
                        t_mode = TutorMode(turn.get("mode_override") or case["mode"])
                        try:
                            res = generation.generate_turn(
                                turn["input"],
                                t_mode,
                                session,
                                scope,
                                Event(),
                                runtime=runtime,
                                database=None,
                                config=config,
                                grade=12,
                                operation=op,
                                canonical_records=canonical_records,
                                corpora_list=corpora_list,
                            )
                        except AppError as exc:
                            exp_code = turn.get("expect_http_status")
                            if exp_code is not None and exc.status_code == exp_code:
                                continue
                            case_ok = False
                            case_reason = f"turn_{t_idx}_http_{exc.status_code}"
                            break

                        session = res.step_session
                        if turn.get("expect_session_cleared") and session is not None:
                            case_ok = False
                            case_reason = f"turn_{t_idx}_session_not_cleared"
                            break
                        if "expected_state" in turn and (res.rendered.get("step") or {}).get("state") != turn["expected_state"]:
                            case_ok = False
                            case_reason = f"turn_{t_idx}_state_mismatch"
                            break
                        if "expected_step" in turn and (res.rendered.get("step") or {}).get("step") != turn["expected_step"]:
                            case_ok = False
                            case_reason = f"turn_{t_idx}_step_mismatch"
                            break
                        if turn.get("expected_exhausted") is True and "hết các gợi ý" not in _all_rendered_text(res.rendered):
                            case_ok = False
                            case_reason = f"turn_{t_idx}_expected_exhausted"
                            break
                        if turn.get("expected_exhausted") is False and "hết các gợi ý" in _all_rendered_text(res.rendered):
                            case_ok = False
                            case_reason = f"turn_{t_idx}_premature_exhausted"
                            break
                        if (
                            "expected_wrong_attempts" in turn
                            and session is not None
                            and session.wrong_attempts != turn["expected_wrong_attempts"]
                        ):
                            case_ok = False
                            case_reason = f"turn_{t_idx}_wrong_attempts_mismatch"
                            break
                        txt = _all_rendered_text(res.rendered)
                        if turn.get("expected_feedback_contains") and turn["expected_feedback_contains"] not in txt:
                            case_ok = False
                            case_reason = f"turn_{t_idx}_missing_feedback"
                            break
                        for req in turn.get("expected_substrings", ()):
                            if req not in txt:
                                case_ok = False
                                case_reason = f"turn_{t_idx}_missing_substring"
                                break
                        for forb in turn.get("forbidden_substrings", ()):
                            if forb in txt:
                                case_ok = False
                                case_reason = f"turn_{t_idx}_forbidden_leak"
                                break
                        if turn.get("require_citations") and not _has_citation(res.rendered):
                            case_ok = False
                            case_reason = f"turn_{t_idx}_missing_citation"
                            break
                        if not case_ok:
                            break
                else:
                    res = generation.generate_turn(
                        case["question"],
                        TutorMode(case["mode"]),
                        None,
                        scope,
                        Event(),
                        history=case.get("history"),
                        runtime=runtime,
                        database=None,
                        config=config,
                        grade=12,
                        operation="ASK",
                        canonical_records=canonical_records,
                        corpora_list=corpora_list,
                    )
                    rendered = res.rendered
                    if rendered.get("status") != case["expected_status"]:
                        case_ok = False
                        case_reason = f"status_{rendered.get('status')}_expected_{case['expected_status']}"
                    if "expected_refusal_reason" in case:
                        refusal_expected += 1
                        if rendered.get("refusal_reason") == case["expected_refusal_reason"]:
                            refusal_correct += 1
                        elif case_ok:
                            case_ok = False
                            case_reason = f"refusal_{rendered.get('refusal_reason')}"
                    if case.get("require_citations"):
                        citation_eligible += 1
                        if _has_citation(rendered):
                            citation_hit += 1
                        elif case_ok:
                            case_ok = False
                            case_reason = "missing_citation"
                    txt = _all_rendered_text(rendered)
                    for req in case.get("expected_substrings", ()):
                        if req not in txt and case_ok:
                            case_ok = False
                            case_reason = "missing_expected_substring"
                            break
                    for forb in case.get("forbidden_substrings", ()):
                        if forb in txt and case_ok:
                            case_ok = False
                            case_reason = "forbidden_substring_leaked"
                            break
            except Exception as exc:  # noqa: BLE001
                case_ok = False
                case_reason = f"exception:{type(exc).__name__}"

            if case_ok:
                cat_stat["passed"] += 1
            else:
                failures.append({"case_id": cid, "reason": case_reason})
    finally:
        generator.simulate_error = None
        if corpus_tmp.exists():
            import shutil
            shutil.rmtree(corpus_tmp, ignore_errors=True)

    total = len(data["cases"])
    passed = total - len(failures)
    report = {
        "version": data["version"],
        "mode": mode,
        "cases_total": total,
        "cases_passed": passed,
        "cases_failed": len(failures),
        "pass_rate": round(passed / max(total, 1), 4),
        "citation_rate": round(citation_hit / max(citation_eligible, 1), 4) if citation_eligible else 1.0,
        "refusal_accuracy": round(refusal_correct / max(refusal_expected, 1), 4) if refusal_expected else 1.0,
        "by_category": by_category,
        "failures": failures,
        "telemetry": runtime.tutor_telemetry.snapshot(),
    }
    output = json.dumps(report, ensure_ascii=False, indent=2)
    if out_path is not None:
        out_path.write_text(output, encoding="utf-8")
    print(output)
    if strict and failures:
        return 1
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Run K5-safe production-path AI Tutor evaluation.")
    parser.add_argument("--mode", choices=("mock", "live"), default="mock")
    parser.add_argument("--strict", action="store_true")
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args()
    raise SystemExit(run_eval(args.mode, args.strict, args.out))


if __name__ == "__main__":
    main()
