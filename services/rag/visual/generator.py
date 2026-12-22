"""Two-Phase Visual Coder Agent: converts a visual_brief + SymPy facts into a safe interactive widget."""
from __future__ import annotations

import json
import re
from typing import Any

from rag.visual.spec import (
    VisualKind,
    VisualWidgetPayload,
    build_sandbox_html,
    render_variation_table_html,
    validate_visual_code_safety,
)

_VISUAL_CODER_SYSTEM = r"""Bạn là Visual Coder cho gia sư AI Lumi (Toán, Lý, Hóa, Khoa học, Tin học THPT/THCS).
Nhiệm vụ: sinh MỘT đối tượng JSON hợp lệ (không bọc markdown ```) để dựng hình minh họa tương tác trực quan chạy trong iframe sandbox:
{
  "title": "Tiêu đề ngắn gọn tiếng Việt (<= 80 ký tự)",
  "kind": "plot_2d" | "geometry_2d" | "sandbox_html",
  "include_jsxgraph": true | false,
  "height": 340,
  "body_html": "HTML gọn đặt trong <body> (slider tham số trong div.controls + div#jxgbox hoặc canvas)",
  "script_js": "Mã JS thuần chạy ngay (dùng JXG.JSXGraph.initBoard('jxgbox', ...) nếu include_jsxgraph=true, hoặc Canvas 2D/SVG)",
  "caption": "1 câu CỰC NGẮN (<= 110 ký tự) chỉ dẫn học sinh quan sát hoặc kéo thanh trượt gì (dùng $...$ nếu có ký hiệu toán, KHÔNG viết lời giải hay đáp số)"
}

QUY TẮC BẮT BUỘC:
1. Nếu là đồ thị hàm số (có hoặc không có tham số m) hoặc hình học phẳng (đường tròn, tiếp tuyến, đường phụ, giao điểm):
   - Đặt include_jsxgraph = true, body_html có <div id="jxgbox"></div> (và div.controls với <input type="range"> nếu có tham số m).
   - Dùng `var board = JXG.JSXGraph.initBoard('jxgbox', {boundingbox:[-6,6,6,-6], axis:true, showCopyright:false, showNavigation:false});`.
   - ĐÃ CÓ SẴN helper `LumiPlot` trong trang — BẮT BUỘC ưu tiên dùng để tránh lỗi cú pháp JSXGraph:
     + `LumiPlot.func(board, function(x){ return ...; }, xMin, xMax, '#0284c7')` cho $y = f(x)$ (hàm phân thức có tiệm cận $x_0$: `Math.abs(x - x0) < 0.05 ? NaN : f(x)`).
     + `LumiPlot.param(board, function(t){ return g(t); }, function(t){ return t; }, yMin, yMax, '#0284c7')` cho hàm ngược $x = g(y)$ (như $x = 5 - y^2$, $x = 3 - y$).
     + `LumiPlot.shadeX(board, fTop, fBot, a, b, '#0d9488')` để tô miền giữa $y = f_{\text{top}}(x)$ và $y = f_{\text{bot}}(x)$ trên $[a, b]$ (truyền `0` nếu biên là trục $Ox$).
     + `LumiPlot.shadeY(board, xRight, xLeft, yMin, yMax, '#0d9488')` để tô miền giữa $x = x_{\text{right}}(y)$ và $x = x_{\text{left}}(y)$ trên $[y_{\min}, y_{\max}]$.
     + `LumiPlot.point(board, x, y, 'A(1; 2)', '#dc2626')` cho giao điểm.
   - TUYỆT ĐỐI KHÔNG dùng `board.create('integral', ...)` (dễ gây lỗi runtime `Cannot create property '0' on number`).
   - Với hình học phẳng động: dùng các hàm ràng buộc của JSXGraph (point, circle, line, perpendicular, intersection, midpoint).
2. Nếu là mô phỏng Vật lý / Khoa học / Lập trình (con lắc, ném xiên, sóng, hệ mặt trời, phân tử, HTML/JS):
   - Đặt include_jsxgraph = false, dùng <canvas id="sim" width="600" height="270"></canvas> + requestAnimationFrame + nút Chạy/Tạm dừng và thanh trượt tham số trong div.controls.
3. AN TOÀN TUYỆT ĐỐI: KHÔNG dùng fetch, XMLHttpRequest, WebSocket, window.parent, window.top, document.cookie, localStorage, eval, new Function, hay thẻ <script src=...>.
4. Giữ code súc tích (< 90 dòng JS), màu sắc rõ ràng trên nền trắng (#0f766e, #0284c7, #dc2626), đồ thị THOÁNG VÀ SẠCH:
   - Trên mặt phẳng vẽ (canvas/JSXGraph): CHỈ vẽ các đường đồ thị, vùng tô đậm và tên/tọa độ các điểm quan trọng (vd `A(1; 2)`, `B(4; -1)`). KHÔNG đặt nhãn chữ dài hay phương trình/công thức (`y = ...`, `x = ...`, `S = ∫...`) trôi nổi lên trên hình vẽ — để phần mô tả màu sắc và phương trình cho `caption` bên dưới!
5. CAPTION & CHẾ ĐỘ GỢI MỞ:
   - `caption` đúng 1 câu ngắn gọn (<= 130 ký tự) dùng `$...$` mô tả vùng/đường nào ứng với màu nào (vd: "Vùng tô đậm giới hạn bởi parabol $x = 5 - y^2$ (xanh) và đường thẳng $x = 3 - y$ (đỏ) từ $A(1;2)$ đến $B(4;-1)$.").
   - Khi `guidance_only=true`: TUYỆT ĐỐI KHÔNG viết công thức tích phân thiết lập sẵn (`S = ∫...`), bước giải hay đáp số cuối cùng lên hình hay vào `caption`!"""

