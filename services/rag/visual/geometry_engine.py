"""Code-to-SVG Geometry & Real-World Diagram Renderer (Phase 2).

Generates deterministic, mathematically exact vector SVG diagrams matching
official Vietnamese THPT (GDPT 2018) print style:
- ``render_variation_table_svg``: open-frame BBT (no outer box, 1 vertical + 2 horizontal lines).
- ``render_box_3d_svg``: rectangular box/prism ABCD.A'B'C'D' with hidden dashed edges.
- ``render_pyramid_sabc_svg``: pyramid S.ABC with SA perpendicular to base (ABC).
- ``render_sloped_roof_3d_svg``: clean isometric 3D sloped-roof on 4 vertical pillars (Oxyz).
- ``render_velocity_graph_svg``: piecewise velocity-time graph v_A(t).
- ``render_region_2d_svg``: shaded 2D inequality region bounded by curves/lines.
- ``render_revolution_profile_svg``: cross-section profile of a solid of revolution.
- ``convert_inline_freq_to_html_table``: converts inline `[a;b)(n); ...` to clean 2-row HTML table.
"""
from __future__ import annotations

import html
import math
import re
from typing import Sequence


def _svg_wrap(width: int, height: int, inner: str) -> str:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'width="{width}" height="{height}" '
        f'style="font-family:\'Times New Roman\',serif;background:#fff;">'
        f"{inner}</svg>"
    )


def render_variation_table_svg(
    *,
    x_vals: Sequence[str],
    signs: Sequence[str],
    y_top: Sequence[str],
    y_bottom: Sequence[str],
    arrows: Sequence[tuple[str, str]],
    width: int = 380,
    height: int = 128,
) -> str:
    """Render an authentic Vietnamese THPT variation table (no outer bounding box)."""
    label_w = 42
    y_dy = 28
    y_y = 54
    h_y = height - y_y

    # Classic open-frame lines: 1 vertical divider + 2 horizontal rules (NO outer rect!)
    parts = [
        '<defs><marker id="bbtArr" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto">'
        '<path d="M 0 1 L 10 5 L 0 9 z" fill="#111"/></marker></defs>',
        f'<line x1="{label_w}" y1="4" x2="{label_w}" y2="{height-4}" stroke="#111" stroke-width="1.15"/>',
        f'<line x1="2" y1="{y_dy}" x2="{width-2}" y2="{y_dy}" stroke="#111" stroke-width="1.0"/>',
        f'<line x1="2" y1="{y_y}" x2="{width-2}" y2="{y_y}" stroke="#111" stroke-width="1.0"/>',
        f'<text x="{label_w/2}" y="20" text-anchor="middle" font-size="13.5" font-style="italic">x</text>',
        f'<text x="{label_w/2}" y="{y_dy+19}" text-anchor="middle" font-size="13.5" font-style="italic">f\'(x)</text>',
        f'<text x="{label_w/2}" y="{y_y+h_y/2+4}" text-anchor="middle" font-size="13.5" font-style="italic">f(x)</text>',
    ]

    xs = [label_w + 26 + i * ((width - label_w - 52) / max(1, len(x_vals) - 1)) for i in range(len(x_vals))]
    for i, xv in enumerate(x_vals):
        parts.append(f'<text x="{xs[i]:.1f}" y="20" text-anchor="middle" font-size="13">{xv}</text>')
        if 0 < i < len(x_vals) - 1:
            parts.append(f'<text x="{xs[i]:.1f}" y="{y_dy+19}" text-anchor="middle" font-size="13">0</text>')

    for i, sg in enumerate(signs):
        if i + 1 < len(xs):
            mx = (xs[i] + xs[i + 1]) / 2
            parts.append(f'<text x="{mx:.1f}" y="{y_dy+19}" text-anchor="middle" font-size="13.5">{sg}</text>')

    lvl_y = {"high": y_y + 18, "mid": y_y + h_y / 2 + 4, "low": height - 10}
    for i, tv in enumerate(y_top):
        if tv:
            parts.append(f'<text x="{xs[i]:.1f}" y="{lvl_y["high"]:.1f}" text-anchor="middle" font-size="13">{tv}</text>')
    for i, bv in enumerate(y_bottom):
        if bv:
            parts.append(f'<text x="{xs[i]:.1f}" y="{lvl_y["low"]:.1f}" text-anchor="middle" font-size="13">{bv}</text>')

    for i, (st, en) in enumerate(arrows):
        if i + 1 < len(xs):
            x1 = xs[i] + 16
            x2 = xs[i + 1] - 16
            y1 = lvl_y[st] + (4 if st == "high" else -9)
            y2 = lvl_y[en] + (4 if en == "high" else -9)
            parts.append(
                f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
                f'stroke="#111" stroke-width="1.1" marker-end="url(#bbtArr)"/>'
            )

    return _svg_wrap(width, height, "".join(parts))


