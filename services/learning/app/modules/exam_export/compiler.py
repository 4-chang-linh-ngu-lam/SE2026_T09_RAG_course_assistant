"""Sandboxed XeLaTeX compiler, error line mapper, PDF merger, and .tex bundler."""

from __future__ import annotations

import io
import os
import re
import signal
import subprocess
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from pypdf import PdfReader, PdfWriter

_TEX_MARKER_RE = re.compile(r"^%\s*LUMI_Q_START:([^\s]+)\s*$")
_TEX_ERROR_LINE_RE = re.compile(r"^l\.(\d+)\b")
# XeLaTeX: "Missing character: There is no 最 (U+6700) in font TeX Gyre Termes/OT:script=lat"
# The log wraps at 79 columns, so the font name and the closing "!" may be cut off.
_MISSING_GLYPH_RE = re.compile(r"Missing character: There is no (.) (?:\((U\+[0-9A-Fa-f]+)\) )?in font")


@dataclass(frozen=True)
class CompileResult:
    ok: bool
    pdf_bytes: bytes | None = None
    page_count: int = 0
    errors: list[dict[str, Any]] = field(default_factory=list)
    log_excerpt: str = ""


class LatexCompiler(Protocol):
    def compile_tex(
        self,
        filename: str,
        tex_source: str,
        *,
        timeout_seconds: float,
        assets: dict[str, bytes] | None = None,
    ) -> CompileResult: ...


ASSET_NAME_RE = re.compile(r"^fig-[0-9a-f]{16}\.(?:png|pdf)$")


def safe_asset_items(assets: dict[str, bytes] | None) -> list[tuple[str, bytes]]:
    """Only generated figure names (``fig-<sha16>.png|pdf``) may be written next to the .tex."""
    items = sorted((assets or {}).items())
    if any(not ASSET_NAME_RE.match(name) or not isinstance(data, bytes) for name, data in items):
        raise ValueError("invalid_export_asset")
    return items


def _question_at_line(lines: list[str], line_no: int) -> str:
    """Question id of the nearest LUMI_Q_START marker at or above ``line_no`` (1-based)."""
    idx = min(max(line_no - 1, 0), len(lines) - 1) if lines else 0
    while idx >= 0 and lines:
        m = _TEX_MARKER_RE.match(lines[idx].strip())
        if m:
            return m.group(1)
        idx -= 1
    return ""


def missing_glyph_errors(tex_source: str, log_text: str) -> list[dict[str, Any]]:
    """XeLaTeX only logs a character the font lacks and prints a blank in its place.

    A blank in an exam silently changes the question, so each missing glyph is
    reported as an error, mapped to the first question that contains it.
    """
    lines = tex_source.splitlines()
    errors: list[dict[str, Any]] = []
    seen: set[str] = set()
    for match in _MISSING_GLYPH_RE.finditer(log_text):
        char, code = match.group(1), match.group(2) or ""
        if char in seen:
            continue
        seen.add(char)
        line_no = next((i for i, line in enumerate(lines, start=1) if char in line), 0)
        label = f"'{char}' ({code})" if code else f"'{char}'"
        errors.append(
            {
                "question_id": _question_at_line(lines, line_no) if line_no else "",
                "line": line_no,
                "message": (
                    f"Phông chữ của đề không có ký tự {label}; ký tự sẽ bị bỏ trống trong PDF. "
                    "Hãy viết lại bằng công thức LaTeX (ví dụ $\\sqrt{2}$, $\\approx$)."
                ),
            }
        )
    return errors


def parse_tex_log_errors(tex_source: str, log_text: str) -> list[dict[str, Any]]:
    """Map XeLaTeX '! ...' and 'l.<line>' errors back to LUMI_Q_START question markers."""
    lines = tex_source.splitlines()
    log_lines = log_text.splitlines()
    errors: list[dict[str, Any]] = []
    pending_message: str | None = None

    for line in log_lines:
        if line.startswith("! "):
            pending_message = line[2:].strip()
            continue
        m_line = _TEX_ERROR_LINE_RE.match(line.strip())
        if m_line:
            line_no = int(m_line.group(1))
            errors.append(
                {
                    "question_id": _question_at_line(lines, line_no),
                    "line": line_no,
                    "message": pending_message or "Lỗi cú pháp LaTeX khi biên dịch PDF.",
                }
            )
            pending_message = None

    if pending_message:
        errors.append({"question_id": "", "line": 0, "message": pending_message})
    return errors


def count_pdf_pages(pdf_bytes: bytes) -> int:
    reader = PdfReader(io.BytesIO(pdf_bytes))
    return len(reader.pages)


def merge_pdfs(pdf_chunks: list[bytes]) -> tuple[bytes, int]:
    """Merge multiple PDF byte payloads into a single PDF and return (bytes, total_pages)."""
    writer = PdfWriter()
    for chunk in pdf_chunks:
        reader = PdfReader(io.BytesIO(chunk))
        for page in reader.pages:
            writer.add_page(page)
    out = io.BytesIO()
    writer.write(out)
    merged = out.getvalue()
    return merged, len(writer.pages)


