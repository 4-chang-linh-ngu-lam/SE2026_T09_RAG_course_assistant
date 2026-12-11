"""Small deterministic reasoning operators over retrieved, source-bound facts."""
from __future__ import annotations

import json
import re
import unicodedata


REASONING_OPERATOR_VERSION = "idp-rag-reasoning-ops-9"

_MULTIPART_CONNECTOR = re.compile(
    r"\b(?:and|or|và|hoặc|cũng|đồng thời|as well as)\b"
    r"(?=[^.?？]{0,180}\b(?:ai|gì|nào|bao nhiêu|khi nào|what|which|who|how many|when|why)\b)",
    re.IGNORECASE,
)
_MULTIPART_STOPWORDS = {
    "a", "an", "the", "in", "on", "at", "of", "to", "for", "from", "under",
    "which", "what", "were", "was", "are", "is", "did", "does", "do", "they",
    "their", "them", "have", "has", "had", "and", "or", "as", "well", "years",
    "year", "established", "establish", "role", "roles", "là", "gì", "nào",
    "những", "các", "năm", "được", "lập", "thành", "có", "và", "hoặc", "cũng",
    "đồng", "thời", "của", "cho", "về", "với", "như", "làm",
}

_VI_AGE = re.compile(
    r"^\s*(?P<left>.+?)\s+(?P<relation>lớn tuổi hơn|già hơn|nhỏ tuổi hơn|trẻ hơn)\s+"
    r"(?P<right>.+?)(?:\s+(?:phải không|đúng không|hay không))?\s*[?.!]*\s*$",
    re.IGNORECASE,
)
_EN_AGE = re.compile(
    r"^\s*(?:is\s+)?(?P<left>.+?)\s+(?P<relation>older than|younger than)\s+"
    r"(?P<right>.+?)(?:\s+(?:right|correct))?\s*[?.!]*\s*$",
    re.IGNORECASE,
)
_EN_WHO_AGE = re.compile(
    r"^\s*who\s+is\s+(?P<relation>older|younger)\s*,\s*(?P<left>.+?)\s+"
    r"(?:or|and)\s+(?P<right>.+?)\s*[?.!]*\s*$",
    re.IGNORECASE,
)
_VI_EXPLICIT_BOOLEAN = re.compile(r"\b(?:phai khong|[dđ]ung khong|hay khong)\b", re.IGNORECASE)
_VI_DATE = re.compile(r"(?P<day>\d{1,2})\s+tháng\s+(?P<month>\d{1,2})\s+năm\s+(?P<year>\d{4})", re.I)
_EN_DMY_DATE = re.compile(
    r"(?P<day>\d{1,2})\s+(?P<month>January|February|March|April|May|June|July|August|"
    r"September|October|November|December)\s+(?P<year>\d{4})", re.I,
)
_EN_MDY_DATE = re.compile(
    r"(?P<month>January|February|March|April|May|June|July|August|September|October|"
    r"November|December)\s+(?P<day>\d{1,2}),?\s+(?P<year>\d{4})", re.I,
)
_VI_BIRTH_YEAR = re.compile(r"\bsinh\s+(?:năm\s+)?(?P<year>\d{4})\b", re.I)
_EN_BIRTH_YEAR = re.compile(r"\bborn\s+(?:in\s+)?(?P<year>\d{4})\b", re.I)
_MONTH_NUMBERS = {name.casefold(): index for index, name in enumerate((
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
), 1)}
_FORMER_NAME_QUESTION = re.compile(
    r"\b(?:trước đây|trước kia|trước đó|tên gọi|được gọi là|còn được gọi|"
    r"formerly called|formerly known as|previously called|other names?)\b",
    re.IGNORECASE,
)
_ALIAS_LIST = re.compile(
    r"\b(?:các|những)\s+tên gọi(?:\s+khác)?\s+(?:là|như)\s+(?P<names>.+)"
    r"|\b(?:other|former|previous) names?\s+(?:include|are|were)\s+(?P<english_names>.+)",
    re.IGNORECASE,
)
_BILINGUAL_NAME = re.compile(
    r"(?P<name>[^()\n.;]{3,120}?)\s*\(\s*(?:tiếng Anh|English)\s*:\s*"
    r"(?P<alias>[^)\n]{3,160})\)",
    re.IGNORECASE,
)
_RECEIPT_RELATION = re.compile(
    r"\b(?:nhận được|nhận giải|được trao|được nhận|received|was awarded|were awarded|won)\b",
    re.IGNORECASE,
)
_NAMED_RECEIPT_QUERY = re.compile(
    r"(?:nào\s+(?P<person>[\wÀ-ỹĐđ.'’-]+(?:\s+[\wÀ-ỹĐđ.'’-]+){1,5})\s+"
    r"(?:nhận|được trao|won|received)|"
    r"(?:which|what) award\s+(?:did|was)\s+(?P<english_person>[\wÀ-ỹĐđ.'’-]+"
    r"(?:\s+[\wÀ-ỹĐđ.'’-]+){1,5})\s+(?:receive|win|awarded))",
    re.IGNORECASE,
)