def render_box_3d_svg(*, width: int = 210, height: int = 138, bottom_first: bool = False) -> str:
    """Classic oblique 3D box ABCD.A'B'C'D' with dashed hidden edges.

    When ``bottom_first=True``, places ``A, B, C, D`` on the bottom face and
    ``A', B', C', D'`` on the top face to match stems that start at ``A`` below.
    """
    A, B, C, D = (26, 48), (132, 48), (170, 20), (64, 20)
    Ap, Bp, Cp, Dp = (26, 120), (132, 120), (170, 92), (64, 92)

    def ln(p1, p2, dash: bool = False, sw: float = 1.15) -> str:
        d = ' stroke-dasharray="4,3"' if dash else ""
        return f'<line x1="{p1[0]}" y1="{p1[1]}" x2="{p2[0]}" y2="{p2[1]}" stroke="#111" stroke-width="{sw}"{d}/>'

    top_lbls = ("A'", "B'", "C'", "D'") if bottom_first else ("A", "B", "C", "D")
    bot_lbls = ("A", "B", "C", "D") if bottom_first else ("A'", "B'", "C'", "D'")
    parts = [
        # Top face
        ln(A, B), ln(B, C), ln(C, D), ln(D, A),
        # Visible vertical & bottom edges
        ln(A, Ap), ln(B, Bp), ln(C, Cp),
        ln(Ap, Bp), ln(Bp, Cp),
        # Hidden edges
        ln(D, Dp, True, 1.0), ln(Ap, Dp, True, 1.0), ln(Dp, Cp, True, 1.0),
        # Labels
        f'<text x="9" y="50" font-size="11.5" font-style="italic">{top_lbls[0]}</text>',
        f'<text x="136" y="52" font-size="11.5" font-style="italic">{top_lbls[1]}</text>',
        f'<text x="175" y="23" font-size="11.5" font-style="italic">{top_lbls[2]}</text>',
        f'<text x="50" y="16" font-size="11.5" font-style="italic">{top_lbls[3]}</text>',
        f'<text x="12" y="124" font-size="11.5" font-style="italic">{bot_lbls[0]}</text>',
        f'<text x="136" y="126" font-size="11.5" font-style="italic">{bot_lbls[1]}</text>',
        f'<text x="175" y="96" font-size="11.5" font-style="italic">{bot_lbls[2]}</text>',
        f'<text x="53" y="90" font-size="11.5" font-style="italic">{bot_lbls[3]}</text>',
    ]
    return _svg_wrap(width, height, "".join(parts))


def render_pyramid_sabc_svg(*, width: int = 185, height: int = 156) -> str:
    """Classic pyramid S.ABC with SA perpendicular to base (ABC)."""
    S, A, B, C = (34, 18), (34, 110), (100, 134), (160, 102)

    def ln(p1, p2, dash: bool = False, sw: float = 1.15) -> str:
        d = ' stroke-dasharray="4,3"' if dash else ""
        return f'<line x1="{p1[0]}" y1="{p1[1]}" x2="{p2[0]}" y2="{p2[1]}" stroke="#111" stroke-width="{sw}"{d}/>'

    parts = [
        ln(S, A), ln(S, B), ln(S, C),
        ln(A, B), ln(B, C),
        ln(A, C, True, 1.0),
        # Right angle mark at A (SA ⊥ AB)
        '<polyline points="34,99 44,103 44,114" fill="none" stroke="#111" stroke-width="0.9"/>',
        # Labels
        '<text x="27" y="14" font-size="11.5" font-style="italic">S</text>',
        '<text x="18" y="114" font-size="11.5" font-style="italic">A</text>',
        '<text x="97" y="148" font-size="11.5" font-style="italic">B</text>',
        '<text x="165" y="106" font-size="11.5" font-style="italic">C</text>',
    ]
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 185 156" '
        f'width="{width}" height="{height}" '
        f'style="font-family:\'Times New Roman\',serif;background:#fff;">'
        f'{"".join(parts)}</svg>'
    )


