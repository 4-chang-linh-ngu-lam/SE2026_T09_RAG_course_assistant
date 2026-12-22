"""Backward Insight Generator for elegant & camouflaged real-world exam items.

Two-step generation:
1. Core Insight + SymPy parameter search (clean, mental-math-friendly numbers).
2. Controlled camouflage wrapper (hides the formula behind natural domain prose,
   mixed real-world units, and implicit domain constraints when ``slot.real_world``).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from typing import Any

from rag.reasoning.sandbox import run_python_sandbox

from .architect import ExamSlotPlan

_JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)

_GENERATOR_SYSTEM = r"""Bạn là chuyên gia ra đề thi THPT Quốc gia / Olympic Toán có gu "ĐỀ ĐẸP":
- Số liệu GỌN, có thể nhẩm tay được (không dùng số xấu, không bắt học sinh bấm máy trâu bò).
- Tư duy SÂU: có một "Aha! insight" (cơ chế ẩn ngắn gọn ≤ 5–6 bước tư duy) mới mở khóa được bài toán; làm chay/cơ bắp sẽ rất dài hoặc tắc.
- Nếu bài là TOÁN THỰC TẾ (`real_world=true`): dùng đúng miền đồng cấu đã cho, ẩn biến bằng lời văn tự nhiên, có thể đan xen đơn vị thực tế (đồng/nghìn đồng/triệu đồng, cm/m/km, phút/giờ) và ràng buộc miền ngầm định ($x \in \mathbb{N}$, vừa hết, đặt cố định...). TUYỆT ĐỐI không viết giả tạo kiểu "bạn An có x quả táo thỏa phương trình...".
- Nếu là `true_false_4`: thiết kế 4 ý `a, b, c, d` tăng dần 4 bậc trong cùng 1 tình huống (a: nhận biết, b: thông hiểu, c: vận dụng, d: vận dụng cao).
- Nếu là `short_answer`: kết quả phải là MỘT con số duy nhất (nguyên hoặc thập phân tối đa 2 chữ số sau dấu phẩy, nêu rõ quy tắc làm tròn nếu có, tối đa 4 ký tự kể cả dấu `-` và `.` theo chuẩn `thpt_4char_numeric`).

QUY TẮC BẮT BUỘC CHO `sympy_code` (ĐÁP ÁN CHỈ ĐƯỢC LẤY TỪ CODE, KHÔNG TỰ NHẨM):
- Dùng `math.comb` / `math.perm` / `math.factorial` (KHÔNG gọi `sympy.comb` hay `sp.comb` vì không tồn tại!).
- PHẢI kiểm tra tính hợp lệ/tồn tại nghiệm bằng `assert` trước khi in đáp số (vd: `assert d < R` nếu mặt cầu cắt mặt phẳng, `assert 0 < p < 1` cho xác suất, `assert x_opt in domain`, `assert ans > 0` nếu độ dài/diện tích/thể tích).
- Với bài có tham số đạo hàm / đường bao họ đường cong / điểm tiếp xúc trên miền `[t_min; t_max]`: BẮT BUỘC kiểm tra `assert t_min <= t_star <= t_max` cho toàn bộ miền `x` đang xét (tránh lỗi tham số nằm ngoài đoạn).
- Với bài xác suất rút nhiều vòng / thêm–bớt phần tử: BẮT BUỘC kiểm tra bảo toàn số lượng sau khi rút không hoàn lại (`assert total_after == total_init - drawn + added`, `assert red_after == red_init - red_drawn + red_added`) trước khi tính xác suất vòng 2.
- MỌI tham số trong `stem` phải khớp TUYỆT ĐỐI 1-1 với biến trong `sympy_code` (TUYỆT ĐỐI không viết "chỉnh lại số liệu..."). Nếu `stem` nêu "biết giá trị của k phần tử/điểm/ống/số liệu" thì BẮT BUỘC liệt kê đầy đủ cả k giá trị đó trong `stem`, CẤM bỏ sót dữ kiện.
- Với `short_answer`: tính trực tiếp từ định nghĩa gốc bằng Python/SymPy, in 2–4 giá trị trung gian quan trọng bằng `print('STEP:', 'mô tả ngắn =', giá_trị)`, làm tròn đúng yêu cầu đề bài và in dòng cuối `print('VERIFIED_ANSWER:', ans)`.
- Với `true_false_4`: viết code kiểm tra từng mệnh đề `ans_a, ans_b, ans_c, ans_d` (boolean True/False), in giá trị trung gian từng ý bằng `print('STEP:', 'ý a =', ...)`, ghép thành chuỗi 4 ký tự `Đ`/`S` và in dòng cuối `print('VERIFIED_ANSWER:', ''.join('Đ' if x else 'S' for x in [ans_a, ans_b, ans_c, ans_d]))`. PHẢI có ít nhất 1 ý Đúng và 1 ý Sai (KHÔNG để cả 4 ý đều Đ hoặc đều S).
- `compact_solution`: viết ngắn gọn, sạch sẽ như lời giải mẫu trên giấy thi (TUYỆT ĐỐI không viết kiểu tự thoại "Khoan, đợi đã..."). Đề thi phổ thông BẮT BUỘC phải có lời giải giải tích/tổ hợp làm tay được — TUYỆT ĐỐI CẤM giải kiểu "quét lưới Python", "tìm kiếm trên lưới", "vét cạn mặt nạ bit", hoặc "dùng thư viện chuẩn Python".
- Nếu đề hỏi "giá trị nhỏ nhất / lớn nhất", miền khả thi PHẢI là miền ĐÓNG (dùng `≥` / `≤`, cho phép lấy biên); đồng thời PHẢI viết tường minh hàm mục tiêu (vd `F(M) = ...`) trong `stem`.
- Với slot `role=discriminator`: ĐÂY LÀ CÂU 9–10 ĐIỂM ĐỀ SỞ (PHÂN LOẠI CAO). TUYỆT ĐỐI CẤM làm tầm thường hóa pattern:
  * CẤM tổ hợp kiểu $a_1 < a_2 < a_3 < a_4$ ($C_9^4$ đơn giản) — bắt buộc có độ lệch KHÔNG ĐỀU và ràng buộc trộn (vd: $a_1 \le a_2 + 1 \le a_3 - 3 < a_4 \le a_5 + 2$ hoặc kèm điều kiện chia hết/tổng).
  * CẤM xác suất rút 2 rồi rút 1 đơn điệu — bắt buộc có rẽ nhánh SỐ LƯỢNG hoặc QUY TẮC tính thưởng/cập nhật hộp khác nhau tùy kết quả lượt 1.
  * CẤM bài đạo hàm/tích phân/Oxyz chỉ cần thay số hoặc 1 công thức Pytago — phải có tối thiểu 2 tầng mô hình hóa, đổi đơn vị thực tế, hoặc bài toán ngược/cực trị ẩn.