_EXPR_EXTRACT_RE = re.compile(
    r"(?:y|f\s*\(\s*x\s*\))\s*=\s*([^\n,;.?]+?)(?:\s+(?:và|với|trên|cho|để|khi|tại|có|là|bằng)\b|$|[\n,;.?])",
    re.IGNORECASE,
)


def _strip_fence(text: str) -> str:
    clean = (text or "").strip()
    if clean.startswith("```"):
        clean = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", clean)
        clean = re.sub(r"\s*```$", "", clean)
    return clean.strip()


def generate_visual_widget(
    *,
    question: str,
    visual_brief: str,
    sympy_context: str = "",
    generator: Any = None,
    guidance_only: bool = False,
    timeout: float = 12.0,
) -> VisualWidgetPayload | None:
    """Produce a safe interactive VisualWidgetPayload.

    1. Fast deterministic path: if *visual_brief* asks for a Bảng Biến Thiên (variation table)
       and a concrete expression y = ... / f(x) = ... is present, compute it 100% via SymPy (<20ms).
    2. Agentic Code-Gen path: call *generator* (Visual Coder LLM) to produce JSXGraph or Canvas/HTML
       interactive widget, then statically validate safety before wrapping in CSP sandbox HTML.
    """
    brief_low = (visual_brief or "").lower()
    if any(k in brief_low for k in ("bảng biến thiên", "bang bien thien", "variation_table")):
        m = _EXPR_EXTRACT_RE.search(f"{visual_brief}\n{question}")
        if m:
            expr_candidate = m.group(1).strip().rstrip(".")
            bbt = render_variation_table_html(expr_candidate)
            if bbt is not None:
                return bbt

    if generator is None:
        return None

    user_content = f"Câu hỏi học sinh: {question}\nYêu cầu trực quan hóa: {visual_brief}"
    if sympy_context:
        user_content += f"\n\nDữ kiện toán học tham khảo (chỉ dùng để vẽ đúng tọa độ/hình dáng):\n{sympy_context[:800]}"
    if guidance_only:
        user_content += (
            "\n\nCHẾ ĐỘ GỢI MỞ (guidance_only=true): Trên hình CHỈ vẽ các đường đồ thị, vùng tô đậm và đánh dấu giao điểm (KHÔNG viết chữ công thức/phương trình `x=...`, `y=...`, `S=...` lên trên hình). "
            "Phần giải thích màu sắc + phương trình đặt gọn trong 1 câu `caption` dùng `$...$`. TUYỆT ĐỐI KHÔNG in công thức tích phân, bước giải hay đáp số cuối cùng!"
        )

    messages = [
        {"role": "system", "content": _VISUAL_CODER_SYSTEM},
        {"role": "user", "content": user_content},
    ]
    schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["title", "kind", "include_jsxgraph", "body_html", "script_js"],
        "properties": {
            "title": {"type": "string", "minLength": 1, "maxLength": 120},
            "kind": {"type": "string", "enum": ["plot_2d", "geometry_2d", "sandbox_html"]},
            "include_jsxgraph": {"type": "boolean"},
            "height": {"type": "integer", "minimum": 220, "maximum": 520},
            "body_html": {"type": "string", "minLength": 1, "maxLength": 8000},
            "script_js": {"type": "string", "maxLength": 16000},
            "caption": {"type": "string", "maxLength": 500},
        },
    }
    try:
        raw = generator.generate(messages, schema, max_new_tokens=3072, timeout=timeout)
        text = raw.get("text") if isinstance(raw, dict) else ""
        parsed = json.loads(_strip_fence(str(text or "")))
        if not isinstance(parsed, dict):
            return None
        body_html = str(parsed.get("body_html") or "")
        script_js = str(parsed.get("script_js") or "")
        if validate_visual_code_safety(body_html + "\n" + script_js):
            return None
        kind_raw = str(parsed.get("kind") or "sandbox_html")
        kind: VisualKind = kind_raw if kind_raw in ("plot_2d", "geometry_2d", "sandbox_html") else "sandbox_html"
        title = str(parsed.get("title") or "Minh họa tương tác")[:120]
        caption = str(parsed.get("caption") or "").strip()
        height = int(parsed.get("height") or 340)
        height = max(220, min(520, height))
        include_jsx = bool(parsed.get("include_jsxgraph"))
        full_html = build_sandbox_html(title, body_html, script_js, include_jsxgraph=include_jsx)
        return VisualWidgetPayload(
            title=title,
            kind=kind,
            html=full_html,
            caption=caption,
            interactive=True,
            height=height,
        )
    except Exception:  # noqa: BLE001
        return None