def render_regular_pyramid_sabcd_svg(*, width: int = 195, height: int = 165) -> str:
    """Regular square pyramid S.ABCD with center O of base ABCD and dashed altitude SO."""
    A, B, C, D = (30, 128), (118, 128), (162, 96), (74, 96)
    O = (96, 112)
    S = (96, 20)

    def ln(p1, p2, dash: bool = False, sw: float = 1.15) -> str:
        d = ' stroke-dasharray="4,3"' if dash else ""
        return f'<line x1="{p1[0]}" y1="{p1[1]}" x2="{p2[0]}" y2="{p2[1]}" stroke="#111" stroke-width="{sw}"{d}/>'

    parts = [
        # Visible edges
        ln(S, A), ln(S, B), ln(S, C),
        ln(A, B), ln(B, C),
        # Hidden base edges & diagonals + altitude SO
        ln(S, D, True, 1.0), ln(A, D, True, 1.0), ln(D, C, True, 1.0),
        ln(A, C, True, 0.85), ln(B, D, True, 0.85),
        ln(S, O, True, 1.05),
        # Right angle mark at O (SO ⊥ OB)
        '<polyline points="96,102 104,105 104,115" fill="none" stroke="#111" stroke-width="0.9"/>',
        '<circle cx="96" cy="112" r="1.8" fill="#111"/>',
        # Labels
        '<text x="93" y="14" font-size="11.5" font-style="italic">S</text>',
        '<text x="16" y="132" font-size="11.5" font-style="italic">A</text>',
        '<text x="121" y="133" font-size="11.5" font-style="italic">B</text>',
        '<text x="166" y="99" font-size="11.5" font-style="italic">C</text>',
        '<text x="61" y="92" font-size="11.5" font-style="italic">D</text>',
        '<text x="90" y="125" font-size="10.5" font-style="italic">O</text>',
    ]
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 195 165" '
        f'width="{width}" height="{height}" '
        f'style="font-family:\'Times New Roman\',serif;background:#fff;">'
        f'{"".join(parts)}</svg>'
    )


def render_sloped_roof_3d_svg(
    *,
    lx: float = 6.0,
    ly: float = 8.0,
    heights: tuple[float, float, float, float] = (3.0, 9.0, 17.0, 11.0),
    width: int = 310,
    height: int = 230,
) -> str:
    """Clean isometric 3D sloped-roof diagram over rectangular base OABC with guaranteed margins."""
    # Logical canvas coordinates designed in 310x230, auto-scaled to fit requested (width, height)
    ox, oy = 112.0, 182.0
    sx, sy, sz = 10.5, 13.0, 6.8

    def proj(x: float, y: float, z: float) -> tuple[float, float]:
        return ox - x * sx * 0.72 + y * sy, oy + x * sx * 0.34 - y * sy * 0.18 - z * sz

    hO, hA, hB, hC = heights
    pO, pA, pB, pC = proj(0, 0, 0), proj(lx, 0, 0), proj(lx, ly, 0), proj(0, ly, 0)
    tO, tA, tB, tC = proj(0, 0, hO), proj(lx, 0, hA), proj(lx, ly, hB), proj(0, ly, hC)

    def pt(p: tuple[float, float]) -> str:
        return f"{p[0]:.1f},{p[1]:.1f}"

    def poly(ps: Sequence[tuple[float, float]], fill: str, stroke: str = "#111", sw: float = 1.15) -> str:
        return f'<polygon points="{" ".join(pt(p) for p in ps)}" fill="{fill}" stroke="{stroke}" stroke-width="{sw}"/>'

    parts = [
        # Axes
        f'<line x1="{pO[0]:.1f}" y1="{pO[1]:.1f}" x2="{proj(lx+2.4,0,0)[0]:.1f}" y2="{proj(lx+2.4,0,0)[1]:.1f}" stroke="#64748b" stroke-width="0.9" stroke-dasharray="3,2"/>',
        f'<line x1="{pO[0]:.1f}" y1="{pO[1]:.1f}" x2="{proj(0,ly+2.2,0)[0]:.1f}" y2="{proj(0,ly+2.2,0)[1]:.1f}" stroke="#64748b" stroke-width="0.9" stroke-dasharray="3,2"/>',
        f'<line x1="{pO[0]:.1f}" y1="{pO[1]:.1f}" x2="{proj(0,0,hC+4.0)[0]:.1f}" y2="{proj(0,0,hC+4.0)[1]:.1f}" stroke="#64748b" stroke-width="0.9" stroke-dasharray="3,2"/>',
        # Base & pillars
        poly([pO, pA, pB, pC], "#f8fafc", "#334155", 1.1),
        f'<line x1="{pC[0]:.1f}" y1="{pC[1]:.1f}" x2="{tC[0]:.1f}" y2="{tC[1]:.1f}" stroke="#475569" stroke-width="1.2" stroke-dasharray="4,2"/>',
        f'<line x1="{pO[0]:.1f}" y1="{pO[1]:.1f}" x2="{tO[0]:.1f}" y2="{tO[1]:.1f}" stroke="#111" stroke-width="1.4"/>',
        # Roof face
        poly([tO, tA, tB, tC], "rgba(191,219,254,0.68)", "#1e3a8a", 1.4),
        # Front pillars
        f'<line x1="{pA[0]:.1f}" y1="{pA[1]:.1f}" x2="{tA[0]:.1f}" y2="{tA[1]:.1f}" stroke="#111" stroke-width="1.5"/>',
        f'<line x1="{pB[0]:.1f}" y1="{pB[1]:.1f}" x2="{tB[0]:.1f}" y2="{tB[1]:.1f}" stroke="#111" stroke-width="1.5"/>',
        # Points
        *[f'<circle cx="{p[0]:.1f}" cy="{p[1]:.1f}" r="2" fill="#1e3a8a"/>' for p in (tO, tA, tB, tC)],
        *[f'<circle cx="{p[0]:.1f}" cy="{p[1]:.1f}" r="1.6" fill="#334155"/>' for p in (pO, pA, pB, pC)],
        # Clean, offset labels (no line overlap, safely inside viewBox)
        f'<text x="{proj(lx+2.8,0,0)[0]-4:.1f}" y="{proj(lx+2.8,0,0)[1]+4:.1f}" font-size="11.5" font-style="italic">x</text>',
        f'<text x="{proj(0,ly+2.5,0)[0]:.1f}" y="{proj(0,ly+2.5,0)[1]+4:.1f}" font-size="11.5" font-style="italic">y</text>',
        f'<text x="{proj(0,0,hC+4.6)[0]-3:.1f}" y="{proj(0,0,hC+4.6)[1]:.1f}" font-size="11.5" font-style="italic">z</text>',
        f'<text x="{pO[0]-13:.1f}" y="{pO[1]+4:.1f}" font-size="11" font-weight="bold">O</text>',
        f'<text x="{pA[0]-12:.1f}" y="{pA[1]+14:.1f}" font-size="11" font-weight="bold">A</text>',
        f'<text x="{pB[0]+6:.1f}" y="{pB[1]+12:.1f}" font-size="11" font-weight="bold">B</text>',
        f'<text x="{pC[0]+6:.1f}" y="{pC[1]+3:.1f}" font-size="11" font-weight="bold">C</text>',
        f'<text x="{tO[0]+6:.1f}" y="{tO[1]+12:.1f}" font-size="10.5">O\'(3)</text>',
        f'<text x="{tA[0]-40:.1f}" y="{tA[1]+4:.1f}" font-size="10.5">A\'(9)</text>',
        f'<text x="{tB[0]+6:.1f}" y="{tB[1]+2:.1f}" font-size="10.5">B\'(?)</text>',
        f'<text x="{tC[0]-8:.1f}" y="{tC[1]-7:.1f}" font-size="10.5">C\'(11)</text>',
    ]
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 310 230" '
        f'width="{width}" height="{height}" '
        f'style="font-family:\'Times New Roman\',serif;background:#fff;">'
        f'{"".join(parts)}</svg>'
    )