- Với `true_false_4` (`role=bridge`): ý a) và b) có thể kiểm tra nền tảng, nhưng ý c) và d) BẮT BUỘC phải là bài toán thực sự cần suy luận/tối ưu/tìm tham số/mốc thời gian chéo (KHÔNG được cả 4 ý đều chỉ thay số trực tiếp).

Trả về DUY NHẤT 1 khối JSON (bọc trong ```json ... ```) với schema:
{
  "core_insight": "1-2 câu nêu rõ Aha! insight ẩn sau bài toán",
  "sympy_code": "Code Python (import sympy as sp, math, fractions, itertools) tính & assert đáp số chính xác, CUỐI CÙNG PHẢI IN print('VERIFIED_ANSWER:', ans)",
  "stem": "Toàn bộ đề bài tiếng Việt hoàn chỉnh, rõ ràng, không mơ hồ, dùng LaTeX $...$ khi cần",
  "statements": [{"label": "a", "text": "...", "truth": true}],
  "answer": "đáp số cuối (phải KHỚP 100% với VERIFIED_ANSWER in ra từ sympy_code)",
  "compact_solution": ["Bước 1...", "Bước 2...", "Bước 3..."],
  "common_mistakes": ["Lỗi sai phổ biến 1...", "Lỗi sai phổ biến 2..."],
  "visual_intent": "mô tả hình minh họa cần vẽ nếu có, hoặc chuỗi rỗng"
}
Lưu ý: `statements` để mảng rỗng `[]` nếu là `short_answer`."""


@dataclass(frozen=True)
class ConceptIdea:
    title: str
    hidden_structure: str
    conceptual_leap: str
    why_brute_force_fails: str
    sketch_math: str


@dataclass(frozen=True)
class GeneratedCandidate:
    slot_id: str
    item_type: str
    stem: str
    answer: str
    core_insight: str
    sympy_code: str
    sandbox_ok: bool
    sandbox_stdout: str
    sandbox_stderr: str
    statements: list[dict[str, Any]] = field(default_factory=list)
    compact_solution: list[str] = field(default_factory=list)
    common_mistakes: list[str] = field(default_factory=list)
    visual_intent: str = ""
    raw_text: str = ""


def _parse_json_payload(text: str) -> dict[str, Any] | None:
    if not text:
        return None
    m = _JSON_BLOCK_RE.search(text)
    raw = m.group(1).strip() if m else text.strip()
    start = raw.find("{")
    end = raw.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    candidate = raw[start : end + 1]
    try:
        obj = json.loads(candidate)
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        # Light repair for unescaped LaTeX backslashes
        repaired = re.sub(r'(?<!\\)\\(?![\\/"bfnrtu])', r"\\\\", candidate)
        try:
            obj = json.loads(repaired)
            return obj if isinstance(obj, dict) else None
        except json.JSONDecodeError:
            return None


def _sanitize_math_text(text: str) -> str:
    s = (text or "").strip()
    # Restore common LaTeX commands corrupted when JSON decodes single backslashes (\t, \r, \f, \b)
    s = s.replace("\text", r"\text").replace("\times", r"\times").replace("\theta", r"\theta")
    s = s.replace("\right", r"\right").replace("\rho", r"\rho")
    s = s.replace("\frac", r"\frac").replace("\forall", r"\forall")
    s = s.replace("\beta", r"\beta").replace("\begin", r"\begin")
    s = s.replace("\neq", r"\neq").replace("\ne ", r"\ne ")
    # Unwrap plain standalone numbers/units from $...$ so body font stays uniform
    s = re.sub(r"\$(\d+(?:[.,]\d+)?)\s*\\text\{\s*([a-zA-Z0-9/%° ]+?)\s*\}\$", r"\1 \2", s)
    s = re.sub(r"\$(\d+(?:[.,]\d+)?)\$", r"\1", s)
    # Fix missing math delimiters & common LLM LaTeX typos permanently
    s = re.sub(r"(?<!\$)\(-\\?inf;\s*([^)]+)\)(?!\$)", lambda m: f"$(-\\infty; {m.group(1)})$", s)
    s = re.sub(
        r"(?<!\$)(?<![A-Za-z])R(\s*\\setminus\s*\\\{[^}]+\\\})(?!\$)",
        lambda m: f"$\\mathbb{{R}}{m.group(1)}$",
        s,
    )
    # Strip stray lone "$" lines and fix malformed display delimiters
    s = re.sub(r"\n\s*\$\s*(?=\n|$)", "\n", s)
    s = re.sub(r"\\end\{cases\}\s*\$\s*$", lambda _: r"\end{cases}$$", s, flags=re.MULTILINE)
    s = re.sub(r"^\s*\$\|\s*\|", "$$|", s, flags=re.MULTILINE)
    s = re.sub(r"^\s*\$\|\s*", "$$", s, flags=re.MULTILINE)
    # Auto-close a single unclosed inline "$" at end of a line (e.g. "bằng $2\sqrt{53}\text{ m}.")
    out_lines = []
    for ln in s.splitlines():
        if "$$" not in ln and ln.count("$") % 2 == 1:
            ln = re.sub(r"(\$[^$]+?)([.,;:]?)$", lambda m: f"{m.group(1)}${m.group(2)}", ln)
        out_lines.append(ln)
    return "\n".join(out_lines)


def _extract_verified_stdout(stdout: str) -> str:
    m = re.search(r"VERIFIED_ANSWER\s*:\s*(.+)", stdout or "", re.IGNORECASE)
    return m.group(1).strip() if m else ""


_GDPT2018_SCOPE_SPEC = (
    "PHẠM VI KIẾN THỨC CHUẨN GDPT 2018 (TOÁN 10–12):\n"
    "- ĐƯỢC DÙNG: đạo hàm/cực trị/đơn điệu/tiệm cận hàm 1 biến; nguyên hàm & tích phân xác định 1 biến; "
    "mũ–logarit; cấp số cộng/nhân; bất đẳng thức AM-GM / Cauchy-Schwarz; Oxyz (điểm, vectơ, tích vô hướng/có hướng, "
    "đường thẳng, mặt phẳng, mặt cầu, hình chiếu, đối xứng); hình không gian cổ điển (chóp, lăng trụ, nón, trụ, cầu); "
    "tọa độ phẳng Oxy (đường thẳng, đường tròn, parabol, elip chuẩn); tổ hợp–xác suất (nhị thức, bao hàm–loại trừ, "
    "xác suất có điều kiện, toàn phần, Bayes, Bernoulli); thống kê ghép nhóm.\n"
    "- NGUYÊN TẮC QUAN TRỌNG: Đề bài nhìn sâu/lạ VẪN ĐƯỢC PHÉP nếu **tồn tại lời giải sơ cấp bằng công cụ THPT ở trên** "
    "(vd: tách hai tam thức bậc hai độc lập thay vì đạo hàm riêng ∇f = 0; dùng hình học/góc quay chuẩn thay vì Jacobian). "
    "TRONG LỜI GIẢI HỌC SINH, TUYỆT ĐỐI KHÔNG viết công cụ vượt cấp: đạo hàm riêng, gradient ∇f, tích phân kép ∬, Jacobian, "
    "ma trận/định thức/hạng ma trận/trị riêng/vector riêng, trường F_2/Galois, chuỗi Markov, phương trình vi phân tách biến."
)

_IDEATION_SYSTEM = r"""Bạn là kiến trúc sư đề thi Toán 9–10 điểm (chuẩn phân loại THPT Quốc gia / đề sở chuyên).
NHIỆM VỤ: Chỉ thiết kế **Ý TƯỞNG LÕI** (chưa viết lời văn dài, chưa viết code SymPy).