def _key(value: str) -> str:
    value = unicodedata.normalize("NFKD", value).casefold()
    return " ".join(re.findall(r"[^\W_]+", value, re.UNICODE))


def _fold(value: str) -> str:
    value = unicodedata.normalize("NFKD", value).casefold()
    value = "".join(char for char in value if unicodedata.category(char) != "Mn")
    return " ".join(re.findall(r"[^\W_]+", value, re.UNICODE))


def _comparison(query: str):
    if not isinstance(query, str):
        return None
    match = _EN_WHO_AGE.fullmatch(query)
    if match:
        left, right = match.group("left").strip(" ,:;?.!"), match.group("right").strip(" ,:;?.!")
        if not left or not right:
            return None
        return left, right, match.group("relation").casefold() == "older", False, True
    match = _VI_AGE.fullmatch(query) or _EN_AGE.fullmatch(query)
    if not match:
        return None
    left, right = match.group("left").strip(" ,:;"), match.group("right").strip(" ,:;")
    relation = match.group("relation").casefold()
    if not left or not right:
        return None
    is_older = relation in {"lớn tuổi hơn", "già hơn", "older than"}
    return left, right, is_older, bool(_VI_AGE.fullmatch(query)), False


def is_explicit_age_comparison(query: str) -> bool:
    """Recognize yes/no age comparisons suitable for deterministic date ordering."""
    return _comparison(query) is not None


def localize_boolean_answer(query: str, answer: str):
    """Normalize bare yes/no output to the language and polarity of a yes/no query."""
    if not isinstance(query, str) or not isinstance(answer, str):
        return answer
    normalized_query = _fold(query.strip())
    explicit = _VI_EXPLICIT_BOOLEAN.search(normalized_query)
    starts_with_why = re.match(r"^(?:tai sao|vi sao|vi ly do gi|why)\b", normalized_query)
    terminal_negative = re.search(r"\bkhong\s*[?!.]*\s*$", normalized_query)
    if not explicit and (not terminal_negative or starts_with_why):
        return answer
    normalized = re.sub(r"\s+", " ", _fold(answer.strip().strip(" .!?\"'“”")))
    if normalized in {"yes", "true", "correct", "co", "co chu", "vang", "dung vay", "dung"}:
        return "đúng"
    if normalized in {"no", "false", "incorrect", "khong", "khong phai", "khong dung", "sai"}:
        return "không"
    displayed = answer.strip().casefold()
    if re.match(r"^(?:yes|true|correct|có|co|đúng|[dđ]ung|vâng|vang)[,;:]\s+\S", displayed):
        return "đúng"
    if re.match(r"^(?:no|false|incorrect|không|khong|sai)[,;:]\s+\S", displayed):
        return "không"
    return answer


def _entity_evidence(name: str, evidence):
    wanted = _key(name)
    if not wanted:
        return None
    for item in evidence:
        if not isinstance(item, dict) or not isinstance(item.get("text"), str):
            continue
        heading = next((line.strip() for line in item["text"].splitlines() if line.strip()), "")
        actual = _key(heading)
        if actual != wanted and not actual.startswith(wanted + " "):
            continue
        birth = _birth_date(item["text"])
        if birth is not None:
            return item, birth
    return None


def _date_match(text: str):
    candidates = []
    for pattern in (_VI_DATE, _EN_DMY_DATE, _EN_MDY_DATE):
        for match in pattern.finditer(text):
            month = match.group("month")
            month = int(month) if month.isdigit() else _MONTH_NUMBERS[month.casefold()]
            candidates.append((match.start(), int(match.group("year")), month,
                               int(match.group("day")), match.group(0)))
    return min(candidates, default=None, key=lambda value: value[0])


def _birth_date(text: str):
    # A short lead window keeps unrelated dates later in a passage out of scope.
    lead = text[:500]
    full = _date_match(lead)
    if full:
        _offset, year, month, day, displayed = full
        return (year, month, day, True, displayed)
    year_matches = []
    for pattern in (_VI_BIRTH_YEAR, _EN_BIRTH_YEAR):
        year_matches.extend(pattern.finditer(lead))
    if year_matches:
        match = min(year_matches, key=lambda value: value.start())
        return (int(match.group("year")), 0, 0, False, match.group(0))
    return None