def render_velocity_graph_svg(*, width: int = 310, height: int = 175) -> str:
    """Piecewise velocity graph v_A(t) (0->2: 4t, 2->6: 8, 6->10: 20-2t)."""
    pad_l, pad_b, pad_t, pad_r = 38, 28, 18, 22
    pw = width - pad_l - pad_r
    ph = height - pad_t - pad_b

    def sx(t: float) -> float:
        return pad_l + (t / 10.6) * pw

    def sy(v: float) -> float:
        return pad_t + ph - (v / 10.0) * ph

    pts_a = f"{sx(0):.1f},{sy(0):.1f} {sx(2):.1f},{sy(8):.1f} {sx(6):.1f},{sy(8):.1f} {sx(10):.1f},{sy(0):.1f}"
    parts = [
        f'<line x1="{sx(2):.1f}" y1="{sy(0):.1f}" x2="{sx(2):.1f}" y2="{sy(8):.1f}" stroke="#94a3b8" stroke-dasharray="3,2"/>',
        f'<line x1="{sx(6):.1f}" y1="{sy(0):.1f}" x2="{sx(6):.1f}" y2="{sy(8):.1f}" stroke="#94a3b8" stroke-dasharray="3,2"/>',
        f'<line x1="{sx(0):.1f}" y1="{sy(8):.1f}" x2="{sx(6):.1f}" y2="{sy(8):.1f}" stroke="#94a3b8" stroke-dasharray="3,2"/>',
        f'<polygon points="{pts_a}" fill="rgba(191,219,254,0.45)" stroke="none"/>',
        f'<line x1="{pad_l-8}" y1="{sy(0):.1f}" x2="{width-10}" y2="{sy(0):.1f}" stroke="#111" stroke-width="1.2"/>',
        f'<line x1="{pad_l}" y1="{sy(0)+8}" x2="{pad_l}" y2="{pad_t-8}" stroke="#111" stroke-width="1.2"/>',
        f'<polyline points="{pts_a}" fill="none" stroke="#1e3a8a" stroke-width="2"/>',
        f'<text x="{width-10}" y="{sy(0)+16}" text-anchor="end" font-size="11.5" font-style="italic">t (s)</text>',
        f'<text x="{pad_l+6}" y="{pad_t-2}" font-size="11.5" font-style="italic">v (m/s)</text>',
        f'<text x="{sx(0)-8}" y="{sy(0)+14}" font-size="11">0</text>',
        f'<text x="{sx(2):.1f}" y="{sy(0)+14}" text-anchor="middle" font-size="11">2</text>',
        f'<text x="{sx(6):.1f}" y="{sy(0)+14}" text-anchor="middle" font-size="11">6</text>',
        f'<text x="{sx(10):.1f}" y="{sy(0)+14}" text-anchor="middle" font-size="11">10</text>',
        f'<text x="{pad_l-8}" y="{sy(8)+4:.1f}" text-anchor="end" font-size="11">8</text>',
        f'<text x="{sx(4):.1f}" y="{sy(8)-6:.1f}" text-anchor="middle" font-size="11" fill="#1e3a8a">v_A(t)</text>',
    ]
    return _svg_wrap(width, height, "".join(parts))


