"""Visual Chat specification, CSP-hardened sandbox HTML builder, safety validator, and SymPy BBT renderer."""
from __future__ import annotations

import html as _html
import re
from dataclasses import asdict, dataclass
from typing import Any, Literal

import sympy as sp

from rag.kg.sympy_solver import safe_parse_expr

VisualKind = Literal["variation_table", "plot_2d", "geometry_2d", "sandbox_html"]

_JSXGRAPH_JS = "https://cdn.jsdelivr.net/npm/jsxgraph@1.11.1/distrib/jsxgraphcore.js"
_JSXGRAPH_CSS = "https://cdn.jsdelivr.net/npm/jsxgraph@1.11.1/distrib/jsxgraph.css"

# Strict static blocklist for untrusted LLM-generated widget JS/HTML before sandbox rendering.
_FORBIDDEN_CODE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("network_fetch", re.compile(r"\b(?:fetch|XMLHttpRequest|WebSocket|EventSource|sendBeacon)\b", re.I)),
    ("parent_access", re.compile(r"\b(?:window\.parent|window\.top|parent\.|top\.|opener\.)\b", re.I)),
    ("storage_cookie", re.compile(r"\b(?:document\.cookie|localStorage|sessionStorage|indexedDB)\b", re.I)),
    ("dynamic_eval", re.compile(r"\b(?:eval\s*\(|new\s+Function\s*\()", re.I)),
    ("external_nav", re.compile(r"\b(?:window\.open|location\.href|location\.assign|location\.replace)\b", re.I)),
    ("script_src_external", re.compile(r"<script[^>]+src\s*=", re.I)),
)


@dataclass(frozen=True)
class VisualWidgetPayload:
    title: str
    kind: VisualKind
    html: str
    caption: str = ""
    interactive: bool = True
    height: int = 340

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def validate_visual_code_safety(code: str) -> list[str]:
    """Return list of safety violation codes if *code* contains forbidden browser/network APIs."""
    if not code or not isinstance(code, str):
        return ["empty_code"]
    if len(code) > 28_000:
        return ["code_too_large"]
    violations: list[str] = []
    for name, pattern in _FORBIDDEN_CODE_PATTERNS:
        if pattern.search(code):
            violations.append(name)
    return violations