def solve_explicit_age_comparison(query: str, evidence):
    """Return a cited yes/no result only when both named birth dates are explicit."""
    parsed = _comparison(query)
    if parsed is None or not isinstance(evidence, (list, tuple)):
        return None
    left_name, right_name, claims_older, is_vietnamese, choose_winner = parsed
    left, right = _entity_evidence(left_name, evidence), _entity_evidence(right_name, evidence)
    if left is None or right is None:
        return None
    left_year, left_month, left_day, left_precise, left_display = left[1]
    right_year, right_month, right_day, right_precise, right_display = right[1]
    if left_year == right_year and not (left_precise and right_precise):
        return None
    left_birth = (left_year, left_month, left_day)
    right_birth = (right_year, right_month, right_day)
    if choose_winner:
        if left_birth == right_birth:
            return None
        left_is_answer = left_birth < right_birth if claims_older else left_birth > right_birth
        answer = left_name if left_is_answer else right_name
    else:
        claims_older_is_true = left_birth < right_birth if claims_older else left_birth > right_birth
        answer = ("đúng" if claims_older_is_true else "không") if is_vietnamese else (
            "yes" if claims_older_is_true else "no"
        )
    left_id, right_id = left[0].get("id"), right[0].get("id")
    if not isinstance(left_id, str) or not isinstance(right_id, str):
        return None
    facts = [
        {"subject": left_name, "subject_type": "person", "relation": "birth date",
         "object": left_display, "object_type": "date", "quote": left_display,
         "quote_source_id": left_id, "evidence": [{"id": left_id}], "depends_on": None},
        {"subject": right_name, "subject_type": "person", "relation": "birth date",
         "object": right_display, "object_type": "date", "quote": right_display,
         "quote_source_id": right_id, "evidence": [{"id": right_id}], "depends_on": None},
    ]
    return {"status": "answered", "facts": facts, "answer_fact_indices": [0, 1],
            "operation": "age_comparison",
            "answer": answer,
            "evidence": [{"id": source_id} for source_id in dict.fromkeys((left_id, right_id))]}


def solve_explicit_alias_list(query: str, evidence):
    """Return a source-bound full alias list when the source states one explicitly.

    This avoids making an LLM or span reader silently return only the first
    member of a list. It is deliberately limited to plural alias clauses and
    exact source text; all other name questions stay on the normal answer path.
    """
    if (not isinstance(query, str) or not _FORMER_NAME_QUESTION.search(query)
            or not isinstance(evidence, (list, tuple))):
        return None
    for item in evidence:
        if not isinstance(item, dict) or not isinstance(item.get("text"), str):
            continue
        source_id = item.get("id")
        if not isinstance(source_id, str) or not source_id:
            continue
        for line in item["text"].splitlines():
            quote = line.strip()
            if not quote:
                continue
            match = _ALIAS_LIST.search(quote)
            if not match:
                continue
            names = (match.group("names") or match.group("english_names") or "").strip()
            names = names.rstrip(" .;。；")
            if not names or not re.search(r"[,;，；]|\b(?:và|and)\b", names, re.IGNORECASE):
                continue
            if len(names) > 200 or len(quote) > 512:
                continue
            title = item.get("title")
            subject = title.strip() if isinstance(title, str) and title.strip() else next(
                (part.strip() for part in item["text"].splitlines() if part.strip()), "entity"
            )
            return {
                "status": "answered",
                "facts": [{
                    "subject": subject[:160], "subject_type": "entity",
                    "relation": "former names", "object": names,
                    "object_type": "list", "quote": quote,
                    "quote_source_id": source_id, "evidence": [{"id": source_id}],
                    "depends_on": None,
                }],
                "answer_fact_indices": [0],
                "operation": "lookup",
                "answer": names,
                "evidence": [{"id": source_id}],
            }
    return None


