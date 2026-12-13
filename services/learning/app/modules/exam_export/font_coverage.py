"""Which characters the exam fonts can print (measured, not guessed).

XeLaTeX prints a blank for a character its font lacks. The exam templates use
TeX Gyre Termes for text and Latin Modern Math as a symbol fallback
(``\\lumisymbol``). ``font_coverage.json`` records, as code point ranges, what
each font covers for letters, digits, punctuation and symbols in U+00A0–U+2BFF.

Re-measure inside the LaTeX worker image after changing fonts or TeX Live:

    docker compose run --rm --no-deps learning-latex-worker \\
        python -m app.modules.exam_export.font_coverage --write
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import unicodedata
from bisect import bisect_right
from functools import lru_cache
from pathlib import Path

COVERAGE_PATH = Path(__file__).resolve().parent / "font_coverage.json"
TEXT_FONT_FILE = "texgyretermes-regular.otf"
SYMBOL_FONT_FILE = "latinmodern-math.otf"
PROBE_START, PROBE_END = 0xA0, 0x2C00


def _to_ranges(code_points: set[int]) -> list[list[int]]:
    ranges: list[list[int]] = []
    for cp in sorted(code_points):
        if ranges and cp == ranges[-1][1] + 1:
            ranges[-1][1] = cp
        else:
            ranges.append([cp, cp])
    return ranges


class _RangeSet:
    def __init__(self, ranges: list[list[int]]):
        self.starts = [r[0] for r in ranges]
        self.ends = [r[1] for r in ranges]

    def __contains__(self, cp: int) -> bool:
        i = bisect_right(self.starts, cp) - 1
        return i >= 0 and cp <= self.ends[i]


@lru_cache(maxsize=1)
def _coverage() -> tuple[_RangeSet, _RangeSet]:
    data = json.loads(COVERAGE_PATH.read_text(encoding="utf-8"))
    return _RangeSet(data["text_font"]), _RangeSet(data["symbol_font"])


def is_measured(ch: str) -> bool:
    """Whether ``font_coverage.json`` knows this character (else only the compiler guard does)."""
    return PROBE_START <= ord(ch) < PROBE_END and unicodedata.category(ch)[0] in "LNPS"


def in_text_font(ch: str) -> bool:
    if ord(ch) < PROBE_START:
        return True  # ASCII (escaped separately) and C1 controls (rejected elsewhere)
    if not is_measured(ch):
        return True  # outside the measured range or a combining mark: leave to the guard
    return ord(ch) in _coverage()[0]


def in_symbol_font(ch: str) -> bool:
    return ord(ch) in _coverage()[1]


# --- measuring (runs only inside an image with XeLaTeX) ------------------------------------


def _probe_missing(font_file: str, chars: str) -> set[int]:
    body = "\n\n".join(chars[i : i + 60] for i in range(0, len(chars), 60))
    tex = (
        "\\documentclass{article}\\usepackage{fontspec}"
        f"\\setmainfont{{{font_file}}}\\begin{{document}}\n{body}\n\\end{{document}}\n"
    )
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        (work / "p.tex").write_text(tex, encoding="utf-8")
        subprocess.run(
            ["xelatex", "-interaction=nonstopmode", "p.tex"],
            cwd=work,
            capture_output=True,
            timeout=900,
            check=False,
        )
        log = (work / "p.log").read_text(encoding="utf-8", errors="replace")
    log = re.sub(r"\n(?!Missing)", "", log)  # undo TeX's 79-column log wrapping
    found = re.findall(r"Missing character: There is no .*? \(U\+([0-9A-F]+)\)", log)
    return {int(cp, 16) for cp in found}


def measure() -> dict[str, object]:
    probed = {
        cp
        for cp in range(PROBE_START, PROBE_END)
        if unicodedata.category(chr(cp))[0] in "LNPS"
    }
    chars = "".join(chr(cp) for cp in sorted(probed))
    text_ok = probed - _probe_missing(TEXT_FONT_FILE, chars)
    symbol_ok = (probed - text_ok) - _probe_missing(SYMBOL_FONT_FILE, chars)
    return {
        "text_font_file": TEXT_FONT_FILE,
        "symbol_font_file": SYMBOL_FONT_FILE,
        "range": [PROBE_START, PROBE_END - 1],
        "categories": "L N P S",
        "text_font": _to_ranges(text_ok),
        "symbol_font": _to_ranges(symbol_ok),
    }


if __name__ == "__main__":
    result = measure()
    if "--write" in sys.argv:
        COVERAGE_PATH.write_text(json.dumps(result, separators=(",", ":")) + "\n", encoding="utf-8")
    print(
        f"text font covers {sum(b - a + 1 for a, b in result['text_font'])} code points, "
        f"symbol fallback adds {sum(b - a + 1 for a, b in result['symbol_font'])}"
    )