def render_revolution_profile_svg(
    *,
    height_cm: float = 100.0,
    end_diam_cm: float = 60.0,
    waist_diam_cm: float = 20.0,
    width: int = 225,
    height: int = 175,
) -> str:
    """Cross-section SVG of a symmetric parabolic pot/pedestal."""
    cx, cy = width / 2 - 10, height / 2 + 4
    scale_x, scale_y = 1.8, 1.2
    r_w, r_e, hh = waist_diam_cm / 2, end_diam_cm / 2, height_cm / 2
    a = (r_e - r_w) / (hh * hh)
    right_pts, left_pts = [], []
    for k in range(-20, 21):
        z = (k / 20.0) * hh
        r = a * z * z + r_w
        right_pts.append(f"{cx + r * scale_x:.1f},{cy - z * scale_y:.1f}")
        left_pts.append(f"{cx - r * scale_x:.1f},{cy - z * scale_y:.1f}")
    poly = " ".join(right_pts + list(reversed(left_pts)))
    top_y, bot_y = cy - hh * scale_y, cy + hh * scale_y
    parts = [
        f'<polygon points="{poly}" fill="rgba(226,232,240,0.85)" stroke="#1e293b" stroke-width="1.35"/>',
        f'<ellipse cx="{cx:.1f}" cy="{top_y:.1f}" rx="{r_e*scale_x:.1f}" ry="6.5" fill="rgba(203,213,225,0.7)" stroke="#1e293b" stroke-width="1.15"/>',
        f'<ellipse cx="{cx:.1f}" cy="{bot_y:.1f}" rx="{r_e*scale_x:.1f}" ry="6.5" fill="none" stroke="#1e293b" stroke-width="1.05" stroke-dasharray="3,2"/>',
        f'<line x1="{cx:.1f}" y1="{top_y-14:.1f}" x2="{cx:.1f}" y2="{bot_y+12:.1f}" stroke="#475569" stroke-width="0.9" stroke-dasharray="4,2"/>',
        f'<line x1="{cx-r_w*scale_x:.1f}" y1="{cy:.1f}" x2="{cx+r_w*scale_x:.1f}" y2="{cy:.1f}" stroke="#b91c1c" stroke-width="1.1"/>',
        f'<text x="{cx:.1f}" y="{cy-6:.1f}" text-anchor="middle" font-size="10.5" fill="#b91c1c" style="paint-order:stroke fill;stroke:#e2e8f0;stroke-width:4px;stroke-linejoin:round;">20 cm</text>',
        f'<text x="{cx:.1f}" y="{top_y-14:.1f}" text-anchor="middle" font-size="10.5" style="paint-order:stroke fill;stroke:#fff;stroke-width:4px;stroke-linejoin:round;">60 cm</text>',
        f'<line x1="{cx+r_e*scale_x+12:.1f}" y1="{top_y:.1f}" x2="{cx+r_e*scale_x+12:.1f}" y2="{bot_y:.1f}" stroke="#111" stroke-width="0.9"/>',
        f'<text x="{cx+r_e*scale_x+16:.1f}" y="{cy+4:.1f}" font-size="10.5">100 cm</text>',
    ]
    return _svg_wrap(width, height, "".join(parts))