def solve_bilingual_award_alias(query: str, evidence):
    """Resolve an explicitly named award across bilingual alias evidence.

    The query's English award name must map verbatim (accent-insensitive) to a
    Vietnamese name in one quoted source, and a second quoted source must say
    that the named person received that Vietnamese award. Otherwise this
    operator declines and the configured reader/generator handles the query.
    """
    if not isinstance(query, str) or not isinstance(evidence, (list, tuple)):
        return None
    person_match = _NAMED_RECEIPT_QUERY.search(query)
    if not person_match:
        return None
    person = (person_match.group("person") or person_match.group("english_person") or "").strip()
    if not person:
        return None

    evidence_rows = []
    for item in evidence:
        if not isinstance(item, dict) or not isinstance(item.get("text"), str):
            continue
        source_id = item.get("id")
        if not isinstance(source_id, str) or not source_id:
            continue
        lines = [line.strip() for line in item["text"].splitlines() if line.strip()]
        if not lines:
            continue
        evidence_rows.append((item, source_id, lines))

    # Use a quoted bilingual name only when the exact English phrase appears
    # in the query. This bounds the operator to the requested alias.
    alias_candidates = []
    folded_query = _fold(query)
    for item, source_id, lines in evidence_rows:
        for line in lines:
            for match in _BILINGUAL_NAME.finditer(line):
                vietnamese_name = match.group("name").strip(" ,:;\t")
                english_name = match.group("alias").strip(" ,:;\t")
                if (len(vietnamese_name) <= 160 and len(english_name) <= 160
                        and _fold(english_name) in folded_query):
                    alias_candidates.append((vietnamese_name, english_name, line, source_id))
    for vietnamese_name, english_name, alias_quote, alias_source_id in alias_candidates:
        target_key = _fold(vietnamese_name)
        for item, source_id, lines in evidence_rows:
            heading = lines[0]
            if _fold(person) not in _fold(heading):
                continue
            receipt_quote = next((line for line in lines[1:]
                                  if _RECEIPT_RELATION.search(line)
                                  and target_key in _fold(line)), None)
            if not receipt_quote:
                continue
            if len(receipt_quote) > 512 or len(alias_quote) > 512:
                continue
            return {
                "status": "answered",
                "facts": [
                    {
                        "subject": person[:160], "subject_type": "person",
                        "relation": "received award", "object": vietnamese_name[:200],
                        "object_type": "award", "quote": receipt_quote,
                        "quote_source_id": source_id, "evidence": [{"id": source_id}],
                        "depends_on": None,
                    },
                    {
                        "subject": vietnamese_name[:160], "subject_type": "award",
                        "relation": "English name", "object": english_name[:200],
                        "object_type": "award name", "quote": alias_quote,
                        "quote_source_id": alias_source_id,
                        "evidence": [{"id": alias_source_id}], "depends_on": None,
                    },
                ],
                "answer_fact_indices": [0, 1],
                "operation": "lookup",
                "answer": vietnamese_name[:320],
                "evidence": [{"id": source_id}, {"id": alias_source_id}],
            }
    return None