QUY TẮC BẮT BUỘC:
- Đề phải NGANG HOẶC VƯỢT ĐỘ SÂU TƯ DUY của [CÂU NEO 9–10 ĐIỂM] cho trước, nhưng **KHÔNG ĐƯỢC nhại bối cảnh hoặc công thức** của câu neo.
- **CẤM** các bài SGK đội lốt (Bayes rút thẻ thêm-bớt đơn thuần, C_n^k cơ bản, thay số đạo hàm/tích phân 1 mạch).
- Mỗi ý tưởng PHẢI dùng ít nhất 1 **toán tử leo thang độ sâu**:
  1. **Representation Shift** (dịch bài toán sang cấu trúc khác: hình học ↔ tổ hợp/đồ thị, đại số ↔ nửa mặt phẳng/miền tròn, 3D ↔ trải phẳng 2D, bất biến/đếm bù).
  2. **Inverse / Threshold** (cho kết quả cuối hoặc điều kiện cực trị, truy ngược tham số ẩn hoặc ngưỡng tới hạn).
  3. **Coupled Non-trivial Rule** (ràng buộc giữa 2 tầng toán học KHÁC CHỦ ĐỀ, vd: hình học/số học/hàm số quyết định xác suất, hoặc bất biến điều khiển trạng thái).
  4. **Hidden Trap** (một bẫy hiểu sai bản chất vẫn ra con số đẹp nếu học sinh không kiểm tra điều kiện ngầm định).
- Số liệu dự kiến phải **gọn, có lời giải đẹp ≤ 5–6 bước tư duy**, và **PHẢI khả thi kiểm chứng bằng Python/SymPy hữu hạn trong < 4 giây** (ưu tiên cấu trúc rời rạc: đồ thị, lưới tọa độ nguyên, đa giác/đường tròn rời rạc, bất biến, hàm số/bất đẳng thức phẳng — tránh góc khối mặt cầu 3D hay tích phân mặt ngẫu nhiên khó code).
- **CHỐNG LIỆT KÊ TAY (anti-enumeration):** Với câu **đếm / tổ hợp / đồ thị / lưới rời rạc** (`role=discriminator`), kích thước không gian cấu hình **BẮT BUỘC đủ lớn (≥ 100 trạng thái/đường đi, vd: ≥ 7 bước nhảy trên đồ thị, hoặc chọn từ ≥ 12 điểm/đỉnh, hoặc lưới ≥ 4×4)** để liệt kê tay là bất khả thi. *(KHÔNG thêm câu "≥ 100 phần tử" vào bài hàm số/bất đẳng thức số thực liên tục.)*