def build_tex_source_zip(tex_files: dict[str, str], assets: dict[str, bytes] | None = None) -> bytes:
    """Create a ZIP bundle containing all .tex files plus build instructions."""
    buf = io.BytesIO()
    readme = (
        "Lumi Exam LaTeX Bundle (THPT 2025)\n"
        "==================================\n"
        "Bien dich bang XeLaTeX (Overleaf: Menu -> Compiler -> XeLaTeX):\n"
        "  xelatex -interaction=nonstopmode De_101.tex\n"
        "Chay 2 lan de cap nhat dung so trang Trang X/Y.\n"
    )
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("README.txt", readme.encode("utf-8"))
        for fname in sorted(tex_files):
            zf.writestr(fname, tex_files[fname].encode("utf-8"))
        for name, data in safe_asset_items(assets):
            zf.writestr(name, data)
    return buf.getvalue()


class XeLaTeXCompiler:
    """Isolated two-pass XeLaTeX compiler with strict texmf.cnf restrictions."""

    def __init__(self, binary: str = "xelatex") -> None:
        self.binary = binary

    def compile_tex(
        self,
        filename: str,
        tex_source: str,
        *,
        timeout_seconds: float = 30.0,
        assets: dict[str, bytes] | None = None,
    ) -> CompileResult:
        safe_name = Path(filename).name
        if not safe_name.endswith(".tex"):
            safe_name = f"{safe_name}.tex"
        stem = Path(safe_name).stem

        with tempfile.TemporaryDirectory(prefix="lumi-tex-") as tmp_str:
            tmpdir = Path(tmp_str)
            texmf_cnf = tmpdir / "texmf.cnf"
            texmf_cnf.write_text(
                "openin_any = p\n"
                "openout_any = p\n"
                "shell_escape = f\n"
                "shell_escape_commands =\n",
                encoding="utf-8",
            )
            tex_path = tmpdir / safe_name
            tex_path.write_text(tex_source, encoding="utf-8")
            for name, data in safe_asset_items(assets):
                (tmpdir / name).write_bytes(data)

            env = {
                **os.environ,
                "TEXMFCNF": f"{tmpdir}{os.pathsep}",
                "HOME": str(tmpdir),
                "XDG_CACHE_HOME": str(tmpdir / "cache"),
                "TEXMFVAR": str(tmpdir / "texmf-var"),
            }
            cmd = [
                self.binary,
                "-interaction=nonstopmode",
                "-halt-on-error",
                "-no-shell-escape",
                f"-output-directory={tmpdir}",
                str(tex_path),
            ]

            combined_log = ""
            for _ in range(2):
                try:
                    proc = subprocess.Popen(
                        cmd,
                        cwd=tmpdir,
                        env=env,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        start_new_session=(os.name != "nt"),
                    )
                    try:
                        stdout, stderr = proc.communicate(timeout=timeout_seconds)
                    except subprocess.TimeoutExpired:
                        if os.name != "nt":
                            try:
                                os.killpg(proc.pid, signal.SIGKILL)
                            except ProcessLookupError:
                                pass
                        proc.kill()
                        proc.communicate()
                        raise
                except subprocess.TimeoutExpired:
                    return CompileResult(
                        ok=False,
                        errors=[
                            {
                                "question_id": "",
                                "line": 0,
                                "message": f"Quá thời gian biên dịch XeLaTeX ({timeout_seconds:.0f}s) cho {safe_name}.",
                            }
                        ],
                    )
                except FileNotFoundError:
                    return CompileResult(
                        ok=False,
                        errors=[
                            {
                                "question_id": "",
                                "line": 0,
                                "message": f"Không tìm thấy trình biên dịch '{self.binary}' trong worker.",
                            }
                        ],
                    )
                combined_log = (stdout or "") + "\n" + (stderr or "")
                log_file = tmpdir / f"{stem}.log"
                if log_file.is_file():
                    combined_log = log_file.read_text(encoding="utf-8", errors="replace")
                if proc.returncode != 0:
                    parsed = parse_tex_log_errors(tex_source, combined_log)
                    if not parsed:
                        parsed = [
                            {
                                "question_id": "",
                                "line": 0,
                                "message": f"XeLaTeX thoát với mã {proc.returncode}.",
                            }
                        ]
                    return CompileResult(
                        ok=False,
                        errors=parsed,
                        log_excerpt=combined_log[-2000:],
                    )

            pdf_path = tmpdir / f"{stem}.pdf"
            if not pdf_path.is_file():
                return CompileResult(
                    ok=False,
                    errors=[{"question_id": "", "line": 0, "message": "Không tạo được tệp PDF đầu ra."}],
                    log_excerpt=combined_log[-2000:],
                )
            missing = missing_glyph_errors(tex_source, combined_log)
            if missing:
                return CompileResult(ok=False, errors=missing, log_excerpt=combined_log[-2000:])
            pdf_bytes = pdf_path.read_bytes()
            return CompileResult(
                ok=True,
                pdf_bytes=pdf_bytes,
                page_count=count_pdf_pages(pdf_bytes),
                log_excerpt=combined_log[-1000:],
            )