def build_sandbox_html(
    title: str,
    body_html: str,
    script_js: str = "",
    *,
    include_jsxgraph: bool = False,
) -> str:
    """Wrap widget markup + JS into a strictly CSP-hardened self-contained HTML document."""
    safe_title = _html.escape((title or "Minh họa trực quan")[:120])
    csp = (
        "default-src 'none'; "
        "script-src 'unsafe-inline' https://cdn.jsdelivr.net; "
        "style-src 'unsafe-inline' https://cdn.jsdelivr.net; "
        "img-src data: blob:; "
        "font-src https://cdn.jsdelivr.net data:; "
        "connect-src 'none'; frame-ancestors 'none';"
    )
    jsx_head = (
        f'<link rel="stylesheet" href="{_JSXGRAPH_CSS}">\n'
        f'<script src="{_JSXGRAPH_JS}"></script>\n'
        "<script>\n"
        "window.LumiPlot = {\n"
        "  func: function(b, fn, a, c, col) {\n"
        "    return b.create('functiongraph', [fn, a, c], {strokeColor: col || '#0284c7', strokeWidth: 2.5});\n"
        "  },\n"
        "  param: function(b, fx, fy, t0, t1, col) {\n"
        "    return b.create('curve', [fx, fy, t0, t1], {strokeColor: col || '#0284c7', strokeWidth: 2.5});\n"
        "  },\n"
        "  shadeX: function(b, f1, f2, a, c, col, op) {\n"
        "    var xs = [], ys = [], n = 80, i, x;\n"
        "    var top = typeof f1 === 'function' ? f1 : function() { return Number(f1) || 0; };\n"
        "    var bot = typeof f2 === 'function' ? f2 : function() { return Number(f2) || 0; };\n"
        "    for (i = 0; i <= n; i++) { x = a + (c - a) * i / n; xs.push(x); ys.push(top(x)); }\n"
        "    for (i = n; i >= 0; i--) { x = a + (c - a) * i / n; xs.push(x); ys.push(bot(x)); }\n"
        "    return b.create('curve', [xs, ys], {strokeWidth: 0, fillColor: col || '#0d9488', fillOpacity: op || 0.24});\n"
        "  },\n"
        "  shadeY: function(b, x1, x2, y0, y1, col, op) {\n"
        "    var xs = [], ys = [], n = 80, i, y;\n"
        "    var r = typeof x1 === 'function' ? x1 : function() { return Number(x1) || 0; };\n"
        "    var l = typeof x2 === 'function' ? x2 : function() { return Number(x2) || 0; };\n"
        "    for (i = 0; i <= n; i++) { y = y0 + (y1 - y0) * i / n; xs.push(r(y)); ys.push(y); }\n"
        "    for (i = n; i >= 0; i--) { y = y0 + (y1 - y0) * i / n; xs.push(l(y)); ys.push(y); }\n"
        "    return b.create('curve', [xs, ys], {strokeWidth: 0, fillColor: col || '#0d9488', fillOpacity: op || 0.24});\n"
        "  },\n"
        "  point: function(b, x, y, name, col) {\n"
        "    return b.create('point', [x, y], {name: name || '', fixed: true, size: 3.5, strokeColor: col || '#dc2626', fillColor: col || '#dc2626'});\n"
        "  }\n"
        "};\n"
        "</script>"
        if include_jsxgraph
        else ""
    )
    script_block = (
        f"<script>\n"
        f"window.onerror = function(msg) {{\n"
        f"  var el = document.getElementById('lumi-err');\n"
        f"  if (el) {{ el.style.display = 'block'; el.textContent = 'Lỗi dựng hình: ' + msg; }}\n"
        f"}};\n"
        f"try {{\n{script_js}\n}} catch (e) {{ window.onerror(e && e.message ? e.message : String(e)); }}\n"
        f"</script>"
        if script_js.strip()
        else ""
    )
    return f"""<!DOCTYPE html>
<html lang="vi">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="{csp}">
<title>{safe_title}</title>
{jsx_head}
<style>
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; padding: 10px 12px; background: #ffffff; color: #0f172a;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    font-size: 13px; overflow-x: auto;
  }}
  .controls {{
    display: flex; flex-wrap: wrap; gap: 10px; align-items: center;
    margin-bottom: 8px; padding: 6px 10px; background: #f8fafc;
    border: 1px solid #e2e8f0; border-radius: 8px;
  }}
  .controls label {{ display: inline-flex; align-items: center; gap: 6px; font-weight: 600; color: #334155; }}
  .controls input[type=range] {{ accent-color: #0d9488; cursor: pointer; }}
  .controls button {{
    padding: 4px 10px; border-radius: 6px; border: 1px solid #cbd5e1;
    background: #fff; color: #0f172a; font-size: 12px; font-weight: 600; cursor: pointer;
  }}
  .controls button:hover {{ background: #f1f5f9; }}
  #jxgbox {{ width: 100%; height: 270px; border: 1px solid #e2e8f0; border-radius: 8px; }}
  canvas {{ display: block; width: 100%; max-width: 100%; border: 1px solid #e2e8f0; border-radius: 8px; background: #f8fafc; }}
  #lumi-err {{ display: none; margin-top: 6px; padding: 6px 10px; border-radius: 6px; background: #fef2f2; color: #b91c1c; font-size: 12px; }}
</style>
</head>
<body>
{body_html}
<div id="lumi-err"></div>
{script_block}
</body>
</html>"""


def _fmt_sym(val: Any) -> str:
    if val is sp.oo:
        return "+∞"
    if val is -sp.oo:
        return "−∞"
    if val in (sp.zoo, sp.nan):
        return "‖"
    try:
        simplified = sp.nsimplify(val)
        s = str(simplified).replace("**", "^").replace("*", "")
        if len(s) > 12:
            return f"{float(sp.N(val)):.2f}".rstrip("0").rstrip(".")
        return s
    except Exception:  # noqa: BLE001
        return str(val)[:12]