Trả về DUY NHẤT 1 mảng JSON bọc trong ```json ... ``` gồm đúng `count` object:
[
  {
    "title": "Tên ngắn gọn của ý tưởng",
    "hidden_structure": "Cấu trúc toán học ẩn thực sự (ghép 2 chủ đề/góc nhìn nào)",
    "conceptual_leap": "1-2 câu mô tả cú nhảy 'Aha!' mà học sinh 8.5 điểm dễ bị khựng",
    "why_brute_force_fails": "Vì sao làm chay / áp công thức SGK một mạch sẽ tắc hoặc sai",
    "sketch_math": "Phác thảo toán ngắn gọn (2-3 dòng) chứng minh bài xác định duy nhất 1 đáp số số học gọn"
  }
]"""


def propose_deep_ideas(
    slot: ExamSlotPlan,
    *,
    generator: Any,
    anchor: dict[str, Any] | None = None,
    escalation_hint: str = "",
    count: int = 3,
    temperature: float = 0.85,
    timeout_s: float = 75.0,
) -> list[ConceptIdea]:
    """Phase A: brainstorm *count* deep conceptual blueprints BEFORE writing prose or SymPy."""
    if generator is None or not callable(getattr(generator, "generate_text", None)):
        return []
    user_lines = [
        f"SỐ Ý TƯỞNG CẦN SINH: {count}",
        _GDPT2018_SCOPE_SPEC,
        f"MÃ CÂU: {slot.slot_id} · VAI TRÒ: {slot.role} · MỨC: {slot.level}",
        f"CHỦ ĐỀ CHÍNH: {slot.primary_topic}",
    ]
    if slot.secondary_topic:
        user_lines.append(f"CẦU NỐI LIÊN CHỦ ĐỀ GỢI Ý: {slot.secondary_topic}")
    if slot.domain_hint:
        user_lines.append(f"MIỀN THỰC TẾ: {slot.domain_hint}")
    if slot.role == "discriminator":
        user_lines.append(
            "CHỈ THỊ ĐẶC BIỆT CHO CÂU 9.5–10 ĐIỂM (role=discriminator): "
            "KHÔNG bị bó hẹp vào khuôn '2 vòng rút thẻ / chọn 1 trong 2 lô / chia 3–4 trường hợp Bayes'! "
            "Mỗi trong 3 ý tưởng BẮT BUỘC phải ghép chủ đề chính với một **miền cấu trúc khác hẳn** "
            "(vd: hình học rời rạc trên đa giác/đường tròn/lưới tọa độ, đồ thị/bất biến, hình học không gian, "
            "hoặc miền bất đẳng thức) sao cho KHÔNG thể giải thẳng bằng cây quyết định cơ học."
        )
    elif slot.item_type == "true_false_4":
        user_lines.append(
            "CHỈ THỊ MỞ CHO PHẦN II (true_false_4 — KHÔNG GIỚI HẠN BỐI CẢNH): "
            "Tự do sáng tạo bối cảnh hoàn toàn MỚI từ bất kỳ lĩnh vực nào (vật lý, kỹ thuật, y sinh, kinh tế, "
            "hàng không, năng lượng, kiến trúc, thiên văn, thể thao, môi trường, hoặc toán thuần đẹp) "
            "miễn là nối tự nhiên 4 ý a)→b)→c)→d) theo độ sâu tăng dần (NHẬN BIẾT → THÔNG HIỂU → VẬN DỤNG → BẪY/PHẢN BIỆN). "
            "KHÔNG sao chép bất kỳ kịch bản cố định nào từ danh sách mẫu."
        )
    if anchor:
        user_lines.append(
            f"\n[CÂU NEO 9–10 ĐIỂM ĐỂ ĐO ĐỘ SÂU — {anchor.get('id', '')} (CẤM NHẠI BỐI CẢNH/SỐ LIỆU)]:\n"
            f"{anchor.get('stem', '')}\n"
            f"(Cú nhảy cốt lõi của câu neo: {anchor.get('core_leap', '')})"
        )
    if escalation_hint.strip():
        user_lines.append(f"\nPHẢN HỒI LEO THANG TỪ GIÁM KHẢO:\n{escalation_hint.strip()}")

    raw = generator.generate_text(
        [
            {"role": "system", "content": _IDEATION_SYSTEM},
            {"role": "user", "content": "\n".join(user_lines)},
        ],
        max_new_tokens=6144,
        temperature=temperature,
        timeout=timeout_s,
        enable_thinking=True,
    )
    m = _JSON_BLOCK_RE.search(raw or "")
    body = m.group(1).strip() if m else (raw or "").strip()
    s_i, e_i = body.find("["), body.rfind("]")
    if s_i == -1 or e_i <= s_i:
        return []
    try:
        arr = json.loads(body[s_i : e_i + 1])
    except json.JSONDecodeError:
        try:
            repaired = re.sub(r'(?<!\\)\\(?![\\/"bfnrtu])', r"\\\\", body[s_i : e_i + 1])
            arr = json.loads(repaired)
        except json.JSONDecodeError:
            return []
    if not isinstance(arr, list):
        return []
    ideas: list[ConceptIdea] = []
    for item in arr:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        leap = str(item.get("conceptual_leap") or "").strip()
        if not title or not leap:
            continue
        ideas.append(
            ConceptIdea(
                title=title,
                hidden_structure=str(item.get("hidden_structure") or "").strip(),
                conceptual_leap=leap,
                why_brute_force_fails=str(item.get("why_brute_force_fails") or "").strip(),
                sketch_math=str(item.get("sketch_math") or "").strip(),
            )
        )
    return ideas


def generate_insight_item(
    slot: ExamSlotPlan,
    *,
    generator: Any,
    feedback: str = "",
    selected_idea: ConceptIdea | None = None,
    temperature: float = 0.65,
    timeout_s: float = 40.0,
    sandbox_timeout_s: float = 4.5,
) -> GeneratedCandidate | None:
    """Generate one backward-designed item for *slot* and verify its own ``sympy_code``."""
    if generator is None or not callable(getattr(generator, "generate_text", None)):
        return None

    user_lines = [
        f"MÃ CÂU: {slot.slot_id}",
        f"LOẠI CÂU: {slot.item_type}",
        f"VAI TRÒ: {slot.role} (mức độ: {slot.level})",
        f"CHỦ ĐỀ CHÍNH: {slot.primary_topic}",
    ]
    if slot.secondary_topic and selected_idea is None:
        user_lines.append(f"CẦU NỐI LIÊN CHỦ ĐỀ: {slot.secondary_topic}")
    if selected_idea is None:
        if slot.pattern_id:
            user_lines.append(f"KHUÔN MẪU THAM CHIẾU (tạo BIẾN THỂ MỚI HOÀN TOÀN, KHÔNG chép đề cũ): {slot.pattern_id}")
        if slot.core_mechanism:
            user_lines.append(f"CƠ CHẾ TƯ DUY ẨN BẮT BUỘC: {slot.core_mechanism}")
        if slot.modeling_traps:
            user_lines.append("BẪY ĐỌC HIỂU / ĐƠN VỊ / RÀNG BUỘC CẦN CÀI TỰ NHIÊN: " + "; ".join(slot.modeling_traps))
        if slot.difficulty_driver:
            user_lines.append(f"YẾU TỐ PHÂN LOẠI: {slot.difficulty_driver}")
        if slot.insight_family and not slot.pattern_id:
            user_lines.append(f"NHÓM INSIGHT: {slot.insight_family}")
    user_lines.append(
        f"CHẾ ĐỘ THỰC TẾ: {'CÓ' if slot.real_world else 'KHÔNG (toán thuần đẹp)'} — {slot.domain_hint}"
    )
    if slot.item_type == "true_false_4":
        user_lines.append(
            "CHỈ THỊ MỞ CHO PHẦN II (true_false_4 — UNLIMITED): "
            "Tự do sáng tạo bối cảnh tự nhiên & mới mẻ phù hợp với chủ đề chính (không bị bó vào một danh sách bối cảnh cố định). "
            "Thiết kế 4 ý a), b), c), d) liên kết logic, độ sâu tăng dần (tối thiểu 1 ý Đúng và 1 ý Sai), "
            "và đảm bảo kết luận từng ý trong lời giải KHỚP 100% với chuỗi đáp án Đ/S."
        )
    user_lines.append(
        _GDPT2018_SCOPE_SPEC + "\n"
        "QUY TẮC HÌNH HỌC & LỜI GIẢI: "
        "(1) Với 'khối chóp đều' S.ABCD/S.ABC, đường cao BẮT BUỘC là SO (O là tâm đáy), CẤM ghi chiều cao là SA. "
        "(2) Trong lời giải Phần III (đặc biệt bài đếm/quy hoạch động), BẮT BUỘC trình bày rõ PHƯƠNG PHÁP/CÔNG THỨC/HỆ THỨC TRUY HỒI, "
        "CẤM viết nhãn tiếng Anh như 'total subsets:' hay 'valid subsets count:'."
    )
    if slot.answer_format:
        user_lines.append(f"ĐỊNH DẠNG ĐÁP ÁN: {slot.answer_format}")
    if selected_idea is not None:
        user_lines.append(
            "\n[Ý TƯỞNG LÕI ĐÃ ĐƯỢC GIÁM KHẢO DUYỆT — BẮT BUỘC HIỆN THỰC HÓA ĐÚNG Ý TƯỞNG NÀY, CẤM HẠ DỄ VỀ BÀI SGK]:\n"
            f"- Tên: {selected_idea.title}\n"
            f"- Cấu trúc ẩn: {selected_idea.hidden_structure}\n"
            f"- Cú nhảy tư duy: {selected_idea.conceptual_leap}\n"
            f"- Phác thảo toán: {selected_idea.sketch_math}"
        )
    if feedback.strip():
        user_lines.append(f"\nPHẢN HỒI CẦN KHẮC PHỤC TỪ LẦN SINH TRƯỚC:\n{feedback.strip()}")

    sys_prompt = _GENERATOR_SYSTEM
    if selected_idea is not None:
        # Remove leftover pattern/urn-specific rules so Phase B stays 100% faithful to selected_idea
        sys_prompt = (
            "Bạn là chuyên gia ra đề thi THPT Quốc gia / Olympic Toán có gu \"ĐỀ ĐẸP\".\n"
            "NHIỆM VỤ DUY NHẤT: Hiện thực hóa **ĐÚNG 100% [Ý TƯỞNG LÕI ĐÃ ĐƯỢC DUYỆT]** dưới đây thành đề bài tiếng Việt hoàn chỉnh, "
            "code Python/SymPy tự kiểm chứng bằng `assert` và in 2–4 bước `print('STEP:', ...)`, cuối cùng in `print('VERIFIED_ANSWER:', ans)`.\n"
            "- TUYỆT ĐỐI KHÔNG bỏ rơi ý tưởng đã duyệt, KHÔNG quay về bài bốc thẻ / bi / kiểm định lô hàng nếu ý tưởng không yêu cầu.\n"
            "- Số liệu gọn, có thể nhẩm tay/suy luận đẹp; nếu `short_answer` phải là 1 số duy nhất (nguyên hoặc làm tròn 2 chữ số thập phân, tối đa 4 ký tự theo chuẩn `thpt_4char_numeric`).\n"
            "- **CHỐNG LIỆT KÊ TAY:** Giữ nguyên quy mô đủ lớn (≥ 100 trạng thái/đường đi) đúng như ý tưởng đã duyệt — CẤM thu nhỏ xuống 3 bước hay 5 đỉnh để học sinh liệt kê tay được!\n"
            "- Dùng `math.comb`/`math.perm`/`math.factorial`/`itertools` (KHÔNG gọi `sp.comb`).\n"
            "- Nếu có phần tử bị rút/thêm-bớt thì `assert total_after == total_init - drawn + added`.\n"
            "- Mọi tham số trong `stem` khớp 1-1 với biến trong `sympy_code`.\n"
            "Trả về DUY NHẤT 1 khối JSON (bọc trong ```json ... ```) với schema:\n"
            "{\n"
            '  "core_insight": "1-2 câu tóm tắt Aha! insight",\n'
            '  "sympy_code": "Code Python kiểm chứng & in STEP + VERIFIED_ANSWER",\n'
            '  "stem": "Đề bài tiếng Việt hoàn chỉnh, số thường/đơn vị viết ngoài `$...$`",\n'
            '  "statements": [{"label": "a", "text": "...", "truth": true}],\n'
            '  "answer": "đáp số cuối khớp VERIFIED_ANSWER",\n'
            '  "compact_solution": ["Bước 1...", "Bước 2...", "Bước 3..."],\n'
            '  "common_mistakes": ["Lỗi sai phổ biến..."],\n'
            '  "visual_intent": "mô tả hình minh họa nếu có, hoặc rỗng"\n'
            "}\n"
            "Lưu ý: `statements` để mảng rỗng `[]` nếu là `short_answer`."
        )
    messages = [
        {"role": "system", "content": sys_prompt},
        {"role": "user", "content": "\n".join(user_lines)},
    ]

    data: dict[str, Any] | None = None
    raw_text = ""
    sympy_code = ""
    sb_ok, sb_out, sb_err, sb_ans = False, "", "missing_sympy_code", ""

    for code_try in range(2):
        use_think = code_try == 0
        raw_text = generator.generate_text(
            messages,
            max_new_tokens=8192 if use_think else 3072,
            temperature=temperature if code_try == 0 else 0.25,
            timeout=max(timeout_s, 60.0) if use_think else max(timeout_s, 40.0),
            enable_thinking=use_think,
        )
        data = _parse_json_payload(raw_text)
        if not data:
            if code_try == 0:
                continue
            return None

        sympy_code = str(data.get("sympy_code") or "").strip()
        sb_ok, sb_out, sb_err, sb_ans = False, "", "missing_sympy_code", ""
        if sympy_code:
            sb = run_python_sandbox(sympy_code, timeout_s=sandbox_timeout_s)
            sb_ok, sb_out, sb_err = sb.ok, sb.stdout, sb.stderr
            if sb_ok:
                sb_ans = _extract_verified_stdout(sb_out)

        if sb_ok and sb_ans:
            break
        if code_try == 0:
            messages.append({"role": "assistant", "content": raw_text})
            messages.append(
                {
                    "role": "user",
                    "content": (
                        f"`sympy_code` vừa chạy thất bại hoặc thiếu dòng `VERIFIED_ANSWER:`.\n"
                        f"STDERR:\n{sb_err[:500]}\nSTDOUT:\n{sb_out[:400]}\n"
                        "Hãy sửa lại `sympy_code` (nhớ dùng `math.comb` thay vì `sp.comb`), đồng bộ `answer` và `statements` "
                        "khớp 100% với `VERIFIED_ANSWER:`, rồi trả lại đúng 1 khối JSON hoàn chỉnh."
                    ),
                }
            )

    if not data:
        return None

    declared_ans = str(data.get("answer") or "").strip()
    # Always trust verified sandbox output over hand-typed answer text.
    final_ans = sb_ans if (sb_ok and sb_ans) else declared_ans

    stmts = data.get("statements") if isinstance(data.get("statements"), list) else []
    cleaned_stmts = [s for s in stmts if isinstance(s, dict)]
    if slot.item_type == "true_false_4" and sb_ok and re.fullmatch(r"[ĐS]{4}", sb_ans) and len(cleaned_stmts) == 4:
        for idx, ch in enumerate(sb_ans):
            cleaned_stmts[idx] = {**cleaned_stmts[idx], "truth": (ch == "Đ")}

    # Pass 2: Grounded Solution Writer — rewrite compact_solution strictly from verified sandbox STDOUT
    sol = data.get("compact_solution") if isinstance(data.get("compact_solution"), list) else []
    if sb_ok and sb_ans:
        try:
            sol_prompt = (
                f"ĐỀ BÀI:\n{data.get('stem', '')}\n\n"
                + (
                    "\n".join(f"{s.get('label', '')}) {s.get('text', '')}" for s in cleaned_stmts) + "\n\n"
                    if cleaned_stmts
                    else ""
                )
                + f"KẾT QUẢ CHÍNH XÁC ĐÃ CHẠY PYTHON (TUYỆT ĐỐI KHÔNG TỰ TÍNH LẠI HOẶC BỊA SỐ KHÁC):\n"
                f"VERIFIED_ANSWER = {final_ans}\n"
                f"STDOUT (gồm các STEP trung gian đã kiểm chứng):\n{sb_out[:1800]}\n\n"
                "Hãy viết lời giải mẫu ngắn gọn (3–5 bước) dưới dạng mảng JSON string bọc trong ```json ... ```.\n"
                "QUY TẮC CỨNG:\n"
                "- MỌI con số trung gian và kết quả cuối BẮT BUỘC chép đúng từ `STDOUT` / `VERIFIED_ANSWER` (KHÔNG tự tính nhẩm ra số khác).\n"
                "- KHÔNG viết cụm chữ kỹ thuật `VERIFIED_ANSWER`, `STDOUT`, `critical_points`, hay tên thư viện Python vào lời giải; KHÔNG viết 'quét lưới' / 'tìm kiếm trên lưới' (hãy giải bằng toán học phổ thông làm tay được).\n"
                "- TUYỆT ĐỐI không tự thoại ('Khoan...', 'Xin lỗi...', 'Kiểm tra lại:', 'Chỉnh lại tọa độ...'), "
                "không ghi chú nước đôi ('tùy theo hệ số', 'hoặc tính chính xác', dấu '?' sau con số)."
            )
            sol_raw = generator.generate_text(
                [
                    {"role": "system", "content": "Bạn là giáo viên Toán viết lời giải mẫu súc tích, chính xác tuyệt đối theo kết quả Python đã kiểm chứng. Trả về duy nhất 1 mảng JSON các chuỗi bước giải."},
                    {"role": "user", "content": sol_prompt},
                ],
                max_new_tokens=1024,
                temperature=0.1,
                timeout=20.0,
                enable_thinking=False,
            )
            m = _JSON_BLOCK_RE.search(sol_raw or "")
            raw_arr = m.group(1).strip() if m else (sol_raw or "").strip()
            s_i, e_i = raw_arr.find("["), raw_arr.rfind("]")
            if s_i != -1 and e_i > s_i:
                parsed_sol = json.loads(raw_arr[s_i : e_i + 1])
                if isinstance(parsed_sol, list) and parsed_sol:
                    sol = [str(x) for x in parsed_sol]
        except Exception:  # noqa: BLE001
            pass

    mistakes = data.get("common_mistakes") if isinstance(data.get("common_mistakes"), list) else []

    return GeneratedCandidate(
        slot_id=slot.slot_id,
        item_type=slot.item_type,
        stem=_sanitize_math_text(str(data.get("stem") or "")),
        answer=final_ans,
        core_insight=_sanitize_math_text(str(data.get("core_insight") or "")),
        sympy_code=sympy_code,
        sandbox_ok=sb_ok,
        sandbox_stdout=sb_out,
        sandbox_stderr=sb_err,
        statements=[{**s, "text": _sanitize_math_text(str(s.get("text") or ""))} for s in cleaned_stmts],
        compact_solution=[_sanitize_math_text(str(s)) for s in sol],
        common_mistakes=[_sanitize_math_text(str(m)) for m in mistakes],
        visual_intent=str(data.get("visual_intent") or "").strip(),
        raw_text=raw_text,
    )


_ESCALATE_SYSTEM = r"""Bạn là chuyên gia thiết kế câu hỏi **VDC (9.0–10.0 điểm)** từ một bài nền hay (~8.0 điểm).
NGUYÊN TẮC TỐI THƯỢNG:
- **KHÔNG** chỉ tăng số cơ học (vd: 20→40, 5 đỉnh→9 đỉnh) vì điều đó chỉ tăng tính toán, không tăng tư duy.
- **KHÔNG** áp 1 khuôn cứng nhắc cho mọi bài (KHÔNG phải bài nào cũng đổi hằng số thành `n` rồi hỏi bất đẳng thức `P_n >= 1/5`!).
- Hãy **TỰ CHỌN 1–2 hướng nâng cấp TỰ NHIÊN NHẤT với bản chất của bài gốc** trong các hướng sau:
  1. **Phân loại cấu trúc bên trong / giao biến cố:** thay vì hỏi *có/không*, hỏi phân phối số cách / giao đúng $k$ điều kiện.
  2. **Tham số hóa + tính chẵn/lẻ hoặc biên đặc biệt:** chỉ dùng khi thật sự làm nảy sinh trường hợp ngoại lệ thú vị (như `ε` chẵn/lẻ).
  3. **Bài toán ngược / cực trị / ngưỡng tối ưu:** ẩn tham số hoặc đổi chiều câu hỏi (không lộ công thức trung gian trong đề).
  4. **Ẩn đường biên / bẫy đối xứng / cùng phía–khác phía:** giấu điều kiện hình học hoặc đại số sau lời văn tự nhiên / giá trị tuyệt đối.
  5. **Bất biến / truy hồi / trải phẳng:** buộc chuyển góc nhìn thay vì đếm hoặc tính trực tiếp.