def solve_source_bound_multifact(query: str, evidence):
    """Answer a clearly multipart query from complete source sentences only.

    Structured generation is useful for cross-source reasoning, but a hosted
    model can conservatively abstain when the question and the source use
    different languages.  This operator is a deliberately narrow fallback:
    it requires two explicit question targets (with a connector) or two
    question clauses, and one or more source sentences sharing distinct
    entity phrases with the query. A single high-overlap sentence may satisfy
    multiple clauses.
    It returns the original sentences, so it cannot invent a translation or a
    relation that is absent from the authorized evidence.
    """
    if not isinstance(query, str) or not isinstance(evidence, (list, tuple)):
        return None
    question_marks = len(re.findall(r"[?？]", query))
    target_cues = len(re.findall(
        r"\b(?:ai|gì|nào|bao nhiêu|khi nào|what|which|who|how many|when|why)\b",
        query, flags=re.IGNORECASE,
    ))
    # A connector alone is not evidence of a multipart request: comparison
    # questions such as ``Giữa A và B thì bên nào ...?`` contain ``và`` but
    # have one answer target and must stay on the comparison/synthesis route.
    # Require two explicit question targets or two question clauses; a
    # connector may disambiguate the former but cannot create it.
    if question_marks < 2 and not (
        target_cues >= 2 and _MULTIPART_CONNECTOR.search(query)
    ):
        return None
    query_tokens = [token for token in _fold(query).split()
                    if token not in _MULTIPART_STOPWORDS and len(token) >= 2]
    query_terms = set(query_tokens)
    if len(query_terms) < 4:
        return None
    rows = []
    for item in evidence:
        if not isinstance(item, dict) or not isinstance(item.get("text"), str):
            continue
        source_id = item.get("id")
        if not isinstance(source_id, str) or not source_id:
            continue
        # Keep sentence boundaries intact: a citation must map to a contiguous
        # substring, and returning whole source sentences preserves qualifiers.
        for sentence in re.split(r"(?<=[.!?。！？])\s+|\n+", item["text"]):
            sentence = sentence.strip(" \t\r\n")
            if not 3 <= len(sentence) <= 512:
                continue
            sentence_tokens = set(_fold(sentence).split())
            overlap = query_terms & sentence_tokens
            if len(overlap) < 2:
                continue
            rows.append((source_id, sentence, overlap, item))
    if not rows:
        return None

    minimum_rows = 1 if question_marks >= 2 or target_cues >= 2 else 2
    anchor_tokens = query_tokens
    if question_marks >= 2:
        anchor_tokens = [token for token in _fold(query.split("?", 1)[0]).split()
                         if token not in _MULTIPART_STOPWORDS and len(token) >= 2]
    anchor_pairs = set(zip(anchor_tokens, anchor_tokens[1:]))

    def row_has_anchor_phrase(row):
        overlap, sentence = row[2], row[1]
        folded_sentence = _fold(sentence)
        return any(
            first in overlap and second in overlap
            and re.search(rf"(?<!\w){re.escape(first)}\s+{re.escape(second)}(?!\w)",
                          folded_sentence)
            for first, second in anchor_pairs
        )

    # Greedy selection maximizes distinct query terms.  This avoids returning
    # two adjacent sentences about the same entity while omitting a requested
    # second entity.
    rows.sort(key=lambda row: (len(row[2]), len(row[1])), reverse=True)
    # A very high-overlap sentence is normally the complete answer to both
    # clauses.  Do not append a neighboring sentence merely because it shares
    # generic words such as ``họ``/``chế độ``; that was the source of a
    # grounded-but-overlong answer in the multi-turn suite.
    if minimum_rows == 1 and row_has_anchor_phrase(rows[0]) and (
        len(rows[0][2]) >= 8 or (question_marks >= 2 and len(rows[0][2]) >= 5)
    ):
        selected = [rows[0]]
    else:
        selected = []
        covered = set()
        for row in rows:
            novel = row[2] - covered
            if len(novel) < 2:
                continue
            selected.append(row)
            covered.update(row[2])
            if len(selected) == 4:
                break
    if len(selected) < minimum_rows:
        return None

    # A source sentence may contain a generic heading or a neighboring fact.
    # Require at least one multi-token entity overlap for every selected row;
    # this is the guard that keeps negative evidence from becoming an answer.
    entity_rows = []
    for source_id, sentence, overlap, item in selected:
        has_entity_phrase = row_has_anchor_phrase((source_id, sentence, overlap, item))
        if has_entity_phrase:
            entity_rows.append((source_id, sentence, overlap, item))
    # One source sentence can contain both requested clauses (for example an
    # ``A? B?`` follow-up).  Permit that shape only when the query visibly has
    # two answer targets; a normal one-part lookup must still go through MRC.
    if len(entity_rows) < 2 and not (
        len(entity_rows) == 1 and (question_marks >= 2 or target_cues >= 2)
    ):
        return None
    selected = entity_rows

    facts = []
    for source_id, sentence, overlap, item in selected:
        # Use the longest query phrase that appears in the source for a stable
        # subject label; the full source sentence remains the quoted object.
        folded_sentence = _fold(sentence)
        subject = "entity"
        best = ""
        for start in range(len(query_tokens)):
            phrase = []
            for end in range(start, len(query_tokens)):
                phrase.append(query_tokens[end])
                candidate = " ".join(phrase)
                if candidate in folded_sentence and len(candidate) > len(best):
                    best = candidate
        if best:
            subject = best
        facts.append({
            "subject": subject[:160], "subject_type": "entity",
            "relation": "source-supported requested detail",
            "object": sentence[:200], "object_type": "statement",
            "quote": sentence, "quote_source_id": source_id,
            "evidence": [{"id": source_id}], "depends_on": None,
        })
    answer = " ".join(f["quote"] for f in facts)
    if not answer or len(answer) > 640:
        return None
    source_ids = list(dict.fromkeys(f["quote_source_id"] for f in facts))
    return {
        "status": "answered", "facts": facts,
        "answer_fact_indices": list(range(len(facts))),
        "operation": "source_bound_multipart", "answer": answer,
        "evidence": [{"id": source_id} for source_id in source_ids],
    }


__all__ = [
    "REASONING_OPERATOR_VERSION",
    "is_explicit_age_comparison",
    "localize_boolean_answer",
    "solve_explicit_age_comparison",
    "solve_explicit_alias_list",
    "solve_bilingual_award_alias",
    "solve_source_bound_multifact",
]