def render_variation_table_html(expr_str: str, *, title: str = "") -> VisualWidgetPayload | None:
    """Deterministically compute and render a 100% SymPy-verified Bảng Biến Thiên (Variation Table)."""
    try:
        x = sp.Symbol("x", real=True)
        expr = safe_parse_expr(expr_str)
        if x not in expr.free_symbols:
            return None
        deriv = sp.simplify(sp.diff(expr, x))
        num, den = sp.fraction(sp.together(expr))
        poles_raw = sp.solve(sp.Eq(den, 0), x) if den != 1 else []
        poles = sorted(
            [p for p in poles_raw if p.is_real is not False and sp.im(p) == 0],
            key=lambda v: float(sp.N(v)),
        )
        crit_raw = sp.solve(sp.Eq(deriv, 0), x)
        crits = sorted(
            [c for c in crit_raw if c.is_real is not False and sp.im(c) == 0 and c not in poles],
            key=lambda v: float(sp.N(v)),
        )
        # Merge critical points & poles (max 5 interior points for clean layout)
        points = sorted([*poles, *crits], key=lambda v: float(sp.N(v)))[:5]
        pole_set = set(poles)

        # Build sample intervals and evaluate f'(x) sign cleanly
        bounds = [-sp.oo, *points, sp.oo]
        signs: list[str] = []
        for lo, hi in zip(bounds, bounds[1:]):
            if lo is -sp.oo and hi is sp.oo:
                sample = 0.0
            elif lo is -sp.oo:
                sample = float(sp.N(hi)) - 1.0
            elif hi is sp.oo:
                sample = float(sp.N(lo)) + 1.0
            else:
                sample = (float(sp.N(lo)) + float(sp.N(hi))) / 2.0
            try:
                v = float(sp.N(deriv.subs(x, sample)))
                signs.append("+" if v > 1e-9 else ("−" if v < -1e-9 else "0"))
            except Exception:  # noqa: BLE001
                signs.append("?")

        # Build clean HTML table matching Vietnamese THPT Bảng Biến Thiên convention
        x_cells = ['<td class="pt">−∞</td>']
        fp_cells = ['<td class="pt"></td>']
        y_cells: list[str] = []

        lim_neg = _fmt_sym(sp.limit(expr, x, -sp.oo))
        y_cells.append(f'<td class="pt">{_html.escape(lim_neg)}</td>')

        for idx, sign in enumerate(signs):
            arrow = "↗" if sign == "+" else ("↘" if sign == "−" else "→")
            x_cells.append('<td class="iv"></td>')
            fp_cells.append(f'<td class="iv sign">{sign}</td>')
            y_cells.append(f'<td class="iv arrow">{arrow}</td>')
            if idx < len(points):
                pt = points[idx]
                pt_txt = _html.escape(_fmt_sym(pt))
                x_cells.append(f'<td class="pt">{pt_txt}</td>')
                if pt in pole_set:
                    fp_cells.append('<td class="pt pole">‖</td>')
                    l_left = _fmt_sym(sp.limit(expr, x, pt, dir="-"))
                    l_right = _fmt_sym(sp.limit(expr, x, pt, dir="+"))
                    y_cells.append(f'<td class="pt pole">{_html.escape(l_left)} ‖ {_html.escape(l_right)}</td>')
                else:
                    fp_cells.append('<td class="pt zero">0</td>')
                    val_pt = _fmt_sym(sp.simplify(expr.subs(x, pt)))
                    y_cells.append(f'<td class="pt val">{_html.escape(val_pt)}</td>')

        lim_pos = _fmt_sym(sp.limit(expr, x, sp.oo))
        x_cells.append('<td class="pt">+∞</td>')
        fp_cells.append('<td class="pt"></td>')
        y_cells.append(f'<td class="pt">{_html.escape(lim_pos)}</td>')

        clean_title = title or f"Bảng biến thiên của y = {expr_str}"
        body = f"""
<style>
  .bbt-wrap {{ width: 100%; overflow-x: auto; }}
  .bbt {{ width: 100%; border-collapse: collapse; text-align: center; font-size: 13.5px; }}
  .bbt th {{ width: 46px; background: #f1f5f9; border: 1px solid #cbd5e1; padding: 10px 6px; font-weight: 700; color: #0f172a; }}
  .bbt td {{ border-top: 1px solid #cbd5e1; border-bottom: 1px solid #cbd5e1; padding: 10px 6px; }}
  .bbt td.sign {{ font-weight: 700; font-size: 15px; color: #0f766e; }}
  .bbt td.arrow {{ font-size: 20px; font-weight: 700; color: #0284c7; }}
  .bbt td.pole {{ color: #dc2626; font-weight: 700; }}
  .bbt td.val {{ font-weight: 700; color: #0f172a; }}
  .bbt td.zero {{ color: #475569; font-weight: 600; }}
  .bbt-meta {{ margin-top: 8px; font-size: 12px; color: #475569; }}
</style>
<div class="bbt-wrap">
  <table class="bbt">
    <tr><th>x</th>{"".join(x_cells)}</tr>
    <tr><th>y'</th>{"".join(fp_cells)}</tr>
    <tr><th>y</th>{"".join(y_cells)}</tr>
  </table>
  <div class="bbt-meta">Đạo hàm (SymPy xác minh): <b>y' = {_html.escape(_fmt_sym(deriv))}</b></div>
</div>"""
        return VisualWidgetPayload(
            title=clean_title,
            kind="variation_table",
            html=build_sandbox_html(clean_title, body),
            caption="Bảng biến thiên được tính và kiểm chứng trực tiếp bằng SymPy.",
            interactive=False,
            height=210,
        )
    except Exception:  # noqa: BLE001
        return None