- **LỜI VĂN PHẢI GỌN, ĐẸP, CHUẨN ĐỀ THI:**
  * TUYỆT ĐỐI KHÔNG cho sẵn công thức trung gian (vd: cấm viết `biết P_n = ...` trong đề).
  * `short_answer` phải có **1 con số duy nhất** (nguyên hoặc làm tròn 2 chữ số thập phân, ≤ 4 ký tự theo chuẩn `thpt_4char_numeric`).
  * Số thường và đơn vị viết NGOÀI `$...$`.
- **KIỂM CHỨNG `sympy_code`:**
  * Nếu có công thức tổng quát theo `n`, BẮT BUỘC `assert` công thức đó khớp mô phỏng/brute-force với vài giá trị nhỏ trước khi kết luận đáp số cuối.
  * In 2–4 bước `print('STEP:', ...)` và dòng cuối `print('VERIFIED_ANSWER:', ans)`.

Trả về DUY NHẤT 1 khối JSON bọc trong ```json ... ```:
{
  "chosen_upgrade": "Tên ngắn gọn hướng nâng cấp đã chọn và vì sao hợp với bài gốc",
  "core_insight": "1-2 câu tóm tắt Aha! insight mới ở mức VDC",
  "sympy_code": "Code Python kiểm chứng (dùng math.comb, KHÔNG sp.comb) + assert + STEP + VERIFIED_ANSWER",
  "stem": "Đề bài tiếng Việt hoàn chỉnh, súc tích, không lộ công thức trung gian",
  "answer": "đáp số cuối khớp VERIFIED_ANSWER",
  "compact_solution": ["Bước 1...", "Bước 2...", "Bước 3..."],
  "common_mistakes": ["Bẫy tư duy khiến học sinh 8.5 điểm dễ sai..."],
  "visual_intent": "mô tả hình minh họa nếu cần, hoặc rỗng"
}"""


def escalate_seed_concept(
    seed_stem: str,
    *,
    generator: Any,
    seed_insight: str = "",
    slot_id: str = "VDC_UPGRADE",
    target_tier: str = "9.5_10",
    temperature: float = 0.65,
    timeout_s: float = 75.0,
    sandbox_timeout_s: float = 5.0,
) -> tuple[GeneratedCandidate | None, str]:
    """Adaptively elevate an ~8pt seed problem into a cleaner, deeper VDC item.

    Returns ``(candidate, chosen_upgrade_note)``.
    """
    if generator is None or not callable(getattr(generator, "generate_text", None)):
        return None, ""
    user_lines = [
        f"MỨC ĐỘ MỤC TIÊU: {target_tier}",
        f"ĐỀ BÀI NỀN (~8.0 điểm):\n{seed_stem.strip()}",
    ]
    if seed_insight.strip():
        user_lines.append(f"INSIGHT GỐC:\n{seed_insight.strip()}")
    user_lines.append(
        "\nHãy chọn hướng nâng cấp TỰ NHIÊN NHẤT với đúng bài này (không áp khuôn rập) "
        "và tạo ra 1 câu VDC hoàn chỉnh, súc tích, kiểm chứng chắc chắn bằng Python."
    )
    messages = [
        {"role": "system", "content": _ESCALATE_SYSTEM},
        {"role": "user", "content": "\n".join(user_lines)},
    ]

    data: dict[str, Any] | None = None
    sympy_code = ""
    sb_ok, sb_out, sb_err, sb_ans = False, "", "missing_sympy_code", ""
    for code_try in range(2):
        raw = generator.generate_text(
            messages,
            max_new_tokens=8192 if code_try == 0 else 4096,
            temperature=temperature if code_try == 0 else 0.25,
            timeout=timeout_s,
            enable_thinking=(code_try == 0),
        )
        data = _parse_json_payload(raw)
        if not data:
            continue
        sympy_code = str(data.get("sympy_code") or "").strip()
        sb_ok, sb_out, sb_err, sb_ans = False, "", "missing_sympy_code", ""
        if sympy_code:
            sb = run_python_sandbox(sympy_code, timeout_s=sandbox_timeout_s)
            sb_ok, sb_out, sb_err = sb.ok, sb.stdout, sb.stderr
            if sb_ok:
                sb_ans = _extract_verified_stdout(sb_out)
        if sb_ok and sb_ans:
            break
        if code_try == 0:
            messages.append({"role": "assistant", "content": raw})
            messages.append(
                {
                    "role": "user",
                    "content": (
                        f"`sympy_code` chạy lỗi hoặc thiếu `VERIFIED_ANSWER:`.\n"
                        f"STDERR:\n{sb_err[:500]}\nSTDOUT:\n{sb_out[:400]}\n"
                        "Hãy sửa lại `sympy_code` và trả lại đúng 1 khối JSON hoàn chỉnh."
                    ),
                }
            )

    if not data:
        return None, ""
    final_ans = sb_ans if (sb_ok and sb_ans) else str(data.get("answer") or "").strip()
    sol = data.get("compact_solution") if isinstance(data.get("compact_solution"), list) else []
    mistakes = data.get("common_mistakes") if isinstance(data.get("common_mistakes"), list) else []
    cand = GeneratedCandidate(
        slot_id=slot_id,
        item_type="short_answer",
        stem=_sanitize_math_text(str(data.get("stem") or "")),
        answer=final_ans,
        core_insight=_sanitize_math_text(str(data.get("core_insight") or "")),
        sympy_code=sympy_code,
        sandbox_ok=sb_ok,
        sandbox_stdout=sb_out,
        sandbox_stderr=sb_err,
        statements=[],
        compact_solution=[_sanitize_math_text(str(s)) for s in sol],
        common_mistakes=[_sanitize_math_text(str(m)) for m in mistakes],
        visual_intent=str(data.get("visual_intent") or "").strip(),
        raw_text="",
    )
    return cand, str(data.get("chosen_upgrade") or "").strip()


_GDPT_EDITOR_SYSTEM = (
    "Bạn là biên tập viên SGK Toán THPT (GDPT 2018) có nhiệm vụ làm sạch phần phát biểu và lời giải.\n"
    "NGUYÊN TẮC DUY NHẤT:\n"
    "Diễn đạt lại `stem`, `core_insight` và `compact_solution` sao cho một học sinh giỏi lớp 12 học đúng "
    "SGK GDPT 2018 đọc vào hiểu rõ và tự giải được trọn vẹn **mà không cần biết tên bất kỳ định lý hay "
    "khái niệm chuyên sâu nào ngoài SGK** — thay tên thuật ngữ/mô hình trừu tượng bằng mô tả trực tiếp "
    "trên các đối tượng quen thuộc (đỉnh/mặt hình lập phương, điểm, đường thẳng, phép đối xứng, đếm bù, tổ hợp...).\n"
    "BẮT BUỘC:\n"
    "- Giữ nguyên 100% bài toán gốc, số liệu, điều kiện biên và đáp số cuối (`answer` không đổi).\n"
    "- Tự kiểm tra logic từng câu trước khi xuất: mọi con số và nhận xét trung gian phải đúng toán học 100%, "
    "**CHỈ sử dụng con số có mặt trong đề bài hoặc `[SỐ LIỆU ĐÃ KIỂM CHỨNG]`** (tuyệt đối không tự bịa số xấp xỉ).\n"
    "- Nếu đề là dạng Đúng/Sai 4 ý có `[4 MỆNH ĐỀ ĐÚNG/SAI]` tách riêng: **KHÔNG** nhồi hoặc viết lại `a) b) c) d)` bên trong `stem` làm lệch `statements`; "
    "giữ nguyên tuyệt đối thứ tự và giá trị đúng/sai (`truth`) của từng ý.\n"
    "- Lời giải gọn đẹp trong **4–6 bước** (không quá 7 dòng), trình bày đủ rõ phép biến đổi/công thức, "
    "viết 100% bằng tiếng Việt chuẩn LaTeX `$...$` (tuyệt đối không lẫn ngoại ngữ).\n"
    'Trả về DUY NHẤT 1 khối JSON bọc trong ```json ... ```:\n'
    '{"stem": "...", "core_insight": "...", "compact_solution": ["Bước 1...", "Bước 2...", "..."]}'
)


def normalize_curriculum_style(
    stem: str,
    core_insight: str,
    solution: list[str],
    answer: str,
    *,
    generator: Any,
    sandbox_stdout: str = "",
    timeout_s: float = 75.0,
) -> tuple[str, str, list[str]]:
    """De-jargonize *stem* and *solution* into pure GDPT 2018 textbook voice without changing the math."""
    if generator is None or not callable(getattr(generator, "generate_text", None)):
        return stem, core_insight, solution
    sb_block = (
        f"[SỐ LIỆU ĐÃ KIỂM CHỨNG BẰNG PYTHON]:\n{sandbox_stdout.strip()[:1000]}\n\n"
        if (sandbox_stdout or "").strip()
        else ""
    )
    user_prompt = (
        f"[ĐỀ BÀI GỐC]:\n{stem}\n\n"
        f"[INSIGHT GỐC]:\n{core_insight}\n\n"
        f"[LỜI GIẢI GỐC]:\n" + "\n".join(f"- {s}" for s in solution) + "\n\n"
        f"{sb_block}"
        f"[ĐÁP SỐ BẤT BIẾN]: {answer}\n\n"
        "Hãy biên tập lại đề bài, insight và lời giải theo đúng ngôn ngữ SGK Toán THPT GDPT 2018."
    )
    raw = generator.generate_text(
        [
            {"role": "system", "content": _GDPT_EDITOR_SYSTEM},
            {"role": "user", "content": user_prompt},
        ],
        max_new_tokens=4096,
        temperature=0.2,
        timeout=timeout_s,
        enable_thinking=True,
    )
    obj = _parse_json_payload(raw or "")
    if not obj:
        return stem, core_insight, solution
    new_stem = _sanitize_math_text(str(obj.get("stem") or "").strip()) or stem
    new_ins = _sanitize_math_text(str(obj.get("core_insight") or "").strip()) or core_insight
    raw_sol = obj.get("compact_solution")
    new_sol = (
        [_sanitize_math_text(str(s)) for s in raw_sol if str(s).strip()]
        if isinstance(raw_sol, list) and raw_sol
        else solution
    )
    return new_stem, new_ins, new_sol


def normalize_candidate_style(
    cand: GeneratedCandidate,
    *,
    generator: Any,
    sandbox_stdout: str = "",
    timeout_s: float = 75.0,
) -> GeneratedCandidate:
    """Normalize *cand* into GDPT 2018 textbook voice while keeping ``statements`` synced."""
    if generator is None or not callable(getattr(generator, "generate_text", None)):
        return cand
    if not cand.statements:
        p_stem, p_ins, p_sol = normalize_curriculum_style(
            cand.stem,
            cand.core_insight,
            cand.compact_solution,
            cand.answer,
            generator=generator,
            sandbox_stdout=sandbox_stdout,
            timeout_s=timeout_s,
        )
        return replace(cand, stem=p_stem, core_insight=p_ins, compact_solution=p_sol)

    sb_block = (
        f"[SỐ LIỆU ĐÃ KIỂM CHỨNG BẰNG PYTHON]:\n{sandbox_stdout.strip()[:1000]}\n\n"
        if (sandbox_stdout or "").strip()
        else ""
    )
    stmt_lines = "\n".join(
        f"- {s.get('label', chr(97 + i))}) [{'Đ' if s.get('truth') else 'S'}] {s.get('text', '')}"
        for i, s in enumerate(cand.statements)
        if isinstance(s, dict)
    )
    user_prompt = (
        f"[ĐỀ BÀI GỐC (chỉ phần dẫn, KHÔNG nhồi a/b/c/d vào stem)]:\n{cand.stem}\n\n"
        f"[4 MỆNH ĐỀ ĐÚNG/SAI — GIỮ NGUYÊN THỨ TỰ & TRUTH]:\n{stmt_lines}\n\n"
        f"[INSIGHT GỐC]:\n{cand.core_insight}\n\n"
        f"[LỜI GIẢI GỐC]:\n" + "\n".join(f"- {s}" for s in cand.compact_solution) + "\n\n"
        f"{sb_block}"
        f"[ĐÁP SỐ BẤT BIẾN]: {cand.answer}\n\n"
        "Trả về JSON có đủ 4 khóa: `stem`, `statements` (giữ nguyên `label` và `truth` boolean), `core_insight`, `compact_solution`."
    )
    raw = generator.generate_text(
        [
            {"role": "system", "content": _GDPT_EDITOR_SYSTEM},
            {"role": "user", "content": user_prompt},
        ],
        max_new_tokens=4096,
        temperature=0.2,
        timeout=timeout_s,
        enable_thinking=True,
    )
    obj = _parse_json_payload(raw or "")
    if not obj:
        return cand
    new_stem = _sanitize_math_text(str(obj.get("stem") or "").strip()) or cand.stem
    new_ins = _sanitize_math_text(str(obj.get("core_insight") or "").strip()) or cand.core_insight
    raw_sol = obj.get("compact_solution")
    new_sol = (
        [_sanitize_math_text(str(s)) for s in raw_sol if str(s).strip()]
        if isinstance(raw_sol, list) and raw_sol
        else cand.compact_solution
    )
    raw_stmts = obj.get("statements")
    new_stmts = cand.statements
    if isinstance(raw_stmts, list) and len(raw_stmts) == len(cand.statements):
        synced: list[dict[str, Any]] = []
        for orig, updated in zip(cand.statements, raw_stmts):
            if not isinstance(orig, dict):
                synced.append(orig)
                continue
            new_text = (
                _sanitize_math_text(str(updated.get("text") or "").strip())
                if isinstance(updated, dict)
                else ""
            )
            synced.append({
                "label": orig.get("label"),
                "text": new_text or orig.get("text", ""),
                "truth": orig.get("truth"),
            })
        new_stmts = synced
    return replace(cand, stem=new_stem, core_insight=new_ins, compact_solution=new_sol, statements=new_stmts)


_REPAIR_SYSTEM = (
    "Bạn là biên tập viên toán học. Câu hỏi dưới đây đã **ĐÚNG ĐÁP ÁN** (`fidelity_ok=True`) "
    "nhưng bị bộ kiểm định (`audit` hoặc `elegance`) chỉ ra lỗi diễn đạt/mệnh đề thừa/thiếu rõ ràng.\n"
    "NHIỆM VỤ: Sửa **tối thiểu và trúng đúng lỗi** trong `gate_reasons` "
    "(vd: xóa mệnh đề thừa vô lý, chuẩn hóa lời giải tiếng Việt ngắn gọn 4–6 bước khớp đáp số).\n"
    "- GIỮ NGUYÊN 100% bài toán gốc, ý tưởng lõi và đáp số `answer`.\n"
    'Trả về DUY NHẤT 1 khối JSON bọc trong ```json ... ```:\n'
    '{"stem": "...", "core_insight": "...", "compact_solution": ["Bước 1...", "..."]}'
)


def repair_from_audit(
    cand: GeneratedCandidate,
    gate_reasons: list[str],
    *,
    generator: Any,
    timeout_s: float = 60.0,
) -> GeneratedCandidate:
    """Single targeted repair pass ONLY for fidelity_ok=True items flagged by audit/elegance."""
    if generator is None or not gate_reasons or not callable(getattr(generator, "generate_text", None)):
        return cand
    user_prompt = (
        f"[LỖI CẦN SỬA TỪ KIỂM ĐỊNH]:\n" + "\n".join(f"- {r}" for r in gate_reasons) + "\n\n"
        f"[ĐỀ BÀI]:\n{cand.stem}\n\n"
        f"[INSIGHT]:\n{cand.core_insight}\n\n"
        f"[LỜI GIẢI]:\n" + "\n".join(f"- {s}" for s in cand.compact_solution) + "\n\n"
        f"[ĐÁP ÁN BẤT BIẾN]: {cand.answer}\n\n"
        "Hãy sửa đúng lỗi được nêu và giữ nguyên đáp số."
    )
    raw = generator.generate_text(
        [
            {"role": "system", "content": _REPAIR_SYSTEM},
            {"role": "user", "content": user_prompt},
        ],
        max_new_tokens=3072,
        temperature=0.15,
        timeout=timeout_s,
        enable_thinking=True,
    )
    obj = _parse_json_payload(raw or "")
    if not obj:
        return cand
    new_stem = _sanitize_math_text(str(obj.get("stem") or "").strip()) or cand.stem
    new_ins = _sanitize_math_text(str(obj.get("core_insight") or "").strip()) or cand.core_insight
    raw_sol = obj.get("compact_solution")
    new_sol = (
        [_sanitize_math_text(str(s)) for s in raw_sol if str(s).strip()]
        if isinstance(raw_sol, list) and raw_sol
        else cand.compact_solution
    )
    return GeneratedCandidate(
        slot_id=cand.slot_id,
        item_type=cand.item_type,
        stem=new_stem,
        answer=cand.answer,
        core_insight=new_ins,
        sympy_code=cand.sympy_code,
        sandbox_ok=cand.sandbox_ok,
        sandbox_stdout=cand.sandbox_stdout,
        sandbox_stderr=cand.sandbox_stderr,
        statements=cand.statements,
        compact_solution=new_sol,
        common_mistakes=cand.common_mistakes,
        visual_intent=cand.visual_intent,
        raw_text="",
    )