def render_region_2d_svg(*, width: int = 250, height: int = 180) -> str:
    """2D shaded region |y - x^2| + |y + x^2| <= 4 and y >= x^2 - 1."""
    cx, cy = width / 2, height - 38
    sx, sy = 40.0, 34.0

    def px(x: float) -> float:
        return cx + x * sx

    def py(y: float) -> float:
        return cy - y * sy

    lim = math.sqrt(2.0)
    upper = [f"{px(-lim):.1f},{py(2.0):.1f}", f"{px(lim):.1f},{py(2.0):.1f}"]
    lower = [f"{px(lim - 2 * lim * i / 40):.1f},{py((lim - 2 * lim * i / 40)**2 - 1):.1f}" for i in range(41)]
    parab = [f"{px(-1.95 + 3.9 * i / 50):.1f},{py((-1.95 + 3.9 * i / 50)**2 - 1):.1f}" for i in range(51)]
    parts = [
        f'<polygon points="{" ".join(upper + lower)}" fill="rgba(191,219,254,0.75)" stroke="none"/>',
        f'<line x1="16" y1="{py(0):.1f}" x2="{width-12}" y2="{py(0):.1f}" stroke="#111" stroke-width="1.1"/>',
        f'<line x1="{px(0):.1f}" y1="{height-10}" x2="{px(0):.1f}" y2="10" stroke="#111" stroke-width="1.1"/>',
        f'<line x1="{px(-lim):.1f}" y1="{py(-1.8):.1f}" x2="{px(-lim):.1f}" y2="{py(2):.1f}" stroke="#475569" stroke-width="0.9" stroke-dasharray="3,2"/>',
        f'<line x1="{px(lim):.1f}" y1="{py(-1.8):.1f}" x2="{px(lim):.1f}" y2="{py(2):.1f}" stroke="#475569" stroke-width="0.9" stroke-dasharray="3,2"/>',
        f'<line x1="24" y1="{py(2):.1f}" x2="{width-22}" y2="{py(2):.1f}" stroke="#1e3a8a" stroke-width="1.3"/>',
        f'<polyline points="{" ".join(parab)}" fill="none" stroke="#1e3a8a" stroke-width="1.4"/>',
        f'<text x="{width-10}" y="{py(0)+13:.1f}" text-anchor="end" font-size="11" font-style="italic">x</text>',
        f'<text x="{px(0)+5:.1f}" y="18" font-size="11" font-style="italic">y</text>',
        f'<text x="{px(0)+5:.1f}" y="{py(2)-6:.1f}" font-size="10.5" style="paint-order:stroke fill;stroke:#fff;stroke-width:4px;stroke-linejoin:round;">y = 2</text>',
        f'<text x="{px(0)+5:.1f}" y="{py(-1)+12:.1f}" font-size="10" style="paint-order:stroke fill;stroke:#bfdbfe;stroke-width:3.5px;">-1</text>',
        f'<text x="{px(-lim)-4:.1f}" y="{py(0)+12:.1f}" text-anchor="end" font-size="10">-√2</text>',
        f'<text x="{px(lim)+4:.1f}" y="{py(0)+12:.1f}" font-size="10">√2</text>',
        f'<text x="{px(0.55):.1f}" y="{py(0.85):.1f}" text-anchor="middle" font-size="12" font-style="italic" font-weight="bold" fill="#1e3a8a" style="paint-order:stroke fill;stroke:#cfe4fe;stroke-width:4px;">D</text>',
    ]
    return _svg_wrap(width, height, "".join(parts))


_FREQ_PAIR_RE = re.compile(r"(\[\s*\d+(?:[.,]\d+)?\s*;\s*\d+(?:[.,]\d+)?\s*[\)\]])\s*\(\s*(\d+)\s*\)")


