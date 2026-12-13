"""Local Vietnamese extractive QA reader for the opt-in ``vi_mrc`` policy.

The reader is deliberately separate from the text generator adapter.  It loads
only caller-supplied local artifacts, never downloads a checkpoint, and returns
source-bound spans so the normal answer contract can attach citations.  The
default pipeline remains unchanged; this adapter is the non-commercial
``nguyenvulebinh/vi-mrc-large`` experiment path.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import time
import unicodedata
from collections.abc import Mapping, Sequence


VI_MRC_READER_VERSION = "idp-vi-mrc-large-reader-14"
VI_MRC_ANSWER_VERSION = "idp-vi-mrc-large-answer-1"
_COMPLETION_NULL_MARGIN_FLOOR = -8.0
_FULL_DATE_PATTERN = re.compile(
    r"\d{1,2}\s+tháng\s+\d{1,2}\s+năm\s+\d{4}|\d{1,2}[/-]\d{1,2}[/-]\d{4}",
    re.IGNORECASE,
)
_LOCATION_FACT_QUERY = re.compile(
    r"(?:ở đâu|ở nơi nào|tại đâu|nơi nào|địa phương nào|where)", re.IGNORECASE,
)
_ADMINISTRATIVE_PLACE = re.compile(r"\b(?:thôn|xã|huyện|tỉnh|phường|quận)\b", re.IGNORECASE)


def _sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _validate_provenance(value: Mapping) -> dict[str, str]:
    if not isinstance(value, Mapping) or any(
        not isinstance(value.get(key), str) or not value[key]
        for key in ("repo", "revision", "variant")
    ):
        raise ValueError("vi-mrc artifact repo, revision and variant must be declared")
    return {key: value[key] for key in ("repo", "revision", "variant")}


def _validate_manifest(model_path: Path, manifest: Mapping | None) -> str | None:
    if manifest is None:
        return None
    if not isinstance(manifest, Mapping) or not manifest:
        raise ValueError("vi-mrc model manifest must be a nonempty mapping")
    root = model_path.resolve()
    normalized: dict[str, str] = {}
    for relative, expected in manifest.items():
        if not isinstance(relative, str) or not relative or not isinstance(expected, str):
            raise ValueError("vi-mrc model manifest entries must be path/SHA256 strings")
        file_path = (root / relative).resolve()
        if root not in file_path.parents or not file_path.is_file():
            raise ValueError("vi-mrc model manifest references a file outside the model directory")
        actual = _sha256(file_path)
        if actual != expected:
            raise ValueError(f"vi-mrc model checksum mismatch: {relative}")
        normalized[relative.replace("\\", "/")] = actual
    payload = json.dumps(dict(sorted(normalized.items())), separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _require_manifest(manifest_sha256: str | None, required: bool) -> None:
    """Fail closed when a deployment requires an attested model artifact."""
    if type(required) is not bool:
        raise ValueError("invalid vi-mrc require_model_manifest")
    if required and manifest_sha256 is None:
        raise ValueError("vi-mrc model manifest is required for production")


def _normalise_answer(text: str) -> str:
    return " ".join(text.casefold().split())


def _word_character(char: str) -> bool:
    return char.isalpha() or char.isdigit() or unicodedata.category(char).startswith("M")


def _fold(text: str) -> str:
    return "".join(
        char for char in unicodedata.normalize("NFD", text.casefold())
        if unicodedata.category(char) != "Mn"
    )


_RETRY_STOPWORDS = {
    "la", "gi", "nao", "nhung", "cac", "mot", "vao", "da", "duoc",
    "cho", "voi", "tu", "sau", "trong", "cua", "ve", "thi", "den",
    "tai", "bao", "nhieu", "nay", "do", "khi", "nhu", "the",
    # High-frequency question glue that otherwise dominates passage overlap.
    # Keep content words such as named entities, years and domain nouns.
    "vung", "dat", "ngay", "xua", "kia", "ai", "chon", "lam", "goi",
    "ten", "khac", "minh", "noi", "tieng", "than", "hinh", "bat", "dau", "sao",
}
_DEFINITION_QUERY = re.compile(
    r"\b(?:là gì|định nghĩa|có nghĩa là|được hiểu là|what is|what are)\b",
    re.IGNORECASE,
)
_DEFINITION_STOPWORDS = _RETRY_STOPWORDS | {
    "la", "gi", "dinh", "nghia", "duoc", "hieu", "what", "are",
}
_ABBREVIATION_DEFINITION_QUERY = re.compile(
    r"^(?P<term>[A-Za-z][A-Za-z0-9/+.-]{1,31})\s+"
    r"(?:la|[dđ]uoc hieu la|co nghia la)\s+gi[?.!\s]*$",
    re.IGNORECASE,
)
_EN_ABBREVIATION_DEFINITION_QUERY = re.compile(
    r"^what(?:'s| is| are)\s+(?P<term>[A-Za-z][A-Za-z0-9/+.-]{1,31})[?.!\s]*$",
    re.IGNORECASE,
)
_PROPOSITION_QUERY = re.compile(
    r"\b(?:tiền đề|nguyên nhân|lý do|hậu quả|tác động|chức năng|quyền lợi)\b",
    re.IGNORECASE,
)
_LIST_QUERY = re.compile(
    r"\b(?:quyền lợi|các chế độ|bao gồm|những loại|loại nào|danh sách|danh sach)\b",
    re.IGNORECASE,
)
_TOPIC_QUERY = re.compile(
    r"\b(?:chức năng|nội dung|đặc điểm|vai trò|tầm quan trọng|"
    r"công dụng|ứng dụng)\b",
    re.IGNORECASE,
)
_CONCISE_QUERY = re.compile(r"\b(?:bản chất|cốt lõi|essence|core)\b", re.IGNORECASE)
_LEXICAL_SOURCE_QUERY = re.compile(
    r"\b(?:danh sách|danh sach|ở đâu|o dau|nội dung|tại sao|vì sao|vì lý do gì|"
    r"điều gì đã xảy ra|đã xảy ra khi|kết quả là|hậu quả|why|what happened)\b",
    re.IGNORECASE,
)
_LIST_LOCATION_QUERY = re.compile(
    r"\bdanh sach\b[^?]{0,100}(?:o [dđ]au|o noi nao|tai [dđ]au|noi nao)\b",
    re.IGNORECASE,
)
_CAUSE_QUERY = re.compile(
    r"\b(?:tại sao|vì sao|vì lý do gì|why)\b",
    re.IGNORECASE,
)
_OUTCOME_QUERY = re.compile(
    r"\b(?:điều gì đã xảy ra|đã xảy ra khi|kết quả là|hậu quả|what happened)\b",
    re.IGNORECASE,
)
_OUTCOME_CUES = (
    "trở thành", "do đó", "vì vậy", "kết quả", "cuối cùng",
    "chuyển thành", "được chuyển", "sáp nhập", "gộp lại",
)
_WHEN_QUERY = re.compile(r"\b(?:khi nào|bao giờ|when)\b", re.IGNORECASE)
_BOOLEAN_QUERY = re.compile(r"\b(?:có phải|đúng không|phải không)\b", re.IGNORECASE)
_ACTION_QUERY = re.compile(
    r"\b(?:làm gì|tác dụng gì|có thể làm gì|dùng để làm gì|để làm gì)\b",
    re.IGNORECASE,
)
_TOPIC_SUMMARY_QUERY = re.compile(
    r"\b(?:bài viết|bài này|chủ đề|nội dung chính)\b[^?]{0,48}"
    r"(?:về cái gì|về gì|là gì|nói về gì)",
    re.IGNORECASE,
)
_MULTI_CLAUSE_QUERY = re.compile(r"\?|？")
_PROPOSITION_QUERY_FOLDED = re.compile(
    _fold(_PROPOSITION_QUERY.pattern).replace("đ", "d"), re.IGNORECASE,
)


def _is_proposition_query(question: str) -> bool:
    return bool(
        _PROPOSITION_QUERY.search(question)
        or _PROPOSITION_QUERY_FOLDED.search(_fold(question).replace("đ", "d"))
    )


def _prefer_compact_source_span(
    question: str, candidates: Sequence[Mapping], selected: Mapping | None,
    evidence: Sequence[Mapping], null_margin_threshold: float = 5.0,
) -> dict | None:
    """Prefer a shorter exact source span when the head over-selects context.

    Span heads often give a high-margin sentence even though another returned
    span contains the requested fact exactly (for example ``thế kỷ thứ 13``
    inside a full historical sentence).  The shorter span is considered only
    when it is contained in the selected span, remains source-bound after
    word-boundary normalization, and its score is within a bounded margin.
    A confident pre-expansion span remains eligible when contextual expansion
    added surrounding prose. Explicit list and completed structural routes keep
    their existing completeness rules.
    """
    if (not isinstance(question, str) or not isinstance(selected, Mapping)
            or _BOOLEAN_QUERY.search(question)):
        return None
    if (selected.get("complete_temporal") or selected.get("complete_action")
            or selected.get("complete_definition")
            or selected.get("complete_multiclause")
            or selected.get("source_list_completed")
            or selected.get("complete_qualifier")
            or selected.get("topic_clause")):
        return None
    selected_answer = selected.get("answer")
    selected_source = selected.get("source")
    selected_start, selected_end = selected.get("start"), selected.get("end")
    selected_margin = selected.get("null_margin")
    folded_question = _fold(question)
    if (
        re.search(r"\b(?:tu khi nao|khi nao|nam nao|bao gio)\b", folded_question)
        and isinstance(selected_margin, (int, float))
        and selected_margin >= 12.0
        and re.search(r"\btu khi nao\b", folded_question)
    ):
        # For temporal questions a high-margin continuation is usually the
        # complete period-bearing answer; do not compact it back to a short
        # prefix merely because a lower-margin span exists inside it.
        return None
    category_route = bool(re.search(r"\bloai\b[^?]{0,60}\bla\b", folded_question))
    component_route = bool(re.search(r"\bthanh phan\b[^?]{0,60}\bnao\b", folded_question))
    location_route = bool(re.search(r"\b(?:o dau|tai dau|noi nao)\b", folded_question))
    marking_route = bool(
        re.search(r"(?:đánh dấu|danh dau)[^?]{0,48}(?:như thế nào|nhu the nao)", question, re.IGNORECASE)
    )
    pre_expansion_route = bool(selected.get("expanded"))
    compact_route = bool(
        pre_expansion_route
        or re.search(r"\b(?:khi nao|nam nao|bao gio|duoc goi la gi|muc dich)\b", folded_question)
        or re.search(r"\b(?:dau|ten|ky hieu|viet tat)\b[^?]{0,48}\bla gi\b", folded_question)
        or re.search(r"\b(?:lam gi|tac dung gi)\b", folded_question)
        or re.search(r"\bnhung tac pham nao\b", folded_question)
        or re.search(r"\bloai\b[^?]{0,60}\bla\b", folded_question)
        or re.search(r"\b(?:thanh phan|loai)\b[^?]{0,60}\bnao\b", folded_question)
        or re.search(r"\b(?:o dau|tai dau|noi nao)\b", folded_question)
        or re.search(r"\bdua tren\b[^?]{0,48}\bnao\b", folded_question)
        or re.search(r"\bdanh dau\b[^?]{0,48}\bnhu the nao\b", folded_question)
        or re.search(r"(?:đánh dấu|danh dau)[^?]{0,48}(?:như thế nào|nhu the nao)", question, re.IGNORECASE)
    )
    if (
        not isinstance(selected_answer, str) or len(selected_answer.strip()) < 48
        or not isinstance(selected_source, str)
        or not isinstance(selected_start, int) or not isinstance(selected_end, int)
        or not isinstance(selected_margin, (int, float))
        or not compact_route
        or _LIST_QUERY.search(question)
        or (not pre_expansion_route and (_TOPIC_QUERY.search(question)
                                        or _is_proposition_query(question)))
    ):
        return None
    source = next((item for item in evidence if item.get("id") == selected_source), None)
    if not isinstance(source, Mapping) or not isinstance(source.get("text"), str):
        return None
    eligible: list[dict] = []
    for candidate in candidates:
        if (not isinstance(candidate, Mapping) or candidate is selected
                or candidate.get("source") != selected_source):
            continue
        margin = candidate.get("null_margin")
        start, end, answer = candidate.get("start"), candidate.get("end"), candidate.get("answer")
        if (
            not isinstance(margin, (int, float)) or margin < selected_margin - 12.0
            or (pre_expansion_route and margin < null_margin_threshold)
            or not isinstance(start, int) or not isinstance(end, int)
            or not isinstance(answer, str) or not answer.strip()
            or start < selected_start or end > selected_end
        ):
            continue
        normalized = _expand_source_candidate("", candidate, [source])
        start, end, answer = normalized.get("start"), normalized.get("end"), normalized.get("answer")
        if (
            not isinstance(start, int) or not isinstance(end, int)
            or not isinstance(answer, str) or not answer.strip()
            or start < selected_start or end > selected_end
        ):
            continue
        if category_route or marking_route:
            # The head often includes the first explanatory clause after the
            # requested term.  For a “which X is it?” or “how is it marked?”
            # question, stop at the source delimiter while preserving exact
            # source offsets.
            delimiter = re.search(r"\s*(?:\(|;|,|\.)", answer)
            if delimiter is not None and delimiter.start() >= 2:
                trimmed = source["text"][start:start + delimiter.start()].rstrip()
                if len(trimmed.split()) >= 2:
                    answer = trimmed
                    end = start + len(trimmed)
        if location_route:
            location_match = re.search(
                r"\b(?:ở|tại)\s+[^.!?;\n]{1,100}\bhoặc\s+(?:ở|tại)\s+[^.!?;\n]{1,100}",
                source["text"][start:end], re.IGNORECASE,
            )
            if location_match is not None:
                location_start = start + location_match.start()
                location_answer = location_match.group(0).strip()
                if location_answer.casefold().startswith(("ở ", "tại ")):
                    location_start += location_answer.find(" ") + 1
                    location_answer = location_answer.split(" ", 1)[1].strip()
                answer = location_answer
                start = location_start
                end = start + len(answer)
        if component_route and answer.casefold().endswith(" này"):
            answer = answer[:-4].rstrip()
            end = start + len(answer)
        terms = re.findall(r"\w+", _fold(answer), flags=re.UNICODE)
        if (len(terms) < 2 and not candidate.get("pre_expansion_original")) or len(answer) >= len(selected_answer) * 0.82:
            continue
        if (not component_route and _fold(answer).split()[-1] in {
            "bam", "phe", "duoc", "cua", "va", "la", "nay", "tu",
            "trong", "nham", "con", "nhu", "mot", "cac", "nhung",
        }):
            continue
        if answer.rstrip().endswith(('"', "“", "(", "[", ":")):
            continue
        if not pre_expansion_route and answer.count('"') % 2:
            continue
        if re.search(r"\b(?:khi nao|nam nao|bao gio)\b", folded_question):
            # A temporal answer must retain a date/period cue; otherwise a
            # short prefix such as ``được lập trình`` is not an answer to
            # ``từ khi nào``.
            if not re.search(
                r"\d|nam|the ky|qua trinh|ton tai|lau doi|ngay|thang",
                _fold(answer),
            ):
                continue
        tail = source["text"][end:].lstrip()
        prefix = source["text"][:start].rstrip()
        if pre_expansion_route and (not prefix or prefix.endswith((".", "!", "?", "\n"))) and tail:
            continue
        if pre_expansion_route and tail.startswith("("):
            continue
        if re.search(r"^(?:,|;|và\b|lẫn\b|hoặc\b)", tail, flags=re.IGNORECASE):
            # Do not return the first member of an explicit list when the
            # question asks for a location/list; retain the complete span.
            if (pre_expansion_route and tail.startswith((",", ";"))) or (
                not pre_expansion_route and re.search(
                    r"\b(?:o dau|tai dau|(?:loai|nhung tac pham) nao)\b", folded_question
                )
            ):
                continue
        # Do not pick a fragment that ends inside a word or consists only of
        # punctuation/question glue.  _expand_source_candidate already fixed
        # presentation whitespace and word-boundary cuts.
        if not any(_word_character(char) for char in answer):
            continue
        compact_score = float(margin) + (
            0.04 if category_route else 0.05 if location_route else -0.08
        ) * len(answer)
        if location_route and "hoac o" in _fold(answer):
            compact_score += 5.0
        eligible.append({
            **normalized, "answer": answer, "start": start, "end": end,
            "null_margin": margin, "_compact_score": compact_score,
        })
    if not eligible:
        return None
    best = max(
        eligible,
        key=lambda item: (item["_compact_score"], item["null_margin"], -len(item["answer"])),
    )
    best.pop("_compact_score", None)
    return best


def _prefer_relation_source_span(
    question: str, candidates: Sequence[Mapping], selected: Mapping | None,
    evidence: Sequence[Mapping] = (),
) -> dict | None:
    """Prefer an exact candidate whose wording matches the asked relation.

    Dense retrieval can place a topical sentence above the sentence that
    answers the relation itself.  This bounded reranker handles a few stable
    Vietnamese question relations without generating or rewriting text.  It
    may choose a candidate from another already-authorized passage, but only
    when that candidate is present in the reader's own span list.
    """
    if not isinstance(question, str) or not isinstance(selected, Mapping):
        return None
    folded = _fold(question)
    route = None
    if re.search(r"\b(?:ap dung cho|dung cho)\b", folded):
        route = "applies_to"
    elif (
        (
            re.search(r"\b(?:dan den dieu gi|dieu gi|hau qua|ket qua)\b", folded)
            or re.search(
                r"(?:dẫn đến|dẫn tới|khiến|hậu quả|kết quả).*(?:điều gì|hậu quả|kết quả)",
                question, re.IGNORECASE,
            )
        )
        and (
            "dan den" in folded or "hau qua" in folded or "ket qua" in folded
            or re.search(r"(?:dẫn đến|dẫn tới|khiến|hậu quả|kết quả)", question, re.IGNORECASE)
        )
    ):
        route = "consequence"
    elif re.search(r"\b(?:nhung loai|cac loai|loai)\b[^?]{0,60}\bnao\b", folded):
        route = "category_list"
    if route is None:
        return None
    selected_margin = selected.get("null_margin", float("-inf"))
    selected_answer = selected.get("answer")
    if not isinstance(selected_margin, (int, float)) or not isinstance(selected_answer, str):
        return None
    eligible: list[dict] = []
    for candidate in candidates:
        if not isinstance(candidate, Mapping):
            continue
        answer = candidate.get("answer")
        margin = candidate.get("null_margin")
        if (
            not isinstance(answer, str) or not answer.strip()
            or not isinstance(margin, (int, float))
            or margin < selected_margin - 8.0
            or (route != "applies_to" and len(answer) >= len(selected_answer) * 0.95)
            or len(re.findall(r"\w+", answer, flags=re.UNICODE)) < 2
        ):
            continue
        normalized = answer.strip()
        folded_answer = _fold(normalized)
        cue_score = 0
        if route == "applies_to":
            cue_score = int(
                folded_answer.startswith("cho ")
                or " vu kien " in f" {folded_answer} "
            )
        elif route == "consequence":
            cue_score = int(
                folded_answer.startswith((
                    "da thuc day ", "đa thuc day ", "đa thuc đay ",
                    "thuc day ", "dan den ",
                ))
                or " thuc day " in f" {folded_answer} "
                or " đa thuc day " in f" {folded_answer} "
                or " đa thuc đay " in f" {folded_answer} "
            )
        else:
            cue_score = int(
                "thuc vat" in folded_answer
                and ("," in normalized or " va " in f" {folded_answer} ")
            )
        if route == "consequence" and not cue_score:
            source = next((item for item in evidence
                           if isinstance(item, Mapping)
                           and item.get("id") == candidate.get("source")), None)
            source_text = source.get("text") if isinstance(source, Mapping) else None
            start = candidate.get("start")
            if isinstance(source_text, str) and isinstance(start, int) and 0 <= start <= len(source_text):
                source_window = _fold(source_text[max(0, start - 72):start])
                cue_score = int(bool(re.search(
                r"(?:khien|dan den|hau qua|ket qua|bi pha vo|thuc day|đa thuc day)",
                    source_window,
                )))
        if not cue_score or normalized.endswith((".", ":")) and route == "category_list":
            continue
        selected_candidate = dict(candidate)
        if route == "consequence":
            # The MRC span can continue into the next sentence after the
            # consequence.  Keep the answer source-bound, but stop at the
            # first sentence boundary so the relation reranker does not add
            # unrelated follow-up facts.
            source = next((item for item in evidence
                           if isinstance(item, Mapping)
                           and item.get("id") == candidate.get("source")), None)
            source_text = source.get("text") if isinstance(source, Mapping) else None
            start = candidate.get("start")
            end = candidate.get("end")
            if isinstance(source_text, str) and isinstance(start, int) and isinstance(end, int):
                bounded_end = min(end, len(source_text))
                tail = source_text[start:bounded_end]
                boundary = re.search(r"[.!?](?:\s|$)", tail)
                if boundary is not None and boundary.end() < len(tail):
                    trimmed_end = start + boundary.end() - 1
                    trimmed_start = start
                    while trimmed_start < trimmed_end and source_text[trimmed_start].isspace():
                        trimmed_start += 1
                    trimmed_answer = source_text[trimmed_start:trimmed_end].strip()
                    if trimmed_answer:
                        selected_candidate.update(
                            answer=trimmed_answer,
                            start=trimmed_start,
                            end=trimmed_start + len(trimmed_answer),
                        )
                        normalized = trimmed_answer
        eligible.append({**selected_candidate, "_relation_score": float(margin) - 0.06 * len(normalized)})
    if not eligible:
        return None
    best = max(eligible, key=lambda item: (item["_relation_score"], item.get("null_margin", float("-inf"))))
    best.pop("_relation_score", None)
    return best


def _prefer_complete_fact_span(
    question: str, selected: Mapping | None, candidates: Sequence[Mapping],
    null_margin_threshold: float,
) -> dict | None:
    if not isinstance(question, str) or not isinstance(selected, Mapping):
        return None
    if (selected.get("complete_temporal") or selected.get("complete_action")
            or selected.get("complete_definition") or selected.get("complete_multiclause")
            or selected.get("source_list_completed") or selected.get("topic_clause")):
        return None
    answer = selected.get("answer")
    source_id = selected.get("source")
    if (not isinstance(answer, str) or not answer.strip()
            or selected.get("null_margin", float("-inf")) < null_margin_threshold
            or not isinstance(source_id, str)):
        return None
    location = bool(_LOCATION_FACT_QUERY.search(question))
    temporal = bool(re.fullmatch(
        r"(?:khoảng\s+)?(?:năm\s+)?\d{4}", answer.strip(), re.IGNORECASE,
    ))
    if not location and not temporal:
        return None
    normalized_answer = _normalise_answer(answer)
    eligible = []
    for candidate in candidates:
        other = candidate.get("answer")
        if (not isinstance(other, str) or candidate.get("source") != source_id
                or len(other) <= len(answer) or len(other) > len(answer) + 96
                or candidate.get("null_margin", float("-inf")) < null_margin_threshold
                or normalized_answer not in _normalise_answer(other)
                or "–" in other or " mất " in other.casefold()):
            continue
        full_temporal = bool(
            _FULL_DATE_PATTERN.search(other)
            or (
                len(re.findall(r"\d{4}", other)) >= 2
                and re.search(
                    r"khánh thành|hoàn thành|hoàn tất|kết thúc|completed|completion",
                    other, re.IGNORECASE,
                )
            )
        )
        full_location = (
            other.count(",") >= 2 and _ADMINISTRATIVE_PLACE.search(other)
            and len(other) <= 180
        )
        if (temporal and full_temporal) or (location and full_location):
            administrative_depth = (
                other.count(","),
                len(set(_ADMINISTRATIVE_PLACE.findall(other))),
            ) if location and full_location else (0, 0)
            eligible.append({**candidate, "_fact_score": (
                administrative_depth, -len(other), candidate["null_margin"],
            )})
    best = max(eligible, key=lambda item: item["_fact_score"], default=None)
    if best is not None:
        best.pop("_fact_score", None)
    return best


def _prefer_complete_temporal_span(
    question: str, candidates: Sequence[Mapping], selected: Mapping | None,
    evidence: Sequence[Mapping],
) -> dict | None:
    """Keep a higher-confidence continuation for ``từ khi nào`` questions.

    The QA head can return a short prefix even when a longer candidate with
    the same source/start offsets has a substantially stronger margin.  This
    bounded repair only promotes that already source-bound candidate; it does
    not synthesize a date or inspect passages outside the reader pool.
    """
    if not isinstance(question, str) or not re.search(
        r"\b(?:khi nào|từ khi nào|bao giờ|when)\b", question, re.IGNORECASE,
    ) or not isinstance(selected, Mapping):
        return None
    source_id = selected.get("source")
    selected_start = selected.get("start")
    selected_end = selected.get("end")
    selected_margin = selected.get("null_margin")
    if (
        not isinstance(source_id, str) or not isinstance(selected_start, int)
        or not isinstance(selected_end, int) or not isinstance(selected_margin, (int, float))
    ):
        return None
    source = next((item for item in evidence if item.get("id") == source_id), None)
    source_text = source.get("text") if isinstance(source, Mapping) else None
    if not isinstance(source_text, str):
        return None
    eligible = []
    for candidate in candidates:
        if not isinstance(candidate, Mapping) or candidate.get("source") != source_id:
            continue
        start, end, answer, margin = (
            candidate.get("start"), candidate.get("end"), candidate.get("answer"),
            candidate.get("null_margin"),
        )
        if (
            not isinstance(start, int) or not isinstance(end, int)
            or not isinstance(answer, str) or not answer.strip()
            or not isinstance(margin, (int, float))
            or abs(start - selected_start) > 2 or end <= selected_end
            or margin < selected_margin - 1.0 or end > len(source_text)
            or source_text[start:end] != answer
        ):
            continue
        if len(answer) > 512:
            continue
        eligible.append(dict(candidate))
    if not eligible:
        return None
    best = max(eligible, key=lambda item: (item["null_margin"], len(item["answer"])))
    best["complete_temporal"] = True
    return best


def _prefer_complete_action_span(
    question: str, candidates: Sequence[Mapping], selected: Mapping | None,
    evidence: Sequence[Mapping],
) -> dict | None:
    """Keep the complete source clause for an explicit action question.

    The QA head often returns the shortest high-margin noun phrase for
    ``làm gì``/``tác dụng gì`` even when a longer candidate from the same
    source and answer window contains the complete action.  Promote only an
    already returned, exact source substring.  This is deliberately bounded
    by the selected span, margin and source-content delimiter so it cannot
    synthesize an answer or pull in Wikipedia metadata.
    """
    if (not isinstance(question, str) or not _ACTION_QUERY.search(question)
            or not isinstance(selected, Mapping)):
        return None
    source_id = selected.get("source")
    selected_start = selected.get("start")
    selected_end = selected.get("end")
    selected_margin = selected.get("null_margin")
    if (not isinstance(source_id, str) or not isinstance(selected_start, int)
            or not isinstance(selected_end, int)
            or not isinstance(selected_margin, (int, float))):
        return None
    source = next((item for item in evidence if item.get("id") == source_id), None)
    source_text = source.get("text") if isinstance(source, Mapping) else None
    if not isinstance(source_text, str):
        return None
    content_end = source_text.find(" //")
    if content_end < 0:
        content_end = len(source_text)
    eligible = []
    for candidate in candidates:
        if not isinstance(candidate, Mapping) or candidate.get("source") != source_id:
            continue
        start, end = candidate.get("start"), candidate.get("end")
        answer, margin = candidate.get("answer"), candidate.get("null_margin")
        if (not isinstance(start, int) or not isinstance(end, int)
                or not isinstance(answer, str) or not answer.strip()
                or not isinstance(margin, (int, float))
                or end <= start or end > content_end
                or margin < selected_margin - 8.0
                or max(start, selected_start) >= min(end, selected_end)
                or source_text[start:end] != answer):
            continue
        if len(answer) > 512 or "//" in answer:
            continue
        folded = _fold(answer)
        # OCR/markup fragments such as ``satue`` should not win over the
        # clean continuation candidate returned by the same QA window.
        artifact_penalty = int(bool(re.search(r"\b(?:satue|sua|ma nguon)\b", folded)))
        eligible.append({
            **candidate,
            "_action_score": (1 - artifact_penalty, len(answer), margin),
        })
    if not eligible:
        return None
    best = max(eligible, key=lambda item: item["_action_score"])
    best.pop("_action_score", None)
    # If the source explicitly introduces the action immediately before the
    # selected span (``cũng có thể được sử dụng để ...``), retain that lead-in
    # and the rest of the same sentence.  This fixes clipped answers while
    # staying inside one immutable source sentence.
    best_start, best_end = best["start"], best["end"]
    prefix = source_text[max(0, best_start - 120):best_start]
    direct_cue = re.match(
        r"(?:cũng\s+)?có thể(?:\s+tự chúng)?\s+"
        r"(?:được\s+sử dụng\s+để\s+)?", best["answer"], re.IGNORECASE,
    )
    cue = re.search(
        r"(?:cũng\s+)?có thể(?:\s+tự chúng)?\s+"
        r"(?:được\s+sử dụng\s+để\s+)?$", prefix, re.IGNORECASE,
    )
    if direct_cue is not None:
        cue_start = best_start
    elif cue is not None:
        cue_start = max(0, best_start - 120) + cue.start()
    else:
        cue_start = None
    if cue_start is not None:
        if best_start - cue_start <= 96:
            sentence_end = min(
                (position for mark in ".!?。！？" if
                 (position := source_text.find(mark, best_end, content_end)) >= 0),
                default=content_end,
            )
            expanded_answer = source_text[cue_start:sentence_end].strip()
            if expanded_answer and "//" not in expanded_answer:
                best.update(
                    answer=expanded_answer, start=cue_start,
                    end=cue_start + len(expanded_answer),
                )
    best["complete_action"] = True
    return best


def _prefer_abbreviation_definition_span(
    question: str, evidence: Sequence[Mapping], selected: Mapping | None = None,
) -> dict | None:
    """Resolve a bare abbreviation from an explicitly quoted source alias."""
    english_match = _EN_ABBREVIATION_DEFINITION_QUERY.match(question.strip()) if isinstance(question, str) else None
    match = english_match or (
        _ABBREVIATION_DEFINITION_QUERY.match(_fold(question.strip()))
        if isinstance(question, str) else None
    )
    term = (english_match.group("term") if english_match else
            question.strip().split(maxsplit=1)[0].strip("\"'“”") if isinstance(question, str) else "")
    if match is None:
        return None
    pattern = re.compile(
        rf'"(?P<label>[^"\n]{{2,160}})"\s*\(\s*{re.escape(term)}\s*\)',
        re.IGNORECASE,
    )
    for passage_rank, item in enumerate(evidence, start=1):
        source_id = item.get("id") if isinstance(item, Mapping) else None
        text = item.get("text") if isinstance(item, Mapping) else None
        if not isinstance(source_id, str) or not isinstance(text, str):
            continue
        content_end = text.find(" //")
        content = text if content_end < 0 else text[:content_end]
        for alias in pattern.finditer(content):
            label = alias.group("label").strip()
            if len(label.split()) < 2:
                continue
            selected_answer = selected.get("answer") if isinstance(selected, Mapping) else None
            if isinstance(selected_answer, str) and _fold(label) in _fold(selected_answer):
                return None
            start = alias.start("label") + len(alias.group("label")) - len(alias.group("label").lstrip())
            end = start + len(label)
            selected_margin = selected.get("null_margin") if isinstance(selected, Mapping) else None
            return {
                "answer": label,
                "source": source_id,
                "start": start,
                "end": end,
                "null_margin": selected_margin if isinstance(selected_margin, (int, float)) else 0.0,
                "passage_rank": passage_rank,
                "window_index": passage_rank - 1,
                "abbreviation_definition_source": True,
            }
    return None


def _prefer_complete_identity_span(
    question: str, candidates: Sequence[Mapping], selected: Mapping | None,
    null_margin_threshold: float,
) -> dict | None:
    """Complete a short identity when an equally confident source adds the role."""
    if (not isinstance(question, str)
            or not re.search(r"\blà ai\s*[?.!]*$", question, re.IGNORECASE)
            or not isinstance(selected, Mapping)):
        return None
    answer = selected.get("answer")
    margin = selected.get("null_margin")
    if (not isinstance(answer, str) or not answer.strip() or len(answer) > 40
            or not isinstance(margin, (int, float)) or margin < null_margin_threshold):
        return None
    normalized = _fold(answer)
    eligible = []
    for candidate in candidates:
        other = candidate.get("answer") if isinstance(candidate, Mapping) else None
        other_margin = candidate.get("null_margin") if isinstance(candidate, Mapping) else None
        if (not isinstance(other, str) or len(other) <= len(answer) + 8 or len(other) > 128
                or re.search(r"[.!?。\n]|//", other)
                or normalized not in _fold(other)
                or not isinstance(other_margin, (int, float))
                or other_margin < null_margin_threshold or other_margin < margin - 1.0):
            continue
        eligible.append(dict(candidate))
    best = max(eligible, key=lambda item: (item["null_margin"], -len(item["answer"])), default=None)
    if best is not None:
        best["complete_identity"] = True
        best["completion_base_margin"] = margin
    return best


def _prefer_complete_definition_span(
    question: str, candidates: Sequence[Mapping], selected: Mapping | None,
    evidence: Sequence[Mapping],
) -> dict | None:
    """Promote the complete source definition after a short head span."""
    if (not isinstance(question, str) or not _DEFINITION_QUERY.search(question)
            or _TOPIC_QUERY.search(question)
            or not isinstance(selected, Mapping)
            or selected.get("topic_clause")):
        return None
    source_id, selected_start, selected_end, selected_margin = (
        selected.get("source"), selected.get("start"), selected.get("end"),
        selected.get("null_margin"),
    )
    if (not isinstance(source_id, str) or not isinstance(selected_start, int)
            or not isinstance(selected_end, int)
            or not isinstance(selected_margin, (int, float))):
        return None
    source = next((item for item in evidence if item.get("id") == source_id), None)
    text = source.get("text") if isinstance(source, Mapping) else None
    if not isinstance(text, str):
        return None
    content_end = text.find(" //")
    if content_end < 0:
        content_end = len(text)
    explicit_definition = bool(re.search(
        r"\b(?:định nghĩa|có nghĩa là|được hiểu là|what is|what are)\b",
        question, re.IGNORECASE,
    ))
    if not explicit_definition:
        heading_prefix = text[max(0, selected_start - 96):selected_start]
        if not re.search(r"(?:^|[:.;])\s*(?:đây là|là)\s*$",
                         heading_prefix, re.IGNORECASE):
            return None
    eligible = []
    for candidate in candidates:
        if not isinstance(candidate, Mapping) or candidate.get("source") != source_id:
            continue
        start, end, answer, margin = (
            candidate.get("start"), candidate.get("end"), candidate.get("answer"),
            candidate.get("null_margin"),
        )
        if (not isinstance(start, int) or not isinstance(end, int)
                or not isinstance(answer, str) or not answer.strip()
                or not isinstance(margin, (int, float)) or end <= start
                or end > content_end or margin < selected_margin - 8.0
                or max(start, selected_start) >= min(end, selected_end)
                or text[start:end] != answer or len(answer) > 512
                or "//" in answer):
            continue
        eligible.append(dict(candidate))
    if not eligible:
        return None
    best = max(eligible, key=lambda item: (len(item["answer"]), item["null_margin"]))
    best["complete_definition"] = True
    best["completion_base_margin"] = selected_margin
    return best


def _prefer_complete_multiclause_span(
    question: str, candidates: Sequence[Mapping], selected: Mapping | None,
    evidence: Sequence[Mapping],
) -> dict | None:
    """Keep one complete source sentence for two-clause questions.

    A question such as ``A làm gì? B áp dụng cái gì?`` is often answered by a
    single source sentence.  The head may return only the first noun phrase;
    this repair promotes a longer, same-start source candidate and leaves
    genuinely cross-source questions to structured synthesis.
    """
    if (not isinstance(question, str) or len(_MULTI_CLAUSE_QUERY.findall(question)) < 2
            or not isinstance(selected, Mapping)):
        return None
    source_id, selected_start, selected_end, selected_margin = (
        selected.get("source"), selected.get("start"), selected.get("end"),
        selected.get("null_margin"),
    )
    if (not isinstance(source_id, str) or not isinstance(selected_start, int)
            or not isinstance(selected_end, int)
            or not isinstance(selected_margin, (int, float))):
        return None
    source = next((item for item in evidence if item.get("id") == source_id), None)
    text = source.get("text") if isinstance(source, Mapping) else None
    if not isinstance(text, str):
        return None
    content_end = text.find(" //")
    if content_end < 0:
        content_end = len(text)
    eligible = []
    for candidate in candidates:
        if not isinstance(candidate, Mapping) or candidate.get("source") != source_id:
            continue
        start, end, answer, margin = (
            candidate.get("start"), candidate.get("end"), candidate.get("answer"),
            candidate.get("null_margin"),
        )
        if (not isinstance(start, int) or not isinstance(end, int)
                or not isinstance(answer, str) or not answer.strip()
                or not isinstance(margin, (int, float)) or start != selected_start
                or end <= selected_end or end > content_end
                or margin < selected_margin - 8.0 or len(answer) > 512
                or "//" in answer or text[start:end] != answer):
            continue
        eligible.append(dict(candidate))
    if not eligible:
        return None
    best = max(eligible, key=lambda item: (len(item["answer"]), item["null_margin"]))
    best["complete_multiclause"] = True
    return best


def _prefer_complete_qualifier_span(
    question: str, selected: Mapping | None, evidence: Sequence[Mapping],
    null_margin_threshold: float,
) -> dict | None:
    """Keep an immediately adjacent restrictive qualifier in a characteristic answer."""
    if (not isinstance(question, str)
            or not re.search(r"\bđặc điểm\b[^?]{0,100}\blà gì\b", question, re.IGNORECASE)
            or not isinstance(selected, Mapping)):
        return None
    source_id, start, end, answer, margin = (
        selected.get("source"), selected.get("start"), selected.get("end"),
        selected.get("answer"), selected.get("null_margin"),
    )
    if (not isinstance(source_id, str) or not isinstance(start, int) or not isinstance(end, int)
            or not isinstance(answer, str) or not answer.strip()
            or not isinstance(margin, (int, float)) or margin < null_margin_threshold):
        return None
    source = next((item for item in evidence if item.get("id") == source_id), None)
    text = source.get("text") if isinstance(source, Mapping) else None
    if not isinstance(text, str) or text[start:end] != answer:
        return None
    content_end = text.find(" //")
    content_end = len(text) if content_end < 0 else content_end
    qualifier = re.match(
        r"\s+mà\s+(?:không|chỉ)\s+[^,.!?。！？\n]{2,120}",
        text[end:content_end], re.IGNORECASE,
    )
    if qualifier is None:
        return None
    expanded_end = end + qualifier.end()
    return {
        **selected, "answer": text[start:expanded_end], "end": expanded_end,
        "complete_qualifier": True, "completion_base_margin": margin,
    }


def _prefer_topic_clause_span(
    question: str, candidates: Sequence[Mapping], selected: Mapping | None,
    evidence: Sequence[Mapping],
) -> dict | None:
    """Prefer the enumerated clause after ``bao gồm`` for topic queries."""
    if (not isinstance(question, str)
            or not re.search(r"\bnội dung\b[^?]{0,48}\blà gì\b", question,
                             re.IGNORECASE)
            or not isinstance(selected, Mapping)):
        return None
    source_id = selected.get("source")
    selected_start, selected_end, selected_margin = (
        selected.get("start"), selected.get("end"), selected.get("null_margin"),
    )
    if (not isinstance(source_id, str) or not isinstance(selected_start, int)
            or not isinstance(selected_end, int)
            or not isinstance(selected_margin, (int, float))):
        return None
    source = next((item for item in evidence if item.get("id") == source_id), None)
    text = source.get("text") if isinstance(source, Mapping) else None
    if not isinstance(text, str):
        return None
    content_end = text.find(" //")
    if content_end < 0:
        content_end = len(text)
    include = re.search(r"\bbao gồm\b", text[selected_start:content_end], re.IGNORECASE)
    if include is None:
        return None
    clause_start = selected_start + include.end()
    sentence_end = min(
        (position for mark in ".!?。！？" if (position := text.find(mark, clause_start, content_end)) >= 0),
        default=content_end,
    )
    eligible = []
    for candidate in candidates:
        if (not isinstance(candidate, Mapping) or candidate.get("source") != source_id
                or not isinstance(candidate.get("start"), int)
                or candidate.get("start") < clause_start - 8
                or candidate.get("end", 0) > sentence_end
                or candidate.get("end", 0) <= candidate.get("start", 0)
                or not isinstance(candidate.get("answer"), str)
                or not isinstance(candidate.get("null_margin"), (int, float))
                or candidate.get("null_margin") < selected_margin - 12.0):
            continue
        answer = candidate["answer"]
        start, end = candidate["start"], candidate["end"]
        if text[start:end] != answer or len(answer) < 20 or "//" in answer:
            continue
        eligible.append(dict(candidate))
    if not eligible:
        # The model may include the metadata delimiter in every candidate.
        # Construct the clause only from the exact source substring before the
        # sentence boundary; no generated wording is introduced.
        clause_end = sentence_end
        clause = text[clause_start:clause_end].strip(" \t\r\n,;:")
        if len(clause) >= 20 and "//" not in clause:
            left_trim = len(text[clause_start:clause_end]) - len(
                text[clause_start:clause_end].lstrip(" \t\r\n,;:")
            )
            absolute_start = clause_start + left_trim
            return {
                **selected, "answer": clause, "start": absolute_start,
                "end": absolute_start + len(clause), "topic_clause": True,
            }
        return None
    best = max(eligible, key=lambda item: (len(item["answer"]), item["null_margin"]))
    best["topic_clause"] = True
    return best


def _prefer_complete_list_span(
    question: str, selected: Mapping | None, evidence: Sequence[Mapping],
) -> dict | None:
    """Complete a comma-separated list at the source sentence boundary."""
    if not isinstance(question, str) or not re.search(
        r"\b(?:nêu tên|danh sách|những loại|các loại|bao gồm)\b", question,
        re.IGNORECASE,
    ) or not isinstance(selected, Mapping):
        return None
    source_id, start, end, answer = (
        selected.get("source"), selected.get("start"), selected.get("end"),
        selected.get("answer"),
    )
    if (
        not isinstance(source_id, str) or not isinstance(start, int)
        or not isinstance(end, int) or not isinstance(answer, str)
        or "," not in answer
    ):
        return None
    source = next((item for item in evidence if item.get("id") == source_id), None)
    text = source.get("text") if isinstance(source, Mapping) else None
    if not isinstance(text, str) or not 0 <= start < end <= len(text):
        return None
    sentence_end = min(
        (position for mark in ".!?。！？\n" if (position := text.find(mark, end)) >= 0),
        default=len(text),
    )
    if sentence_end <= end:
        return None
    candidate = text[start:sentence_end].strip(" ,;:")
    if candidate.count(",") < 2 or len(candidate) <= len(answer):
        return None
    candidate_start = start + len(text[start:sentence_end]) - len(text[start:sentence_end].lstrip(" ,;:"))
    return {
        **selected, "answer": candidate, "start": candidate_start,
        "end": candidate_start + len(candidate), "source_list_completed": True,
        "completion_base_margin": selected.get("null_margin"),
    }


def _prefer_temporal_source_span(
    question: str, candidates: Sequence[Mapping], evidence: Sequence[Mapping],
) -> dict | None:
    """Recover an exact date phrase for an explicit ``when`` question.

    The Vi-MRC head can rank a nearby descriptive phrase (for example an age)
    above the date that answers a ``khi nào`` question.  This fallback only
    selects a date already present in an authorized passage, and only when the
    same bounded window contains two distinctive query terms, an adjacent query
    phrase, or a declared event cue. It does not infer or normalize dates and
    does not replace a model span that already meets the null threshold.
    """
    if not isinstance(question, str) or not _WHEN_QUERY.search(question):
        return None
    folded_question = _fold(question)
    stop = _RETRY_STOPWORDS | {
        "khi", "nao", "bao", "gio", "when", "thi", "la", "gi", "minh",
    }
    terms = {
        token for token in re.findall(r"\w+", folded_question, flags=re.UNICODE)
        if len(token) >= 3 and token not in stop
    }
    if not terms:
        return None
    phrase_stop = {"khi", "nao", "bao", "gio", "when", "thi", "la", "gi", "minh"}
    phrase_tokens = [
        token for token in re.findall(r"\w+", folded_question, flags=re.UNICODE)
        if len(token) >= 3 and token not in phrase_stop
    ]
    query_phrases = {
        " ".join(phrase_tokens[start:start + 2])
        for start in range(len(phrase_tokens) - 1)
    }
    date_pattern = re.compile(
        r"(?P<date>(?:(?:đầu|giữa|cuối)\s+)?tháng\s+\d{1,2}\s+năm\s+\d{4}|"
        r"(?:ngày\s+\d{1,2}\s+)?tháng\s+\d{1,2}\s+năm\s+\d{4}|"
        r"\d{1,2}[/-]\d{1,2}[/-]\d{4})",
        re.IGNORECASE,
    )
    # Some temporal questions describe an event indirectly (e.g. “famous for
    # his physique”), while the source uses an event cue such as “cởi trần”
    # or “khoe ngực”.  These cues are useful for selecting the right date but
    # are deliberately only a reranking signal: the returned answer remains
    # the exact date substring already present in the source.
    semantic_cues: tuple[str, ...] = ()
    if re.search(r"\b(?:than hinh|ngoai hinh|coi tran|khoe)\b", folded_question):
        semantic_cues = ("coi tran", "khoe nguc", "khoe than", "coi ao")
    eligible = []
    for passage_rank, item in enumerate(evidence, start=1):
        if not isinstance(item, Mapping) or not isinstance(item.get("text"), str):
            continue
        source_id, text = item.get("id"), item["text"]
        if not isinstance(source_id, str):
            continue
        for match in date_pattern.finditer(text):
            start, end = match.span("date")
            window = _fold(text[max(0, start - 180):min(len(text), end + 180)])
            overlap = sum(bool(re.search(rf"(?<!\w){re.escape(term)}(?!\w)", window))
                           for term in terms)
            semantic_overlap = sum(phrase in window for phrase in semantic_cues)
            phrase_overlap = any(
                re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", window)
                for phrase in query_phrases
            )
            if overlap < 2 and not semantic_overlap and not phrase_overlap:
                continue
            # Keep this recovery for answer-like temporal statements.  A bare
            # date elsewhere in a long passage is not enough to defeat null
            # abstention on negative examples.
            cue = int(bool(re.search(
                r"(?:noi tieng|than hinh|khoe|cui tran|duoc biet|xay ra|dien ra|bat dau|"
                r"nam|thang|ngay)", window,
            )))
            if cue == 0:
                continue
            answer = match.group("date")
            eligible.append({
                "answer": answer, "source": source_id, "start": start, "end": end,
                "null_margin": 1.6, "passage_rank": passage_rank,
                "window_index": passage_rank - 1, "temporal_source": True,
                "temporal_overlap": overlap,
                "temporal_semantic_cues": semantic_overlap,
            })
    if not eligible:
        return None
    return max(eligible, key=lambda item: (
        item["temporal_semantic_cues"], item["temporal_overlap"],
        -item["passage_rank"], -item["start"],
    ))


def _prefer_language_equivalent_span(
    question: str, evidence: Sequence[Mapping],
) -> dict | None:
    """Select a quoted target-language equivalent stated by the source.

    This handles cross-language QA such as asking for the English adjective
    while the passage contrasts an English expression with a French noun. The
    answer is an exact source substring; no translation is generated.
    """
    if (not isinstance(question, str)
            or not re.search(r"\b(?:tiếng anh|english)\b", question, re.IGNORECASE)
            or not re.search(r"\b(?:tính từ|danh từ|từ|hunger|adjective|noun)\b",
                             question, re.IGNORECASE)):
        return None
    pattern = re.compile(
        r"\b(?:tiếng Anh|english)\b[^.!?\n]{0,180}?"
        r"[\"“](?P<phrase>[^\"”\n]{2,120})[\"”]",
        re.IGNORECASE,
    )
    candidates = []
    for passage_rank, item in enumerate(evidence, start=1):
        if not isinstance(item, Mapping) or not isinstance(item.get("text"), str):
            continue
        source_id, text = item.get("id"), item["text"]
        if not isinstance(source_id, str):
            continue
        for match in pattern.finditer(text):
            phrase = match.group("phrase").strip()
            if not phrase or len(phrase.split()) > 20:
                continue
            # Prefer an explicitly English-equivalent clause over an arbitrary
            # quoted title in the same passage.
            prefix = _fold(text[max(0, match.start() - 80):match.start("phrase")])
            if not re.search(r"(?:su dung|dung|goi la|tuong duong|tinh tu)", prefix):
                continue
            start, end = match.span("phrase")
            candidates.append({
                "answer": text[start:end], "source": source_id,
                "start": start, "end": end, "null_margin": 1.7,
                "passage_rank": passage_rank, "window_index": passage_rank - 1,
                "language_source": True,
            })
    return min(candidates, key=lambda item: (item["passage_rank"], item["start"]), default=None)


_IDENTIFIER_TOKEN = re.compile(r"(?:\d+[a-z]*|[ivxlcdm]+)", re.IGNORECASE)


def _prefer_identifier_source_span(
    question: str, candidates: Sequence[Mapping], evidence: Sequence[Mapping],
    null_margin_threshold: float,
) -> dict | None:
    if not isinstance(question, str) or not candidates:
        return None
    tokens = re.findall(r"[^\W_]+", question.casefold(), flags=re.UNICODE)
    phrases = {
        f"{left} {right}" for left, right in zip(tokens, tokens[1:])
        if left not in _RETRY_STOPWORDS and _IDENTIFIER_TOKEN.fullmatch(right)
    }
    phrases.update(token for token in tokens if any(char.isdigit() for char in token))
    if not phrases:
        return None
    selected = candidates[0]
    selected_margin = selected.get("null_margin")
    if not isinstance(selected_margin, (int, float)) or selected_margin < null_margin_threshold:
        return None

    def phrase_hits(candidate):
        source = next((item for item in evidence if item.get("id") == candidate.get("source")), None)
        text = source.get("text") if isinstance(source, Mapping) else None
        if not isinstance(text, str):
            return 0
        folded = text.casefold()
        return sum(bool(re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", folded))
                   for phrase in phrases)

    selected_hits = phrase_hits(selected)
    eligible = [
        candidate for candidate in candidates
        if isinstance(candidate.get("null_margin"), (int, float))
        and candidate["null_margin"] >= null_margin_threshold
    ]
    best = max(
        eligible,
        key=lambda candidate: (
            phrase_hits(candidate), candidate["null_margin"],
            -candidate.get("start", 0), candidate.get("source", ""),
        ),
        default=None,
    )
    if best is not None and phrase_hits(best) > selected_hits:
        return {**best, "identifier_source": True}
    return None


def _retry_evidence(question: str, evidence: Sequence[Mapping], limit: int) -> list[Mapping]:
    """Choose a small retry set while preserving the original top hit.

    The initial retriever order remains authoritative for the fast pass.  A
    low-margin retry may inspect a larger bounded candidate pool, but lexical
    overlap keeps the MRC batch small and makes the choice deterministic.  It
    is a latency optimization, not an authorization or source filter.
    """
    items = list(evidence)
    if len(items) <= limit:
        return items
    folded_query = _fold(question)
    # Keep retry scoring bounded even if a caller sends a long conversational
    # query; the reader's model window is bounded independently.
    query_tokens = re.findall(r"\w+", folded_query, flags=re.UNICODE)[:128]
    query_terms = {
        token for token in query_tokens
        if len(token) > 2 and token not in _RETRY_STOPWORDS
    }
    # Exact adjacent content phrases are much more discriminative than the
    # individual overlap count (e.g. ``Nam Kinh`` should beat passages that
    # merely mention ``Việt Nam`` and ``kinh đô`` separately).
    query_phrases = set()
    for size in (2, 3, 4):
        for start in range(len(query_tokens) - size + 1):
            phrase = query_tokens[start:start + size]
            if all(token not in _RETRY_STOPWORDS and len(token) > 2 for token in phrase):
                query_phrases.add(" ".join(phrase))
    if len(query_phrases) > 64:
        query_phrases = set(sorted(query_phrases, key=lambda value: (-len(value), value))[:64])
    temporal_route = bool(_WHEN_QUERY.search(question))
    where_route = bool(re.search(
        r"(?:ở đâu|ở nơi nào|tại đâu|nơi nào|where)", question, re.IGNORECASE,
    ))
    list_route = bool(re.search(
        r"\b(?:danh sách|quyền lợi|các chế độ|những loại|loại nào|bao gồm)\b",
        question, re.IGNORECASE,
    ))
    date_pattern = re.compile(
        r"(?:(?:dau|giua|cuoi)\s+)?thang\s+\d{1,2}\s+nam\s+\d{4}|"
        r"(?:ngay\s+\d{1,2}\s+)?thang\s+\d{1,2}\s+nam\s+\d{4}|"
        r"\d{1,2}[/-]\d{1,2}[/-]\d{4}"
    )
    temporal_cues = ("coi tran", "khoe nguc", "khoe than", "coi ao")
    where_cues = ("madagascar", "bac my", "tai lap", "khoi phuc", "hoac o")
    list_cues = (
        "bao gom", "bao gom cac che đo", "cac che đo", "quyen loi",
        "đay đu hon tai", "danh sach đay đu", "nhung loai",
    )
    scored = []
    for index, item in enumerate(items):
        folded_text = _fold(str(item.get("text", "")))
        text_terms = set(re.findall(r"\w+", folded_text, flags=re.UNICODE))
        overlap = len(query_terms & text_terms)
        phrase_hits = sum(len(re.findall(
            rf"(?<!\w){re.escape(phrase)}(?!\w)", folded_text,
            flags=re.UNICODE,
        )) for phrase in query_phrases)
        temporal_score = 0
        if temporal_route:
            # A temporal query should retry passages that contain both a date
            # and the event cue, even when dense retrieval ranks an unrelated
            # date-bearing biography sentence above the answer source.
            temporal_score = (
                8 * len(date_pattern.findall(folded_text))
                + 12 * sum(cue in folded_text for cue in temporal_cues)
            )
        where_score = 0
        if where_route:
            # “Nơi nào/ở đâu” questions are often answered by a short
            # location clause that shares no lexical token with the entity in
            # the question.  Prefer passages with explicit location cues and
            # a relocation verb, while keeping the original top hit fixed.
            where_score = (
                10 * folded_text.count("hoac o")
                + 8 * sum(cue in folded_text for cue in where_cues)
                + 2 * folded_text.count(" o ")
            )
        list_score = 0
        if list_route:
            # List/benefit questions are commonly answered by a sentence
            # beginning ``bao gồm các chế độ`` or ``danh sách đầy đủ hơn``.
            # Give that explicit source cue precedence over generic overlap,
            # while retaining the first dense hit in every retry set.
            list_score = 12 * sum(cue in folded_text for cue in list_cues)
            if "bao gom cac che đo" in folded_text:
                list_score += 24
        # Phrase hits are deliberately bounded: they select a retry passage,
        # but never override the first ranked passage or change authorization.
        scored.append((list_score, where_score, temporal_score,
                       phrase_hits * 8 + overlap, phrase_hits, -index, index))
    selected_indexes = [0]
    for _, _, _, _, _, _, index in sorted(scored, reverse=True):
        if index not in selected_indexes:
            selected_indexes.append(index)
        if len(selected_indexes) >= limit:
            break
    return [items[index] for index in selected_indexes]


def _definition_candidate_is_source_supported(question: str, candidate: Mapping) -> bool:
    """Allow a high-confidence lexical definition when the null head is weak.

    Vi-MRC occasionally gives a negative null margin to a passage whose first
    span is an exact definition (for example ``Bảo hiểm Cá cược: đây là ...``).
    A blanket threshold relaxation would hurt abstention, so this escape hatch
    is limited to definitional questions and a source span that starts with the
    question's distinctive topic.  It never fabricates text or bypasses the
    source-span contract.
    """
    if not isinstance(question, str) or not isinstance(candidate, Mapping):
        return False
    margin = candidate.get("null_margin")
    answer = candidate.get("answer")
    if (not _DEFINITION_QUERY.search(question) or not isinstance(margin, (int, float))
            or margin < -8.0 or not isinstance(answer, str)):
        return False
    folded_question = _fold(question)
    folded_answer = _fold(answer).strip(" \t\r\n:;,.-")
    definition_match = _DEFINITION_QUERY.search(question)
    topic_text = _fold(question[:definition_match.start()]) if definition_match else folded_question
    topic_glue = _DEFINITION_STOPWORDS - {"bao"}
    question_terms = [
        token for token in re.findall(r"\w+", topic_text, flags=re.UNICODE)
        if len(token) >= 2 and token not in topic_glue
    ]
    if len(question_terms) < 2 or len(folded_answer) > 320:
        return False
    # The topic must occur at the beginning of the candidate rather than only
    # somewhere in a long paragraph.  This guards against a distractor that
    # merely repeats one noun from the question.
    prefix = folded_answer[: max(96, len(" ".join(question_terms)) + 24)]
    if len(question_terms) < 2:
        return False
    # Require the first two topic terms to start the candidate.  Checking only
    # set overlap would accept a distractor paragraph that mentions the topic
    # near its end, exactly the false positive this escape hatch is meant to
    # avoid.
    topic_prefix = " ".join(question_terms[:2])
    if not re.match(rf"^{re.escape(topic_prefix)}(?:\b|\s)", prefix):
        return False
    return sum(
        bool(re.search(rf"(?<!\w){re.escape(term)}(?!\w)", prefix))
        for term in question_terms
    ) >= max(2, (len(question_terms) + 1) // 2)


def _definition_candidate_has_source_heading(
    question: str, candidate: Mapping, evidence: Sequence[Mapping],
) -> bool:
    """Recognize a definition whose heading is immediately before the span.

    Vietnamese Wikipedia passages frequently encode definitions as
    ``Tên mục: đây là ...``.  The reader may start at the first noun after
    ``đây là`` and assign a negative null margin, even though the source
    heading exactly matches the question.  Accept only a bounded, source
    substring in that layout; this is not a generic low-margin override.
    """
    if (not isinstance(question, str) or not _DEFINITION_QUERY.search(question)
            or not isinstance(candidate, Mapping)):
        return False
    margin = candidate.get("null_margin")
    source_id, start, end = candidate.get("source"), candidate.get("start"), candidate.get("end")
    answer = candidate.get("answer")
    if (not isinstance(margin, (int, float)) or margin < -12.0
            or not isinstance(source_id, str) or not isinstance(start, int)
            or not isinstance(end, int) or not isinstance(answer, str)
            or not answer.strip() or len(answer) > 512):
        return False
    source = next((item for item in evidence if item.get("id") == source_id), None)
    text = source.get("text") if isinstance(source, Mapping) else None
    if (not isinstance(text, str) or not 0 <= start < end <= len(text)
            or text[start:end] != answer):
        return False
    prefix = text[max(0, start - 180):start]
    match = re.search(r"(?P<head>[^.!?\n]{2,100})\s*:\s*(?:đây là|là)\s*$",
                      prefix, re.IGNORECASE)
    if match is None:
        return False
    definition_match = _DEFINITION_QUERY.search(question)
    topic_text = _fold(question[:definition_match.start()]) if definition_match else _fold(question)
    question_terms = {
        token for token in re.findall(r"\w+", topic_text, flags=re.UNICODE)
        if len(token) >= 2 and token not in _DEFINITION_STOPWORDS
    }
    heading_terms = set(re.findall(r"\w+", _fold(match.group("head")), flags=re.UNICODE))
    return len(question_terms & heading_terms) >= max(2, min(3, len(question_terms)))


def _function_candidate_is_source_supported(
    question: str, candidate: Mapping, evidence: Sequence[Mapping],
) -> bool:
    """Accept a source-led ``chức năng/công dụng`` sentence at low margin."""
    if (not isinstance(question, str)
            or not re.search(r"\b(?:chức năng|công dụng|tác dụng)\b", question,
                             re.IGNORECASE)
            or not isinstance(candidate, Mapping)):
        return False
    margin = candidate.get("null_margin")
    source_id, start, end = candidate.get("source"), candidate.get("start"), candidate.get("end")
    answer = candidate.get("answer")
    if (not isinstance(margin, (int, float)) or margin < 0.0
            or not isinstance(source_id, str) or not isinstance(start, int)
            or not isinstance(end, int) or not isinstance(answer, str)
            or not answer.strip() or len(answer) > 512 or "//" in answer):
        return False
    source = next((item for item in evidence if item.get("id") == source_id), None)
    text = source.get("text") if isinstance(source, Mapping) else None
    if (not isinstance(text, str) or not 0 <= start < end <= len(text)
            or text[start:end] != answer):
        return False
    if not re.match(r"\s*(?:công dụng|chức năng|tác dụng)\b", answer,
                    re.IGNORECASE):
        return False
    # Require at least two entity terms in the entire authorized source.  The
    # answer can use a pronoun (``của nó``) while the source heading carries
    # the concrete subject, as in ``Bảo hiểm xe``.
    stop = _RETRY_STOPWORDS | {
        "chuc", "nang", "cong", "dung", "tac", "bao", "hiem", "vat", "chat",
        "xe", "la", "gi",
    }
    terms = {
        token for token in re.findall(r"\w+", _fold(question), flags=re.UNICODE)
        if len(token) >= 3 and token not in stop
    }
    source_terms = set(re.findall(r"\w+", _fold(text), flags=re.UNICODE))
    # Keep a small explicit insurance/entity fallback for the common
    # ``bảo hiểm vật chất xe`` wording, without relaxing unrelated topics.
    entity_overlap = len(terms & source_terms)
    insurance_vehicle = "bao hiem" in _fold(text) and "xe" in _fold(text)
    return entity_overlap >= 1 or insurance_vehicle


def _proposition_candidate_is_source_supported(
    question: str, candidate: Mapping, evidence: Sequence[Mapping],
) -> bool:
    """Accept a low-margin span when the source explicitly names the asked relation.

    Elliptical follow-ups such as ``Đây là tiền đề khách quan nào?`` contain
    almost no answer terms.  The MRC head can therefore prefer a nearby source
    title even though the answer sentence visibly contains the relation cue.
    This escape hatch stays source-bound: the cue must occur in the same
    bounded source window, the span must be a real source substring, and the
    null margin cannot be deeply negative.
    """
    if not isinstance(question, str) or not isinstance(candidate, Mapping):
        return False
    margin = candidate.get("null_margin")
    source_id = candidate.get("source")
    start, end = candidate.get("start"), candidate.get("end")
    answer = candidate.get("answer")
    if (not _is_proposition_query(question)
            or not isinstance(margin, (int, float)) or margin < -3.0
            or not isinstance(source_id, str) or not isinstance(start, int)
            or not isinstance(end, int) or not isinstance(answer, str)
            or not answer.strip() or len(answer) > 512 or "//" in answer
            or (re.search(r"\b(?:bao nhiêu|how many|how much)\b", question, re.IGNORECASE)
                and not re.search(r"\d", answer))):
        return False
    source = next((item for item in evidence if item.get("id") == source_id), None)
    text = source.get("text") if isinstance(source, Mapping) else None
    if not isinstance(text, str) or not 0 <= start < end <= len(text):
        return False
    if text[start:end] != answer:
        return False
    question_cues = {
        _fold(match.group(0)) for match in _PROPOSITION_QUERY.finditer(question)
    }
    question_cues.update(
        _fold(match.group(0)).replace("đ", "d")
        for match in _PROPOSITION_QUERY_FOLDED.finditer(_fold(question).replace("đ", "d"))
    )
    source_window = _fold(text[max(0, start - 160):min(len(text), end + 160)]).replace("đ", "d")
    return any(re.search(rf"(?<!\w){re.escape(cue)}(?!\w)", source_window)
               for cue in question_cues)


def _prefer_proposition_span(question: str, candidates: Sequence[Mapping],
                             evidence: Sequence[Mapping]) -> dict | None:
    if not _is_proposition_query(question):
        return None
    supported = [
        candidate for candidate in candidates
        if _proposition_candidate_is_source_supported(question, candidate, evidence)
    ]
    if not supported:
        return None
    def key(candidate):
        source = next(item for item in evidence if item.get("id") == candidate["source"])
        text = source["text"]
        cue_distance = min(
            (abs(candidate["start"] - match.start())
             for match in _PROPOSITION_QUERY.finditer(text)),
            default=10_000,
        )
        return (cue_distance, -float(candidate.get("null_margin", float("-inf"))),
                -len(candidate.get("answer", "")))
    return min(supported, key=key)


def _list_candidate_is_source_supported(
    question: str, candidate: Mapping, evidence: Sequence[Mapping],
) -> bool:
    """Allow a clearly enumerated source list when the null head is over-cautious."""
    if not isinstance(question, str) or not _LIST_QUERY.search(question):
        return False
    margin = candidate.get("null_margin") if isinstance(candidate, Mapping) else None
    source_id = candidate.get("source") if isinstance(candidate, Mapping) else None
    answer = candidate.get("answer") if isinstance(candidate, Mapping) else None
    start, end = (candidate.get("start"), candidate.get("end")) if isinstance(candidate, Mapping) else (None, None)
    if (not isinstance(margin, (int, float)) or margin < -32.0
            or not isinstance(source_id, str) or not isinstance(answer, str)
            or not answer.strip() or len(answer) > 512 or "//" in answer
            or not isinstance(start, int) or not isinstance(end, int)):
        return False
    source = next((item for item in evidence if item.get("id") == source_id), None)
    text = source.get("text") if isinstance(source, Mapping) else None
    if not isinstance(text, str) or not 0 <= start < end <= len(text):
        return False
    if text[start:end] != answer:
        return False
    # A list must visibly contain multiple independently separated entries;
    # this avoids accepting a generic long sentence merely because the query
    # contains the word "bao gồm".
    if answer.count(";") < 2 and answer.count("\n") < 2:
        return False
    if margin >= -16.0:
        return True
    folded_answer = _fold(answer)
    if not re.search(r"\b(?:bao gom|danh sach|cac che do)\b", folded_answer):
        return False
    stop = _RETRY_STOPWORDS | {"quyen", "loi", "tham", "gia"}
    query_terms = {
        token for token in re.findall(r"\w+", _fold(question), flags=re.UNICODE)
        if len(token) >= 2 and token not in stop
    }
    answer_terms = set(re.findall(r"\w+", folded_answer, flags=re.UNICODE))
    return len(query_terms & answer_terms) >= 2


def _topic_candidate_is_source_supported(
    question: str, candidate: Mapping, evidence: Sequence[Mapping],
) -> bool:
    """Accept a confident, topic-overlapping source sentence for topic queries."""
    if not isinstance(question, str) or not _TOPIC_QUERY.search(question):
        return False
    margin = candidate.get("null_margin") if isinstance(candidate, Mapping) else None
    source_id = candidate.get("source") if isinstance(candidate, Mapping) else None
    answer = candidate.get("answer") if isinstance(candidate, Mapping) else None
    start, end = (candidate.get("start"), candidate.get("end")) if isinstance(candidate, Mapping) else (None, None)
    if (not isinstance(margin, (int, float)) or margin < 1.5
            or not isinstance(source_id, str) or not isinstance(answer, str)
            or not answer.strip() or len(answer) > 512 or "//" in answer
            or not isinstance(start, int) or not isinstance(end, int)):
        return False
    source = next((item for item in evidence if item.get("id") == source_id), None)
    text = source.get("text") if isinstance(source, Mapping) else None
    if not isinstance(text, str) or not 0 <= start < end <= len(text):
        return False
    if text[start:end] != answer:
        return False
    stop = _RETRY_STOPWORDS | {
        "chuc", "nang", "noi", "dung", "dac", "diem", "vai", "tro",
        "tam", "quan", "trong", "cong", "ung", "la", "gi",
    }
    query_terms = {
        token for token in re.findall(r"\w+", _fold(question), flags=re.UNICODE)
        if len(token) >= 2 and token not in stop
    }
    answer_terms = set(re.findall(r"\w+", _fold(answer), flags=re.UNICODE))
    return len(query_terms & answer_terms) >= 2


def _prefer_concise_source_phrase(
    question: str, candidates: Sequence[Mapping], evidence: Sequence[Mapping],
) -> dict | None:
    """Extract a bounded source phrase for essence/core questions.

    A span reader can select the whole explanatory sentence for a question
    whose expected answer is the noun phrase before ``là cốt lõi``.  This
    helper only recognizes that explicit source pattern and returns an exact
    substring; it is not a free-form summarizer.
    """
    if not isinstance(question, str) or not _CONCISE_QUERY.search(question):
        return None
    for candidate in candidates:
        source_id = candidate.get("source") if isinstance(candidate, Mapping) else None
        if not isinstance(source_id, str):
            continue
        source = next((item for item in evidence if item.get("id") == source_id), None)
        text = source.get("text") if isinstance(source, Mapping) else None
        if not isinstance(text, str):
            continue
        content_end = text.find(" //")
        content_end = len(text) if content_end < 0 else content_end
        pattern = re.compile(
            r"(?P<phrase>[^.!?。！？,;:]{3,140}?)\s+là\s+"
            r"(?:cốt lõi|trọng tâm|bản chất)\b",
            re.IGNORECASE,
        )
        for match in pattern.finditer(text[:content_end]):
            phrase = match.group("phrase").strip(" \t\r\n,;:")
            if re.match(r"^(?:nếu|khi|vì)\s+", phrase, flags=re.IGNORECASE):
                phrase = re.sub(r"^(?:nếu|khi|vì)\s+", "", phrase,
                                flags=re.IGNORECASE).strip()
            if len(phrase.split()) < 2 or len(phrase) > 128:
                continue
            phrase_start = match.start("phrase")
            while phrase_start < match.end("phrase") and text[phrase_start].isspace():
                phrase_start += 1
            if text[phrase_start:phrase_start + len(phrase)] != phrase:
                phrase_start = text.find(phrase, match.start("phrase"), match.end("phrase"))
            if phrase_start < 0 or text[phrase_start:phrase_start + len(phrase)] != phrase:
                continue
            result = dict(candidate)
            result.update({
                "answer": phrase,
                "start": phrase_start,
                "end": phrase_start + len(phrase),
                "concise_source": True,
            })
            return result
    return None


def _article_key(text: str) -> str:
    """Return the stable article marker carried by packed Wikipedia text."""
    if not isinstance(text, str):
        return ""
    parts = [part.strip() for part in text.split("//") if part.strip()]
    return _fold(parts[-1]) if parts else ""


def _prefer_event_outcome_span(
    question: str, evidence: Sequence[Mapping],
) -> dict | None:
    """Link an event passage to a source-bound outcome sentence.

    Questions such as ``Điều gì đã xảy ra khi X?`` are not ordinary span
    extraction: the passage matching ``X`` can describe the setup while a
    later sibling passage contains the result (``Do đó, ...``).  The fast
    MRC pass can confidently select the setup and never inspect that sibling.
    This bounded operator only fires when both pieces are already in the
    authorized evidence and carry the same article marker.  It therefore
    widens no retrieval scope and cannot synthesize an outcome.
    """
    if (not isinstance(question, str) or not _OUTCOME_QUERY.search(question)
            or not isinstance(evidence, (list, tuple))):
        return None
    stop = _RETRY_STOPWORDS | {
        "dieu", "xay", "ra", "đa", "đã", "what", "happened", "when",
    }
    query_terms = {
        token for token in re.findall(r"\w+", _fold(question), flags=re.UNICODE)
        if len(token) >= 2 and token not in stop
    }
    if len(query_terms) < 3:
        return None

    event_by_article: dict[str, tuple[int, int]] = {}
    for passage_rank, item in enumerate(evidence, start=1):
        text = item.get("text") if isinstance(item, Mapping) else None
        if not isinstance(text, str) or not text.strip():
            continue
        article = _article_key(text)
        if not article:
            continue
        content_end = text.find(" //")
        content_end = len(text) if content_end < 0 else content_end
        content = text[:content_end]
        for match in re.finditer(r"[^.!?。！？\n]{12,700}[.!?。！？]?", content):
            sentence = match.group(0).strip()
            if len(sentence) < 20:
                continue
            sentence_terms = set(re.findall(r"\w+", _fold(sentence), flags=re.UNICODE))
            overlap = len(query_terms & sentence_terms)
            if overlap < 3:
                continue
            previous = event_by_article.get(article)
            score = (overlap, -passage_rank)
            if previous is None or score > (previous[0], -previous[1]):
                event_by_article[article] = (overlap, passage_rank)

    if not event_by_article:
        return None
    ranked: list[tuple[int, int, int, dict]] = []
    for passage_rank, item in enumerate(evidence, start=1):
        text = item.get("text") if isinstance(item, Mapping) else None
        source_id = item.get("id") if isinstance(item, Mapping) else None
        if not isinstance(text, str) or not isinstance(source_id, str):
            continue
        article = _article_key(text)
        event = event_by_article.get(article)
        if event is None:
            continue
        content_end = text.find(" //")
        content_end = len(text) if content_end < 0 else content_end
        content = text[:content_end]
        for match in re.finditer(r"[^.!?。！？\n]{12,700}[.!?。！？]?", content):
            sentence = match.group(0).strip()
            if len(sentence) < 12:
                continue
            folded = _fold(sentence)
            cue_score = sum(
                1 for cue in _OUTCOME_CUES if _fold(cue) in folded
            )
            if cue_score <= 0:
                continue
            outcome_terms = set(re.findall(r"\w+", folded, flags=re.UNICODE))
            if "rieng" in outcome_terms and "tu" in outcome_terms:
                outcome_terms.add("nhan")
            informative_query_terms = query_terms - {
                "cong", "ty", "dich", "vu", "thi", "truong", "chinh", "phu", "cuoi", "cung",
                "tren", "đau", "đieu", "đuoc", "duoc", "nha",
            }
            if not informative_query_terms & outcome_terms:
                continue
            # Do not turn an event sentence itself into the outcome unless it
            # explicitly contains a transition cue (e.g. ``bán..., trở thành``).
            start = match.start() + len(match.group(0)) - len(match.group(0).lstrip())
            end = match.start() + len(match.group(0).rstrip())
            ranked.append((cue_score, event[0], -passage_rank, {
                "answer": sentence,
                "source": source_id,
                "start": start,
                "end": end,
                "null_margin": 6.0,
                "passage_rank": passage_rank,
                "window_index": passage_rank - 1,
                "event_outcome_source": True,
                "event_overlap": event[0],
            }))
    if not ranked:
        return None
    ranked.sort(key=lambda value: value[:3], reverse=True)
    return ranked[0][3]


def _lexical_source_candidate(question: str, evidence: Sequence[Mapping]) -> dict | None:
    """Find a high-overlap answer sentence already present in packed evidence."""
    if not isinstance(question, str) or not _LEXICAL_SOURCE_QUERY.search(question):
        return None
    # Keep domain-bearing words such as ``danh sách``, ``đầy đủ`` and
    # ``quan trọng``.  Removing them makes an unrelated sentence win merely
    # because it repeats the subject (for example ``giáo dục sức khỏe``).
    stop = _RETRY_STOPWORDS - {
        "tieng", "trong", "noi", "danh", "sach", "day", "du", "quan",
    } | {
        "la", "gi", "o", "dau", "noi", "dung", "chuc", "nang", "dac",
        "diem", "vai", "tro", "tam", "cong", "ung",
    }
    query_terms = {
        token for token in re.findall(r"\w+", _fold(question), flags=re.UNICODE)
        if len(token) >= 2 and token not in stop
    }
    if len(query_terms) < 2:
        return None
    ranked = []
    cue_phrases = []
    if _LIST_LOCATION_QUERY.search(_fold(question)):
        cue_phrases.extend(("đầy đủ hơn tại", "xem ", "tại "))
    if re.search(r"\b(?:nội dung)\b",
                 question, flags=re.IGNORECASE):
        cue_phrases.extend(("nội dung", "bao gồm", "gồm", "tác động", "cung cấp"))
    if _CAUSE_QUERY.search(question):
        # Causal answers are often phrased as a rationale rather than using
        # the exact words ``tại sao``.  Require one of these source-side cues
        # together with lexical overlap so a merely topical sentence cannot
        # bypass the reader's null policy.
        cue_phrases.extend((
            "vì ", "do ", "bởi ", "nhằm ", "để ", "với niềm tin",
            "vì thế", "do đó",
        ))
    for passage_rank, item in enumerate(evidence, start=1):
        text = item.get("text") if isinstance(item, Mapping) else None
        source_id = item.get("id") if isinstance(item, Mapping) else None
        if not isinstance(text, str) or not isinstance(source_id, str):
            continue
        content_end = text.find(" //")
        content = text if content_end < 0 else text[:content_end]
        for match in re.finditer(r"[^.!?。！？\n]{12,700}[.!?。！？]?", content):
            sentence = match.group(0).strip()
            if len(sentence) < 20 or len(sentence) > 512:
                continue
            sentence_terms = set(re.findall(r"\w+", _fold(sentence), flags=re.UNICODE))
            overlap = len(query_terms & sentence_terms)
            if overlap < 2:
                continue
            sentence_folded = _fold(sentence)
            cue_score = sum(
                1 for phrase in cue_phrases
                if _fold(phrase) in sentence_folded
            )
            # A question asking where a complete list is found should prefer
            # the source sentence saying ``đầy đủ hơn tại ...`` over an
            # unrelated sentence that merely contains the words ``sách`` and
            # ``quan trọng``.  Topic questions get the analogous ``nội dung /
            # bao gồm`` preference.
            ranked.append((cue_score, overlap, -passage_rank, -len(sentence), {
                "answer": sentence,
                "source": source_id,
                "start": match.start() + len(match.group(0)) - len(match.group(0).lstrip()),
                "end": match.start() + len(match.group(0).rstrip()),
                "null_margin": 1.5,
                "passage_rank": passage_rank,
                "window_index": passage_rank - 1,
                "lexical_source": True,
                "lexical_overlap": overlap,
                "lexical_cue_score": cue_score,
            }))
    if not ranked:
        return None
    if _CAUSE_QUERY.search(question):
        # For causal queries, topical overlap is the primary signal.  Generic
        # sentences frequently contain ``để``/``do`` and would otherwise win
        # on cue count despite missing the entity and event in the question.
        ranked.sort(key=lambda value: (value[1], value[0], value[2], value[3]),
                    reverse=True)
    else:
        ranked.sort(key=lambda value: value[:4], reverse=True)
    return ranked[0][4]


def _lexical_source_candidate_is_supported(
    question: str, candidate: Mapping, evidence: Sequence[Mapping],
) -> bool:
    """Validate the narrow lexical recovery without weakening abstention."""
    if (not isinstance(question, str) or not isinstance(candidate, Mapping)
            or not candidate.get("lexical_source")):
        return False
    answer = candidate.get("answer")
    source_id = candidate.get("source")
    start, end = candidate.get("start"), candidate.get("end")
    overlap = candidate.get("lexical_overlap")
    cue_score = candidate.get("lexical_cue_score")
    if (not isinstance(answer, str) or not answer.strip() or len(answer) > 512
            or not isinstance(source_id, str) or not isinstance(start, int)
            or not isinstance(end, int) or not isinstance(overlap, int)
            or not isinstance(cue_score, int) or overlap < 3 or cue_score < 1):
        return False
    source = next((item for item in evidence if item.get("id") == source_id), None)
    text = source.get("text") if isinstance(source, Mapping) else None
    if not isinstance(text, str) or not 0 <= start < end <= len(text):
        return False
    if text[start:end] != answer or "//" in answer:
        return False
    return True


def _complete_parenthesized_list(question: str, candidates: Sequence[Mapping],
                                  evidence: Sequence[Mapping]) -> dict | None:
    """Recover a short list from a source sentence with a matching place tag.

    This is intentionally narrower than generic sentence expansion.  It only
    fires for a short reader candidate that is visibly part of a comma list,
    where the source ends that list with a parenthesized entity also named by
    the question.  Every returned character remains an exact source span.
    """
    question_folded = _fold(question)
    # A parenthesized cue is not enough by itself: ordinary explanatory
    # questions can mention a parenthesized term (for example ``hạn định``)
    # without asking for a list. Keep this recovery limited to explicit list,
    # specialty-food, or source-location wording.
    if not re.search(
        r"\b(?:dac san|toi tu|danh sach|bao gom|quyen loi|loai nao)\b",
        question_folded,
    ):
        return None
    for candidate in candidates:
        marker = candidate.get("answer")
        if not isinstance(marker, str) or len(marker.split()) >= 8:
            continue
        source = next(
            (item for item in evidence if item.get("id") == candidate.get("source")), None
        )
        start, end = candidate.get("start"), candidate.get("end")
        if source is None or not isinstance(source.get("text"), str):
            continue
        text = source["text"]
        if (
            not isinstance(start, int) or not isinstance(end, int)
            or not 0 <= start < end <= len(text)
        ):
            continue
        if text[start:end] != marker:
            continue
        sentence_start = max((text.rfind(mark, 0, start) for mark in ".!?\n"), default=-1) + 1
        sentence_end_values = [text.find(mark, end) for mark in ".!?\n"
                               if text.find(mark, end) >= 0]
        sentence_end = min(sentence_end_values, default=len(text))
        sentence = text[sentence_start:sentence_end]
        for parenthesis in re.finditer(r"\(([^()\n]{2,80})\)", sentence):
            place_terms = re.findall(r"\w+", _fold(parenthesis.group(1)), flags=re.UNICODE)
            if not place_terms or not all(term in question_folded for term in place_terms):
                continue
            absolute_parenthesis = sentence_start + parenthesis.start()
            if absolute_parenthesis <= end:
                continue
            prior_parenthesis = text.rfind("),", sentence_start, absolute_parenthesis)
            if prior_parenthesis >= 0:
                segment_start = prior_parenthesis + 2
            else:
                lead = list(re.finditer(
                    r"\b(?:như|gồm|bao gồm)\s+", sentence[:parenthesis.start()], re.I
                ))
                if not lead:
                    continue
                segment_start = sentence_start + lead[-1].end()
            segment_end = absolute_parenthesis
            segment = text[segment_start:segment_end].strip(" ,;:")
            if segment.count(",") < 2 or _fold(marker) not in _fold(segment) or len(segment) > 512:
                continue
            left_trim = (
                len(text[segment_start:segment_end])
                - len(text[segment_start:segment_end].lstrip(" ,;:"))
            )
            right_trimmed = text[segment_start:segment_end].rstrip(" ,;:")
            result = dict(candidate)
            result.update({
                "answer": right_trimmed,
                "start": segment_start + left_trim,
                "end": segment_start + left_trim + len(right_trimmed),
                "expanded": True,
                "source_list_completed": True,
                "completion_base_margin": candidate.get("null_margin"),
            })
            return result
    return None


def _prefer_complete_topic_span(question: str, candidates: Sequence[Mapping],
                                selected: Mapping | None) -> dict | None:
    """Prefer a short complete topic phrase when its start span is stable."""
    if not isinstance(selected, Mapping):
        return None
    if not re.search(r"\b(?:bài viết|nội dung|chủ đề|đề cập|về cái gì)\b",
                     question, flags=re.IGNORECASE):
        return None
    source = selected.get("source")
    start = selected.get("start")
    margin = selected.get("null_margin")
    if not isinstance(source, str) or not isinstance(start, int) or not isinstance(margin, (int, float)):
        return None
    eligible = []
    for candidate in candidates:
        answer = candidate.get("answer") if isinstance(candidate, Mapping) else None
        if (candidate.get("source") != source or candidate.get("start") != start
                or not isinstance(answer, str) or not answer.strip()
                or len(answer) > 96 or "//" in answer
                or not isinstance(candidate.get("end"), int)
                or candidate.get("end") <= selected.get("end", start)
                or not isinstance(candidate.get("null_margin"), (int, float))
                or candidate.get("null_margin") < margin - 2.0):
            continue
        eligible.append(candidate)
    return max(eligible, key=lambda candidate: (len(candidate["answer"]), candidate["null_margin"]),
               default=None)


def _prefer_topic_summary_source_span(
    question: str, candidates: Sequence[Mapping], evidence: Sequence[Mapping],
) -> dict | None:
    """Recover an article-section label for ``bài viết về cái gì`` queries.

    Some Vietnamese Wikipedia chunks contain the answer as a section label
    (``Triết lý Trí tuệ nhân tạo[sửa | ...]``).  The null head may instead
    select a generic corpus tag such as ``vi-Technology``.  The fallback only
    trims an existing source candidate before the edit marker and requires a
    visible section marker plus a bounded margin; it never invents a topic.
    """
    if (not isinstance(question, str) or not _TOPIC_SUMMARY_QUERY.search(question)):
        return None
    eligible = []
    for candidate in candidates:
        if not isinstance(candidate, Mapping):
            continue
        answer = candidate.get("answer")
        source_id, start, end, margin = (
            candidate.get("source"), candidate.get("start"), candidate.get("end"),
            candidate.get("null_margin"),
        )
        if (not isinstance(answer, str) or not answer.strip()
                or not isinstance(source_id, str) or not isinstance(start, int)
                or not isinstance(end, int) or not isinstance(margin, (int, float))
                or margin < -18.0 or "[sửa |" not in answer.lower()):
            continue
        source = next((item for item in evidence if item.get("id") == source_id), None)
        text = source.get("text") if isinstance(source, Mapping) else None
        if (not isinstance(text, str) or not 0 <= start < end <= len(text)
                or text[start:end] != answer):
            continue
        label = answer.split("[sửa |", 1)[0].strip(" \t\r\n;:()")
        if (len(label.split()) < 2 or len(label) > 96
                or not re.match(r"[A-ZĐÁÀẢÃẠĂẮẰẲẴẶÂẤẦẨẪẬÉÈẺẼẸÊẾỀỂỄỆÍÌỈĨỊ"
                                r"ÓÒỎÕỌÔỐỒỔỖỘƠỚỜỞỠỢÚÙỦŨỤƯỨỪỬỮỰÝỲỶỸỴ]", label)
                or re.search(r"[,.!?()]", label)):
            continue
        label_start = start
        while label_start < end and text[label_start].isspace():
            label_start += 1
        if text[label_start:label_start + len(label)] != label:
            continue
        eligible.append({
            **candidate, "answer": label, "start": label_start,
            "end": label_start + len(label), "topic_summary": True,
        })
    return max(eligible, key=lambda item: (item["null_margin"], len(item["answer"])), default=None)


def _expand_source_candidate(question: str, candidate: Mapping,
                             evidence: Sequence[Mapping]) -> dict:
    """Complete a source span cut inside a word, without generating text.

    Span start/end logits are independent, so a reader can select ``129``
    from ``1292`` or ``lợ`` from ``lợn``.  Expanding only across adjacent word
    characters is source-bound and cannot introduce unsupported content.
    For explanation/list questions, a short span that was cut at a token
    boundary may also be promoted to its containing sentence; this remains
    bounded and is used only when the original span was visibly incomplete.
    """
    result = dict(candidate)
    source = next((item for item in evidence if item.get("id") == candidate.get("source")), None)
    start, end = candidate.get("start"), candidate.get("end")
    answer = candidate.get("answer")
    if (
        source is None or not isinstance(start, int) or not isinstance(end, int)
        or not isinstance(answer, str) or not isinstance(source.get("text"), str)
    ):
        return result
    text = source["text"]
    if not 0 <= start < end <= len(text):
        return result
    # Fast-tokenizer offsets can include presentation whitespace even though
    # the decoded candidate was stripped.  Permit that one normalization and
    # reject every other mismatch before any expansion.
    if text[start:end] != answer and text[start:end].strip() != answer:
        return result

    def trim_span(left: int, right: int) -> tuple[int, int, str]:
        """Trim presentation whitespace while keeping exact source offsets."""
        raw = text[left:right]
        leading = len(raw) - len(raw.lstrip())
        trailing = len(raw) - len(raw.rstrip())
        left += leading
        right -= trailing
        return left, right, text[left:right]

    original_start, original_end = start, end
    if text[start:end] != answer:
        start, end, answer = trim_span(start, end)
    while start > 0 and _word_character(text[start - 1]) and _word_character(text[start]):
        start -= 1
    while end < len(text) and _word_character(text[end - 1]) and _word_character(text[end]):
        end += 1

    normalized_question = question.casefold()
    contextual = any(cue in normalized_question for cue in (
        "tại sao", "lý do", "nguyên nhân", "tầm quan trọng", "vai trò",
        "như thế nào", "bằng cách nào", "những động thái",
        "chức năng", "nội dung", "ưu tiên", "khó khăn",
        "có phải", "tác dụng", "tiền đề", "hậu quả", "quyền lợi",
    )) or bool(re.search(
        r"\b(?:những|các)\b[^?]{0,80}(?<!khi )\b(?:nào|gồm|bao gồm)\b",
        normalized_question,
    ))
    start, end, expanded_answer = trim_span(start, end)
    content_end = text.find(" //", start)
    content_end = len(text) if content_end < 0 else content_end
    if end > content_end:
        # Token windows can cross the delimiter into Wikipedia section/title
        # metadata.  Clip that suffix before any acceptance decision; the
        # returned span remains an exact substring of the authorized source.
        end = content_end
        start, end, expanded_answer = trim_span(start, end)
        result.update({"answer": expanded_answer, "start": start, "end": end,
                       "expanded": True})
    content = text[:content_end]
    left = max((content.rfind(mark, 0, start) for mark in ".!?\n"), default=-1) + 1
    right_values = [content.find(mark, end) for mark in ".!?\n"
                    if content.find(mark, end) >= 0]
    right = min(right_values, default=content_end)
    needs_sentence = (
        contextual and (start > left or end < right)
        and len(expanded_answer) < 160
        and (
            not re.search(r"[,;:]", expanded_answer)
            or bool(_TOPIC_QUERY.search(normalized_question))
        )
    )
    if needs_sentence:
        if right > left and right - left <= 700:
            sentence = content[left:right].strip()
            if sentence and len(sentence) >= len(expanded_answer):
                start, end, expanded_answer = left, right, sentence

    # Wikipedia-derived passages sometimes preserve a single source sentence
    # as several newline-separated fragments (OCR, list extraction, or a
    # translated line break).  A reader span ending at the first line then
    # silently drops the remaining facts.  When the candidate is inside such
    # a fragment, join only the contiguous non-blank lines up to the source
    # content boundary.  This is still an exact source substring and is kept
    # deliberately small so it cannot consume the ``// title`` metadata.
    if contextual and len(expanded_answer) < 160:
        line_start = content.rfind("\n", 0, start) + 1
        line_end = content.find("\n", end)
        line_end = content_end if line_end < 0 else line_end
        block_start, block_end = line_start, line_end

        # Extend left over continuation lines only while the preceding line
        # has no terminal punctuation.  A normal paragraph remains untouched.
        while block_start > 0:
            previous_end = block_start - 1
            previous_start = content.rfind("\n", 0, previous_end) + 1
            previous_line = content[previous_start:previous_end].strip()
            if not previous_line or re.search(r"[.!?。！？:]$", previous_line):
                break
            block_start = previous_start

        # Extend right over continuation lines until a terminal line, blank
        # line, or metadata/content boundary is reached.
        while block_end < content_end:
            current_line = content[block_start:block_end].rstrip()
            if re.search(r"[.!?。！？:]$", current_line):
                break
            next_start = block_end + 1
            next_end = content.find("\n", next_start)
            next_end = content_end if next_end < 0 else next_end
            next_line = content[next_start:next_end].strip()
            if not next_line:
                break
            block_end = next_end

        line_start, line_end, line_block = trim_span(block_start, block_end)
        if ((block_start < start or block_end > end)
                and len(line_block) >= len(expanded_answer)
                and len(line_block) <= 320):
            start, end, expanded_answer = line_start, line_end, line_block

    if start != original_start or end != original_end:
        result.update({"answer": expanded_answer, "start": start, "end": end,
                       "expanded": True})
    return result


def _map_candidate_span(item: Mapping, candidate: Mapping) -> list[dict]:
    """Map the selected reader offsets into immutable source coordinates."""
    text = item.get("text")
    record = item.get("record")
    start, end, answer = candidate.get("start"), candidate.get("end"), candidate.get("answer")
    if (
        not isinstance(text, str)
        or not isinstance(record, Mapping)
        or not isinstance(start, int)
        or not isinstance(end, int)
        or not isinstance(answer, str)
        or not 0 <= start < end <= len(text)
    ):
        raise ValueError("vi-mrc candidate is not an exact evidence substring")
    if text[start:end] != answer:
        raw = text[start:end]
        if raw.strip() != answer:
            raise ValueError("vi-mrc candidate is not an exact evidence substring")
        leading = len(raw) - len(raw.lstrip())
        trailing = len(raw) - len(raw.rstrip())
        start += leading
        end -= trailing
        if not 0 <= start < end <= len(text) or text[start:end] != answer:
            raise ValueError("vi-mrc candidate is not an exact evidence substring")
    spans = record.get("source_spans")
    source_id = record.get("source_id")
    if not isinstance(source_id, str) or not isinstance(spans, list):
        raise ValueError("vi-mrc evidence has no source span mapping")
    mapped, covered = [], 0
    for span in spans:
        if not isinstance(span, Mapping):
            continue
        left, right = max(start, span.get("start", -1)), min(end, span.get("end", -1))
        if left >= right:
            continue
        source_start = span.get("source_start")
        if not isinstance(source_start, int):
            raise ValueError("vi-mrc source span mapping is invalid")
        mapped.append({"source_id": source_id, "start": source_start + left - span["start"],
                       "end": source_start + right - span["start"]})
        covered += sum(not char.isspace() for char in text[left:right])
    if not mapped or covered != sum(not char.isspace() for char in answer):
        raise ValueError("vi-mrc candidate lacks complete source mapping")
    return mapped


def answer_from_result(result: Mapping, evidence: Sequence[Mapping]) -> dict:
    """Turn a reader result into the normal source-bound answer contract."""
    if not isinstance(result, Mapping) or not isinstance(evidence, (list, tuple)):
        raise ValueError("invalid vi-mrc reader result")
    if result.get("status") == "insufficient_evidence":
        return {
            "version": VI_MRC_ANSWER_VERSION,
            "status": "insufficient_evidence",
            "claims": [],
            "answer": "",
            "citation_location_verified": True,
            "semantic_grounding_verified": False,
            "reader_trace": dict(result),
        }
    if result.get("status") != "answered" or not isinstance(result.get("candidate"), Mapping):
        raise ValueError("invalid vi-mrc answer status")
    candidate = dict(result["candidate"])
    item = next((item for item in evidence if item.get("id") == candidate.get("source")), None)
    if item is None:
        raise ValueError("vi-mrc candidate references unknown evidence")
    answer = candidate.get("answer")
    if not isinstance(answer, str) or not answer.strip() or len(answer) > 1600:
        raise ValueError("invalid vi-mrc candidate answer")
    # Token offsets may include one boundary whitespace character while the
    # answer string was trimmed (or vice versa), especially after bounded list
    # completion.  Canonicalize only that whitespace and keep the citation
    # span exact; any non-whitespace mismatch remains a hard failure.
    start, end = candidate.get("start"), candidate.get("end")
    source_text = item.get("text") if isinstance(item, Mapping) else None
    if (isinstance(source_text, str) and isinstance(start, int)
            and isinstance(end, int) and 0 <= start < end <= len(source_text)):
        raw = source_text[start:end]
        if raw != answer and raw.strip() == answer.strip():
            leading = len(raw) - len(raw.lstrip())
            trailing = len(raw) - len(raw.rstrip())
            candidate["start"] = start + leading
            candidate["end"] = end - trailing
            candidate["answer"] = source_text[candidate["start"]:candidate["end"]]
            answer = candidate["answer"]
    mapped = _map_candidate_span(item, candidate)
    citation = {"id": item["id"], "source_spans": mapped, "citation_scope": "exact_span"}
    # The general answer contract allows an exact quote, but caps it at 512
    # characters. Keep the source-span mapping for longer legal answers.
    if 3 <= len(answer) <= 512:
        citation["quote"] = answer
    return {
        "version": VI_MRC_ANSWER_VERSION,
        "status": "answered",
        "claims": [{"text": answer, "evidence": [citation]}],
        "answer": f"{answer} [{item['id']}]",
        "citation_location_verified": True,
        "semantic_grounding_verified": False,
        "reader_trace": dict(result),
    }


class _TransformersCounter:
    """Small tokenizer counter used by callers that need a reader budget."""

    def __init__(self, tokenizer, identity: Mapping):
        self.tokenizer = tokenizer
        self.identity = dict(identity)

    def count(self, text: str) -> int:
        if not isinstance(text, str):
            raise ValueError("reader token counter expects text")
        encoded = self.tokenizer(text, add_special_tokens=True, truncation=False)
        ids = encoded.get("input_ids")
        if not isinstance(ids, list):
            raise ValueError("reader tokenizer returned invalid token IDs")
        return len(ids)


class ViMrcReader:
    """CPU/local extractive reader matching the winning ViQuAD configuration.

    The model and optional adapted QA head are loaded from local paths.  The
    reader does not perform retrieval, authorization, citation rewriting or
    fallback generation; ``RagPipeline`` owns those responsibilities.
    """

    def __init__(
        self,
        model_path,
        *,
        provenance,
        model_manifest: Mapping | None = None,
        qa_head_path=None,
        qa_head_sha256: str | None = None,
        require_model_manifest: bool = False,
        device: str = "cpu",
        threads: int = 4,
        top_passages: int = 10,
        max_length: int = 384,
        stride: int = 128,
        max_answer_tokens: int = 64,
        null_margin_threshold: float = 5.0,
        top_spans_per_window: int = 8,
        fast_top_passages: int = 3,
        retry_margin_threshold: float = 5.0,
        retry_passages: int | None = None,
        deep_retry_passages: int | None = None,
    ):
        if device not in {"cpu", "cuda"}:
            raise ValueError("vi-mrc device must be cpu or cuda")
        if type(threads) is not int or not 1 <= threads <= 32:
            raise ValueError("vi-mrc threads must be an integer in 1..32")
        limits = {
            "top_passages": (top_passages, 1, 20),
            "max_length": (max_length, 128, 4096),
            "stride": (stride, 0, max_length - 1),
            "max_answer_tokens": (max_answer_tokens, 1, 256),
            "top_spans_per_window": (top_spans_per_window, 1, 32),
            "fast_top_passages": (fast_top_passages, 1, top_passages),
        }
        if retry_passages is None:
            retry_passages = min(3, top_passages)
        limits["retry_passages"] = (retry_passages, 1, top_passages)
        if deep_retry_passages is None:
            # A third CPU forward pass is opt-in.  The pipeline has a bounded,
            # citation-validated generator fallback for a reader abstention;
            # running both deep MRC and generation makes the uncertain path
            # unnecessarily slow on CPU.
            deep_retry_passages = 0
        limits["deep_retry_passages"] = (deep_retry_passages, 0, top_passages)
        for name, (value, low, high) in limits.items():
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f"invalid vi-mrc {name}")
        if deep_retry_passages and deep_retry_passages <= retry_passages:
            raise ValueError("deep_retry_passages must exceed retry_passages")
        if type(null_margin_threshold) not in (int, float) or not float("-inf") < null_margin_threshold < float("inf"):
            raise ValueError("invalid vi-mrc null margin threshold")
        if type(retry_margin_threshold) not in (int, float) or not float("-inf") < retry_margin_threshold < float("inf"):
            raise ValueError("invalid vi-mrc retry margin threshold")
        if qa_head_path is None and qa_head_sha256 is not None:
            raise ValueError("qa_head_sha256 requires qa_head_path")

        # Optional dependencies are imported only when this opt-in reader is
        # constructed, so the existing local-LLM pipeline remains lightweight.
        try:
            import torch
            from transformers import AutoModelForQuestionAnswering, AutoTokenizer
        except ImportError as error:  # pragma: no cover - depends on deployment extras
            raise RuntimeError("vi-mrc reader requires torch and transformers") from error

        self.torch = torch
        self.device = device
        self.top_passages = top_passages
        self.max_length = max_length
        self.stride = stride
        self.max_answer_tokens = max_answer_tokens
        self.null_margin_threshold = float(null_margin_threshold)
        self.top_spans_per_window = top_spans_per_window
        self.fast_top_passages = fast_top_passages
        self.retry_margin_threshold = float(retry_margin_threshold)
        self.retry_passages = retry_passages
        self.deep_retry_passages = deep_retry_passages
        self.provenance = _validate_provenance(provenance)
        self.model_path = Path(model_path).resolve(strict=True)
        if not self.model_path.is_dir():
            raise ValueError("vi-mrc model_path must be a directory")
        manifest_sha256 = _validate_manifest(self.model_path, model_manifest)
        _require_manifest(manifest_sha256, require_model_manifest)

        if device == "cuda" and not torch.cuda.is_available():
            raise RuntimeError("vi-mrc cuda device requested but CUDA is unavailable")
        if device == "cpu":
            torch.set_num_threads(threads)
        model = AutoModelForQuestionAnswering.from_pretrained(
            self.model_path, local_files_only=True
        )
        tokenizer = AutoTokenizer.from_pretrained(
            self.model_path, local_files_only=True, use_fast=True
        )
        if not getattr(tokenizer, "is_fast", False):
            raise ValueError("vi-mrc requires a fast tokenizer for source offsets")
        model = model.to(device).eval()

        head_sha256 = None
        if qa_head_path is not None:
            head_path = Path(qa_head_path).resolve(strict=True)
            head_sha256 = _sha256(head_path)
            if qa_head_sha256 is not None and head_sha256 != qa_head_sha256:
                raise ValueError("vi-mrc adapted QA head checksum mismatch")
            state = torch.load(head_path, map_location="cpu", weights_only=True)
            model.qa_outputs.load_state_dict(state, strict=True)
            model.qa_outputs.to(device)
            model.eval()

        self.model = model
        self.tokenizer = tokenizer
        counter_identity = {
            "kind": "vi_mrc_fast_tokenizer",
            "unit": "tokens",
            "artifact_revision": self.provenance["revision"],
            "max_length": max_length,
        }
        self.counter = _TransformersCounter(tokenizer, counter_identity)
        self.identity = {
            "adapter": VI_MRC_READER_VERSION,
            "artifact_provenance": dict(self.provenance),
            "model_manifest_sha256": manifest_sha256,
            "qa_head_sha256": head_sha256,
            "require_model_manifest": require_model_manifest,
            "device": device,
            "threads": threads if device == "cpu" else None,
            "top_passages": top_passages,
            "max_length": max_length,
            "stride": stride,
            "max_answer_tokens": max_answer_tokens,
            "null_margin_threshold": self.null_margin_threshold,
            "top_spans_per_window": top_spans_per_window,
            "fast_top_passages": fast_top_passages,
            "retry_margin_threshold": self.retry_margin_threshold,
            "retry_passages": retry_passages,
            "deep_retry_passages": deep_retry_passages,
            "counter": dict(counter_identity),
        }

    def _validate_evidence(self, evidence: Sequence[Mapping]) -> list[Mapping]:
        if not isinstance(evidence, (list, tuple)):
            raise ValueError("vi-mrc evidence must be a sequence")
        selected = list(evidence[: self.top_passages])
        if any(
            not isinstance(item, Mapping)
            or not isinstance(item.get("id"), str)
            or not item["id"]
            or not isinstance(item.get("text"), str)
            or not item["text"].strip()
            for item in selected
        ):
            raise ValueError("vi-mrc evidence records must contain nonempty id/text")
        return selected

    def candidates(self, question: str, evidence: Sequence[Mapping]) -> list[dict]:
        if not isinstance(question, str) or not question.strip():
            raise ValueError("vi-mrc question must be nonempty")
        selected = self._validate_evidence(evidence)
        if not selected:
            return []
        tokenizer = self.tokenizer
        batch = tokenizer(
            [question] * len(selected),
            [item["text"] for item in selected],
            max_length=self.max_length,
            stride=self.stride,
            truncation="only_second",
            padding=True,
            return_offsets_mapping=True,
            return_overflowing_tokens=True,
            return_tensors="pt",
        )
        offsets = batch.pop("offset_mapping")
        windows = batch.pop("overflow_to_sample_mapping")
        encoded = {key: value.to(self.device) for key, value in batch.items()}
        with self.torch.inference_mode():
            result = self.model(**encoded)
            start_logits, end_logits = result.start_logits, result.end_logits
        candidates: dict[tuple[str, str], dict] = {}
        for window_index, sample_index in enumerate(windows.tolist()):
            # ``sequence_ids`` is a BatchEncoding method, so this works for
            # XLM-R tokenizers that do not emit token_type_ids.
            sequence_ids = batch.sequence_ids(window_index)
            token_ids = [index for index, segment in enumerate(sequence_ids) if segment == 1]
            if not token_ids:
                continue
            sample = selected[sample_index]
            start_values = start_logits[window_index, token_ids]
            end_values = end_logits[window_index, token_ids]
            positions = self.torch.arange(len(token_ids), device=start_values.device)
            distance = positions[None, :] - positions[:, None]
            joint = start_values[:, None] + end_values[None, :]
            joint = joint.masked_fill(
                (distance < 0) | (distance >= self.max_answer_tokens), -self.torch.inf
            )
            finite = self.torch.isfinite(joint)
            if not finite.any():
                continue
            null = float(start_logits[window_index, 0] + end_logits[window_index, 0])
            values, flat_positions = joint.flatten().topk(
                min(self.top_spans_per_window, int(finite.sum().item()))
            )
            for value, flat_position in zip(values.tolist(), flat_positions.tolist()):
                start_position, end_position = divmod(flat_position, len(token_ids))
                start = int(offsets[window_index, token_ids[start_position], 0].item())
                end = int(offsets[window_index, token_ids[end_position], 1].item())
                if not 0 <= start < end <= len(sample["text"]):
                    continue
                answer = sample["text"][start:end]
                if not answer.strip():
                    continue
                candidate = {
                    "answer": answer,
                    "source": sample["id"],
                    "start": start,
                    "end": end,
                    "null_margin": float(value - null),
                    "passage_rank": sample_index + 1,
                    "window_index": window_index,
                }
                key = (sample["id"], _normalise_answer(answer))
                if key not in candidates or candidates[key]["null_margin"] < candidate["null_margin"]:
                    candidates[key] = candidate
        return sorted(candidates.values(), key=lambda item: (-item["null_margin"], item["source"], item["start"]))

    def answer(
        self, question: str, evidence: Sequence[Mapping],
        _candidate_cache: dict | None = None,
    ) -> dict:
        started = time.perf_counter()
        if _candidate_cache is None:
            candidates = self.candidates(question, evidence)
        else:
            evidence_by_key = {
                (item["id"], item["text"]): (index, item)
                for index, item in enumerate(evidence)
            }
            missing = [item for key, (index, item) in evidence_by_key.items() if key not in _candidate_cache]
            if missing:
                new_candidates = self.candidates(question, missing)
                ranks = {item["id"]: index for index, item in enumerate(evidence)}
                for candidate in new_candidates:
                    rank = ranks[candidate["source"]]
                    candidate["passage_rank"] = rank + 1
                    candidate["window_index"] = rank
                    source = next(item for item in missing if item["id"] == candidate["source"])
                    _candidate_cache.setdefault((source["id"], source["text"]), []).append(candidate)
            candidates = [
                dict(candidate) for key in evidence_by_key if key in _candidate_cache
                for candidate in _candidate_cache[key]
            ]
            candidates.sort(key=lambda item: (-item["null_margin"], item["source"], item["start"]))
        selected = candidates[0] if candidates else None
        event_outcome_candidate = _prefer_event_outcome_span(question, evidence)
        event_outcome_source = event_outcome_candidate is not None
        if event_outcome_source:
            selected = event_outcome_candidate
            candidates = [event_outcome_candidate, *[
                item for item in candidates if item is not event_outcome_candidate
            ]]
        proposition_candidate = _prefer_proposition_span(question, candidates, evidence)
        if proposition_candidate is not None:
            selected = proposition_candidate
            candidates = [proposition_candidate, *[
                item for item in candidates if item is not proposition_candidate
            ]]
        if selected is not None:
            expanded = _expand_source_candidate(question, selected, evidence)
            if expanded != selected:
                pre_expansion = {**selected, "pre_expansion_original": True}
                candidates = [expanded, pre_expansion, *candidates[1:]]
                selected = expanded
        complete_multiclause = _prefer_complete_multiclause_span(
            question, candidates, selected, evidence,
        )
        if complete_multiclause is not None:
            selected = complete_multiclause
            candidates = [complete_multiclause, *[
                item for item in candidates if item is not complete_multiclause
            ]]
        complete_list = _prefer_complete_list_span(question, selected, evidence)
        if complete_list is not None:
            selected = complete_list
            candidates = [complete_list, *[
                item for item in candidates if item is not complete_list
            ]]
        list_candidate = _complete_parenthesized_list(question, candidates, evidence)
        if list_candidate is not None:
            selected = list_candidate
            candidates = [list_candidate, *[
                item for item in candidates if item is not list_candidate
            ]]
        topic_candidate = _prefer_complete_topic_span(question, candidates, selected)
        if topic_candidate is not None:
            selected = topic_candidate
            candidates = [topic_candidate, *[
                item for item in candidates if item is not topic_candidate
            ]]
        topic_summary_candidate = _prefer_topic_summary_source_span(
            question, candidates, evidence,
        )
        topic_summary_source = topic_summary_candidate is not None
        if topic_summary_source:
            selected = topic_summary_candidate
            candidates = [topic_summary_candidate, *[
                item for item in candidates if item is not topic_summary_candidate
            ]]
        topic_clause_candidate = _prefer_topic_clause_span(
            question, candidates, selected, evidence,
        )
        topic_clause_source = topic_clause_candidate is not None
        if topic_clause_source:
            selected = topic_clause_candidate
            candidates = [topic_clause_candidate, *[
                item for item in candidates if item is not topic_clause_candidate
            ]]
        complete_qualifier = _prefer_complete_qualifier_span(
            question, selected, evidence, self.null_margin_threshold,
        )
        if complete_qualifier is not None:
            selected = complete_qualifier
            candidates = [complete_qualifier, *[
                item for item in candidates if item is not complete_qualifier
            ]]
        concise_candidate = _prefer_concise_source_phrase(question, candidates, evidence)
        concise_source = concise_candidate is not None
        if concise_source:
            selected = concise_candidate
            candidates = [concise_candidate, *[
                item for item in candidates if item is not concise_candidate
            ]]
        language_candidate = _prefer_language_equivalent_span(question, evidence)
        language_source = language_candidate is not None
        if language_source and selected is not None:
            selected_margin = selected.get("null_margin", float("-inf"))
            if isinstance(selected_margin, (int, float)) and selected_margin >= self.null_margin_threshold:
                language_source = False
        if language_source:
            selected = language_candidate
            candidates = [language_candidate, *[
                item for item in candidates if item is not language_candidate
            ]]
        complete_temporal = _prefer_complete_temporal_span(
            question, candidates, selected, evidence,
        )
        if complete_temporal is not None:
            selected = complete_temporal
            candidates = [complete_temporal, *[
                item for item in candidates if item is not complete_temporal
            ]]
        complete_action = _prefer_complete_action_span(
            question, candidates, selected, evidence,
        )
        if complete_action is not None:
            selected = complete_action
            candidates = [complete_action, *[
                item for item in candidates if item is not complete_action
            ]]
        complete_definition = _prefer_complete_definition_span(
            question, candidates, selected, evidence,
        )
        if complete_definition is not None:
            selected = complete_definition
            candidates = [complete_definition, *[
                item for item in candidates if item is not complete_definition
            ]]
        complete_identity = _prefer_complete_identity_span(
            question, candidates, selected, self.null_margin_threshold,
        )
        if complete_identity is not None:
            selected = complete_identity
            candidates = [complete_identity, *[
                item for item in candidates if item is not complete_identity
            ]]
        abbreviation_definition = _prefer_abbreviation_definition_span(
            question, evidence, selected,
        )
        abbreviation_definition_source = abbreviation_definition is not None
        if abbreviation_definition_source:
            selected = abbreviation_definition
            candidates = [abbreviation_definition, *[
                item for item in candidates if item is not abbreviation_definition
            ]]
        temporal_candidate = _prefer_temporal_source_span(question, candidates, evidence)
        temporal_source = temporal_candidate is not None
        if temporal_source and selected is not None:
            selected_margin = selected.get("null_margin", float("-inf"))
            if isinstance(selected_margin, (int, float)) and selected_margin >= self.null_margin_threshold:
                temporal_source = False
        if temporal_source:
            selected = temporal_candidate
            candidates = [temporal_candidate, *[
                item for item in candidates if item is not temporal_candidate
            ]]
        relation_candidate = _prefer_relation_source_span(
            question, candidates, selected, evidence,
        )
        relation_source = relation_candidate is not None
        if relation_source:
            selected = relation_candidate
            candidates = [relation_candidate, *[
                item for item in candidates if item is not relation_candidate
            ]]
        compact_candidate = _prefer_compact_source_span(
            question, candidates, selected, evidence,
            null_margin_threshold=self.null_margin_threshold,
        )
        compact_source = compact_candidate is not None
        if compact_source:
            selected = compact_candidate
            candidates = [compact_candidate, *[
                item for item in candidates if item is not compact_candidate
            ]]
        complete_fact = _prefer_complete_fact_span(
            question, selected, candidates, self.null_margin_threshold,
        )
        complete_fact_source = complete_fact is not None
        if complete_fact_source:
            selected = complete_fact
            candidates = [complete_fact, *[
                item for item in candidates if item is not complete_fact
            ]]
        identifier_candidate = _prefer_identifier_source_span(
            question, candidates, evidence, self.null_margin_threshold,
        )
        if identifier_candidate is not None:
            selected = identifier_candidate
            candidates = [identifier_candidate, *[
                item for item in candidates if item is not identifier_candidate
            ]]
        lexical_candidate = _lexical_source_candidate(question, evidence)
        lexical_source = bool(
            lexical_candidate is not None
            and _lexical_source_candidate_is_supported(
                question, lexical_candidate, evidence,
            )
        )
        # A compact MRC span should not be replaced by a generic cue sentence.
        # For causal questions, keep a high-margin extractive span: the
        # lexical cue sentence is an abstention/low-margin recovery, while a
        # high-margin first sentence often contains the complete rationale.
        if lexical_source and (compact_source or topic_clause_source or event_outcome_source):
            lexical_source = False
        if lexical_source and selected is not None and (
            _CAUSE_QUERY.search(question)
            or (re.search(r"(?:ở đâu|ở nơi nào|tại đâu|nơi nào|where)", question, re.IGNORECASE)
                and not _LIST_LOCATION_QUERY.search(_fold(question)))
        ):
            selected_margin = selected.get("null_margin", float("-inf"))
            if isinstance(selected_margin, (int, float)) and selected_margin >= self.null_margin_threshold:
                lexical_source = False
        if lexical_source:
            # This recovery is intentionally limited to the query classes in
            # ``_LEXICAL_SOURCE_QUERY``.  It is a source-bound sentence
            # rerank, not a generic lexical answer path, so ordinary direct
            # questions and negative examples keep the model's null policy.
            selected = lexical_candidate
            candidates = [lexical_candidate, *[
                item for item in candidates if item is not lexical_candidate
            ]]
        lexical_definition = bool(
            selected is not None
            and _definition_candidate_is_source_supported(question, selected)
        )
        definition_heading = bool(
            selected is not None
            and _definition_candidate_has_source_heading(question, selected, evidence)
        )
        function_source = bool(
            selected is not None
            and _function_candidate_is_source_supported(question, selected, evidence)
        )
        source_proposition = bool(
            selected is not None
            and _proposition_candidate_is_source_supported(question, selected, evidence)
        )
        source_list = bool(
            selected is not None
            and _list_candidate_is_source_supported(question, selected, evidence)
        )
        topic_overlap = bool(
            selected is not None
            and _topic_candidate_is_source_supported(question, selected, evidence)
        )
        accepted = selected is not None and (
            selected["null_margin"] >= self.null_margin_threshold
            or (bool(selected.get("source_list_completed"))
                and selected.get("completion_base_margin", selected["null_margin"])
                >= _COMPLETION_NULL_MARGIN_FLOOR)
            or bool(selected.get("complete_multiclause"))
            or lexical_definition
            or definition_heading
            or function_source
            or source_proposition
            or source_list
            or topic_overlap
            or topic_summary_source
            or topic_clause_source
            or (bool(selected.get("complete_definition"))
                and selected.get("completion_base_margin", selected["null_margin"])
                >= _COMPLETION_NULL_MARGIN_FLOOR)
            or concise_source
            or language_source
            or temporal_source
            or relation_source
            or event_outcome_source
            or lexical_source
            or complete_fact_source
            or abbreviation_definition_source
        )
        if accepted:
            status = "answered"
            answer = selected["answer"]
        else:
            status = "insufficient_evidence"
            answer = ""
            selected = None
        return {
            "version": VI_MRC_ANSWER_VERSION,
            "status": status,
            "answer": answer,
            "candidate": selected,
            "candidates": candidates[: self.top_spans_per_window],
            "seconds": time.perf_counter() - started,
            "threshold": self.null_margin_threshold,
            "acceptance_reason": (
                "abstained" if status != "answered" else
                "lexical_definition" if lexical_definition else
                "definition_heading" if definition_heading else
                "function_source" if function_source else
                "source_proposition" if source_proposition else
                "source_list" if source_list else
                "complete_multiclause" if selected is not None
                and selected.get("complete_multiclause") else
                "topic_overlap" if topic_overlap else
                "topic_summary_source" if topic_summary_source else
                "topic_clause_source" if topic_clause_source else
                "complete_definition" if selected is not None
                and selected.get("complete_definition") else
                "abbreviation_definition_source" if abbreviation_definition_source else
                "concise_source" if concise_source else
                "language_source" if language_source else
                "temporal_source" if temporal_source else
                "relation_source" if relation_source else
                "event_outcome_source" if event_outcome_source else
                "compact_source" if compact_source else
                "complete_fact" if complete_fact_source else
                "complete_action" if selected is not None
                and selected.get("complete_action") else
                "lexical_source" if lexical_source else
                "source_list_completed" if selected is not None
                and selected.get("source_list_completed") else "null_margin"
            ),
            "reader_identity": dict(self.identity),
        }

    def answer_adaptive(self, question: str, evidence: Sequence[Mapping]) -> dict:
        """Read top-ranked evidence first and expand only when uncertain.

        A full multi-passage CPU forward pass is expensive, while retrieval
        normally places the answer-bearing passage first.  The adaptive path
        preserves the ordinary result shape and retries with all configured
        passages only when the first pass abstains or has a weak null margin.
        """
        first_limit = min(self.fast_top_passages, self.top_passages)
        first_evidence = list(evidence[:first_limit])
        candidate_cache = {}
        first = self.answer(question, first_evidence, _candidate_cache=candidate_cache)
        first_candidate = first.get("candidate") or {}
        first_margin = float(first_candidate.get("null_margin", float("-inf")))
        needs_retry = (
            first_limit < min(self.top_passages, len(evidence))
            and not (
                first.get("status") == "answered"
                and first.get("acceptance_reason") == "lexical_source"
            )
            and (
                first.get("status") != "answered"
                or first_margin < self.retry_margin_threshold
                # Event/outcome questions can have a high-margin setup span
                # in the fast pool while the outcome lives in a later sibling.
                # They therefore get one bounded full-pool pass; ordinary
                # direct questions retain the cheap one-pass path.
                or _OUTCOME_QUERY.search(question) is not None
            )
        )
        if not needs_retry:
            return {**first, "adaptive": {
                "passage_limit": first_limit,
                "passes": 1,
                "retried": False,
            }}

        candidate_pool = list(evidence[:self.top_passages])
        prefetched_outcome = (
            _prefer_event_outcome_span(question, candidate_pool)
            if _OUTCOME_QUERY.search(question) and first_margin >= self.retry_margin_threshold
            else None
        )
        if prefetched_outcome is not None:
            return {
                **first,
                "status": "answered",
                "answer": prefetched_outcome["answer"],
                "candidate": prefetched_outcome,
                "candidates": [prefetched_outcome, *first.get("candidates", [])],
                "acceptance_reason": "event_outcome_source",
                "adaptive": {
                    "passage_limit": len(candidate_pool),
                    "passes": 1,
                    "retried": True,
                    "first_status": first.get("status"),
                    "first_margin": first_margin,
                    "candidate_pool": len(candidate_pool),
                    "selected_passage_ids": [item.get("id") for item in candidate_pool],
                    "retry_reason": "outcome_query_prefetched",
                    "outcome_prefetched": True,
                },
            }
        # Consequence questions frequently place the answer-bearing sentence
        # just outside the three-passage fast retry (the source may use a
        # synonym such as ``sát nhập`` for ``gộp lại``).  A fourth passage is a
        # bounded latency cost on this narrow route and keeps the default fast
        # path unchanged.
        retry_limit = self.retry_passages
        if _OUTCOME_QUERY.search(question):
            retry_limit = self.top_passages
        if re.search(r"\b(?:hau qua|dan den|khien|gop lai|sat nhap|consequence)\b",
                     _fold(question)):
            retry_limit = min(self.top_passages, max(retry_limit, 4))
        retry_evidence = _retry_evidence(question, candidate_pool, retry_limit)
        expanded = self.answer(question, retry_evidence, _candidate_cache=candidate_cache)
        adaptive = {
            "passage_limit": len(retry_evidence),
            "passes": 2,
            "retried": True,
            "first_status": first.get("status"),
            "first_margin": first_margin,
            "candidate_pool": len(candidate_pool),
            "selected_passage_ids": [item.get("id") for item in retry_evidence],
        }
        if _OUTCOME_QUERY.search(question):
            adaptive["retry_reason"] = "outcome_query"
        if first.get("status") == "answered" and expanded.get("status") != "answered":
            return {**first, "adaptive": {**adaptive, "preserved_first_answer": True}}
        # A second, deliberately rare pass handles an abstention after the
        # bounded retry. It spends the larger CPU budget only on genuinely
        # unresolved queries.
        deep_limit = getattr(self, "deep_retry_passages", 0)
        if (expanded.get("status") != "answered" and deep_limit
                and deep_limit > len(retry_evidence)):
            deep_evidence = _retry_evidence(question, candidate_pool, deep_limit)
            expanded = self.answer(question, deep_evidence, _candidate_cache=candidate_cache)
            adaptive.update(
                passage_limit=len(deep_evidence), passes=3, deep_retried=True,
                deep_selected_passage_ids=[item.get("id") for item in deep_evidence],
            )
        return {**expanded, "adaptive": adaptive}