def convert_inline_freq_to_html_table(
    text: str,
    *,
    row_label: str = "Nhóm giá trị",
    count_label: str = "Số học sinh",
) -> tuple[str, str]:
    """Extract inline grouped data like `[0; 30)(10); [30; 60)(25)` into a clean 2-row THPT HTML table.

    Returns ``(cleaned_text_without_inline_data, table_html_or_empty)``.
    """
    matches = _FREQ_PAIR_RE.findall(text or "")
    if len(matches) < 2:
        return text, ""
    head = f"<th>{html.escape(row_label)}</th>" + "".join(f"<td>{html.escape(rng.strip())}</td>" for rng, _ in matches)
    vals = f"<th>{html.escape(count_label)}</th>" + "".join(f"<td>{html.escape(cnt.strip())}</td>" for _, cnt in matches)
    table_html = f'<table class="freq-tbl"><tr>{head}</tr><tr>{vals}</tr></table>'
    cleaned = _FREQ_PAIR_RE.sub("", text)
    cleaned = re.sub(r"\s*;\s*", " ", cleaned)
    cleaned = re.sub(r"\$\s*\$", "", cleaned)
    cleaned = re.sub(r":\s*\.", ":", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    return cleaned, table_html


_SAFE_MATH_NS = {
    "abs": abs,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "exp": math.exp,
    "log": math.log,
    "sqrt": math.sqrt,
    "pi": math.pi,
    "e": math.e,
}


def _halo_text(x: float, y: float, text: str, *, anchor: str = "middle", size: float = 10.5, fill: str = "#111", italic: bool = False, halo: str = "#fff") -> str:
    st = f'font-style="italic" ' if italic else ""
    return (
        f'<text x="{x:.1f}" y="{y:.1f}" text-anchor="{anchor}" font-size="{size}" fill="{fill}" {st}'
        f'style="paint-order:stroke fill;stroke:{halo};stroke-width:3.5px;stroke-linejoin:round;">'
        f"{html.escape(text)}</text>"
    )


def _render_function_plot_spec(spec: dict, width: int, height: int) -> str:
    x_min, x_max = float(spec.get("x_range", [-3.0, 3.0])[0]), float(spec.get("x_range", [-3.0, 3.0])[1])
    y_min, y_max = float(spec.get("y_range", [-2.0, 4.0])[0]), float(spec.get("y_range", [-2.0, 4.0])[1])
    pad_l, pad_r, pad_t, pad_b = 30.0, 20.0, 18.0, 24.0
    pw, ph = width - pad_l - pad_r, height - pad_t - pad_b

    def sx(x: float) -> float:
        return pad_l + (x - x_min) / max(1e-9, x_max - x_min) * pw

    def sy(y: float) -> float:
        return pad_t + ph - (y - y_min) / max(1e-9, y_max - y_min) * ph

    def _eval(expr: str, x: float) -> float | None:
        try:
            v = float(eval(expr, {"__builtins__": {}}, {**_SAFE_MATH_NS, "x": x}))
            return v if math.isfinite(v) and y_min - 5 <= v <= y_max + 5 else None
        except Exception:  # noqa: BLE001
            return None

    parts: list[str] = []
    # Axes
    if y_min <= 0 <= y_max:
        parts.append(f'<line x1="{pad_l-8:.1f}" y1="{sy(0):.1f}" x2="{width-8:.1f}" y2="{sy(0):.1f}" stroke="#111" stroke-width="1.15"/>')
        parts.append(_halo_text(width - 10, sy(0) + 13, str(spec.get("x_label", "x")), anchor="end", italic=True))
    if x_min <= 0 <= x_max:
        parts.append(f'<line x1="{sx(0):.1f}" y1="{height-8:.1f}" x2="{sx(0):.1f}" y2="10" stroke="#111" stroke-width="1.15"/>')
        parts.append(_halo_text(sx(0) + 8, 16, str(spec.get("y_label", "y")), anchor="start", italic=True))

    # Optional shaded region between two expressions on [a, b]
    shade = spec.get("shade")
    if isinstance(shade, dict) and shade.get("upper") and shade.get("lower"):
        sa, sb = float(shade.get("a", x_min)), float(shade.get("b", x_max))
        u_expr, l_expr = str(shade["upper"]), str(shade["lower"])
        up_pts, lo_pts = [], []
        for i in range(41):
            xv = sa + (sb - sa) * (i / 40.0)
            uv, lv = _eval(u_expr, xv), _eval(l_expr, xv)
            if uv is not None and lv is not None:
                up_pts.append(f"{sx(xv):.1f},{sy(uv):.1f}")
                lo_pts.append(f"{sx(xv):.1f},{sy(lv):.1f}")
        if up_pts and lo_pts:
            parts.append(f'<polygon points="{" ".join(up_pts + list(reversed(lo_pts)))}" fill="rgba(191,219,254,0.65)" stroke="none"/>')

    # Curves
    for curve in spec.get("curves", []):
        if not isinstance(curve, dict) or not curve.get("expr"):
            continue
        expr = str(curve["expr"])
        color = str(curve.get("color", "#1e3a8a"))
        pts = []
        for i in range(81):
            xv = x_min + (x_max - x_min) * (i / 80.0)
            yv = _eval(expr, xv)
            if yv is not None:
                pts.append(f"{sx(xv):.1f},{sy(yv):.1f}")
        if len(pts) >= 2:
            parts.append(f'<polyline points="{" ".join(pts)}" fill="none" stroke="{html.escape(color)}" stroke-width="1.5"/>')
        if curve.get("label"):
            lx = float(curve.get("label_x", (x_min + x_max) / 2))
            ly = _eval(expr, lx)
            if ly is not None:
                parts.append(_halo_text(sx(lx) + 6, sy(ly) - 6, str(curve["label"]), anchor="start", fill=color))

    # Points & dashed guides
    for pt in spec.get("points", []):
        if not isinstance(pt, dict):
            continue
        pxv, pyv = float(pt.get("x", 0.0)), float(pt.get("y", 0.0))
        parts.append(f'<circle cx="{sx(pxv):.1f}" cy="{sy(pyv):.1f}" r="2.5" fill="#1e3a8a"/>')
        if pt.get("label"):
            parts.append(_halo_text(sx(pxv) + 6, sy(pyv) - 6, str(pt["label"]), anchor="start"))

    return _svg_wrap(width, height, "".join(parts))


def _render_polygon_circle_spec(spec: dict, width: int, height: int) -> str:
    cx, cy = width / 2, height / 2
    scale = float(spec.get("scale", min(width, height) * 0.36))
    parts: list[str] = []

    def pt_xy(p: Sequence[float]) -> tuple[float, float]:
        return cx + float(p[0]) * scale, cy - float(p[1]) * scale

    for c in spec.get("circles", []):
        if not isinstance(c, dict):
            continue
        mx, my = pt_xy(c.get("center", [0, 0]))
        r = float(c.get("r", 1.0)) * scale
        fill = str(c.get("fill", "none"))
        dash = ' stroke-dasharray="4,3"' if c.get("dashed") else ""
        parts.append(f'<circle cx="{mx:.1f}" cy="{my:.1f}" r="{r:.1f}" fill="{html.escape(fill)}" stroke="#111" stroke-width="1.2"{dash}/>')

    pts_map: dict[str, tuple[float, float]] = {}
    for name, coords in (spec.get("vertices") or {}).items():
        pts_map[str(name)] = pt_xy(coords)

    for seg in spec.get("edges", []):
        if not isinstance(seg, (list, tuple)) or len(seg) < 2:
            continue
        a, b = pts_map.get(str(seg[0])), pts_map.get(str(seg[1]))
        if a and b:
            dashed = len(seg) >= 3 and bool(seg[2])
            d_attr = ' stroke-dasharray="4,3"' if dashed else ""
            parts.append(f'<line x1="{a[0]:.1f}" y1="{a[1]:.1f}" x2="{b[0]:.1f}" y2="{b[1]:.1f}" stroke="#111" stroke-width="1.2"{d_attr}/>')

    for name, (vx, vy) in pts_map.items():
        parts.append(f'<circle cx="{vx:.1f}" cy="{vy:.1f}" r="2.2" fill="#1e3a8a"/>')
        dx = 9.0 if vx >= cx else -9.0
        dy = -7.0 if vy <= cy else 13.0
        parts.append(_halo_text(vx + dx, vy + dy, name, italic=True))

    return _svg_wrap(width, height, "".join(parts))


def _render_solid_3d_spec(spec: dict, width: int, height: int) -> str:
    verts = spec.get("vertices") or {}
    if not verts:
        return ""
    scale = float(spec.get("scale", 22.0))
    ox, oy = width / 2, height * 0.62

    def proj(coords: Sequence[float]) -> tuple[float, float]:
        x, y, z = float(coords[0]), float(coords[1]), float(coords[2])
        return ox - x * scale * 0.72 + y * scale, oy + x * scale * 0.34 - y * scale * 0.18 - z * scale

    pts_map = {str(k): proj(v) for k, v in verts.items()}
    parts: list[str] = []
    for edge in spec.get("edges", []):
        if not isinstance(edge, (list, tuple)) or len(edge) < 2:
            continue
        a, b = pts_map.get(str(edge[0])), pts_map.get(str(edge[1]))
        if a and b:
            dashed = len(edge) >= 3 and bool(edge[2])
            d_attr = ' stroke-dasharray="4,3"' if dashed else ""
            parts.append(f'<line x1="{a[0]:.1f}" y1="{a[1]:.1f}" x2="{b[0]:.1f}" y2="{b[1]:.1f}" stroke="#111" stroke-width="1.15"{d_attr}/>')

    for name, (pxv, pyv) in pts_map.items():
        parts.append(f'<circle cx="{pxv:.1f}" cy="{pyv:.1f}" r="2.0" fill="#1e3a8a"/>')
        dx = 8.0 if pxv >= ox else -9.0
        dy = -6.0 if pyv <= oy else 12.0
        parts.append(_halo_text(pxv + dx, pyv + dy, name, italic=True))

    return _svg_wrap(width, height, "".join(parts))


def render_generic_spec_svg(spec: dict, *, width: int = 270, height: int = 190) -> str:
    """Render a declarative JSON diagram spec into a clean SVG with haloed labels.

    Supported ``spec["kind"]``:
    - ``"function_plot"``: safe math curves, shaded region between curves, points.
    - ``"polygon_circle"``: circles, vertices, solid/dashed edges (cycle graphs, Pitot, Apollonius).
    - ``"solid_3d"``: generic isometric 3D polyhedra/Oxyz wireframe.
    """
    if not isinstance(spec, dict):
        return ""
    kind = str(spec.get("kind") or "").strip().lower()
    w = int(spec.get("width", width))
    h = int(spec.get("height", height))
    if kind == "function_plot":
        return _render_function_plot_spec(spec, w, h)
    if kind == "polygon_circle":
        return _render_polygon_circle_spec(spec, w, h)
    if kind == "solid_3d":
        return _render_solid_3d_spec(spec, w, h)
    return ""
