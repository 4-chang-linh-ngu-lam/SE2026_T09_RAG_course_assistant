"""Question figures follow their document's access (image rule, owner decision 08/12)."""

import io
import zipfile
from uuid import UUID, uuid4

import pytest
from conftest import publish_assessment, start_attempt
from test_exam_export import FakeLatexCompiler, _thpt_sample_payload

from app.common.errors import AppError
from app.integrations.document_client import ActiveGrant, GrantSnapshot
from app.modules.bank.grading_engine import normalize_ai_blocks, visible_blocks
from app.modules.exam_export.compiler import build_tex_source_zip
from app.modules.exam_export.service import process_next_export_job

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


def _figure(grant, block_id, caption):
    return {
        "kind": "image",
        "caption": caption,
        "document_id": str(grant.document_id),
        "document_version_id": str(grant.document_version_id),
        "block_id": block_id,
        "page": 3,
    }


def _library(world):
    world.document.library_owner_id = world.primary.id
    world.document.library_grant = ActiveGrant(
        document_id=uuid4(),
        document_version_id=uuid4(),
        source_id="lib-figure-source",
        title="Thu vien GV",
        version_number=1,
        access_scope="TEACHER_LIBRARY",
    )
    return world.document.library_grant


def _serve_figures(world, png=PNG):
    calls = []

    async def figure_png(document_id, version_id, block_id, correlation_id):
        calls.append(block_id)
        if block_id == "missing":
            raise AppError(404)
        return png

    world.document.figure_png = figure_png
    return calls


def test_ai_figure_reference_is_validated_and_never_carries_bytes():
    grant = ActiveGrant(document_id=uuid4(), document_version_id=uuid4(), source_id="s")
    ref = _figure(grant, "p3-b7", "Hình 3")
    assert normalize_ai_blocks([{**ref, "data": "ignored"}]) == [ref]
    for bad in (
        {**ref, "document_id": "not-a-uuid"},
        {**ref, "block_id": ""},
        {**ref, "page": 0},
        {**ref, "caption": "x" * 301},
    ):
        with pytest.raises(AppError):
            normalize_ai_blocks([bad])


def test_visible_blocks_hide_library_and_revoked_figures_from_students():
    shared = ActiveGrant(document_id=uuid4(), document_version_id=uuid4(), source_id="a")
    library = ActiveGrant(
        document_id=uuid4(), document_version_id=uuid4(), source_id="b", access_scope="TEACHER_LIBRARY"
    )
    table = {"kind": "table", "caption": "", "headers": ["x"], "rows": [["1"]]}
    blocks = [_figure(shared, "f1", "A"), _figure(library, "f2", "B"), table]
    grants = GrantSnapshot(class_id=uuid4(), school_id=uuid4(), grants=(shared, library))
    assert [b.get("block_id") for b in visible_blocks(blocks, grants)] == ["f1", None]
    assert [b.get("block_id") for b in visible_blocks(blocks, grants, include_library=True)] == ["f1", "f2", None]
    # Revoked share or Document unavailable: only non-figure content remains.
    assert visible_blocks(blocks, None) == [table]


def test_student_attempt_shows_only_figures_of_documents_shared_with_the_class(world):
    library = _library(world)
    question = {
        "id": "q1",
        "type": "single_choice",
        "prompt": "Quan sát hình sau.",
        "points": 5,
        "options": [{"id": "a", "text": "Đèn sáng"}, {"id": "b", "text": "Đèn tắt"}],
        "key": "a",
        "explanation": "Mạch kín.",
        "blocks": [_figure(world.document.grant, "shared-fig", "Hình 1"), _figure(library, "lib-fig", "Hình 2")],
    }
    pub_path, _ = publish_assessment(world, questions=[question])
    attempt_path, _ = start_attempt(world, pub_path)
    attempt = world.call("GET", attempt_path, world.student).json()
    blocks = attempt["questions"][0]["blocks"]
    assert [b["block_id"] for b in blocks] == ["shared-fig"]
    assert str(library.document_id) not in str(attempt)


def _publish_with_figures(world):
    library = _library(world)
    settings, questions = _thpt_sample_payload(world, with_teacher_library=True)
    questions[0]["blocks"] = [
        _figure(world.document.grant, "shared-fig", "Hình 1. Sơ đồ"),
        _figure(library, "lib-fig", "Hình 2"),
        _figure(world.document.grant, "missing", "Hình 3"),
    ]
    _pub_path, published = publish_assessment(world, settings=settings, questions=questions)
    return f"{world.base}/activities/{published['assessment_id']}/versions/{published['version_id']}/exports"


class AssetCompiler(FakeLatexCompiler):
    def __init__(self):
        super().__init__()
        self.assets: list[dict[str, bytes]] = []

    def compile_tex(self, filename, tex_source, *, timeout_seconds=30.0, assets=None):
        self.assets.append(dict(assets or {}))
        return super().compile_tex(filename, tex_source, timeout_seconds=timeout_seconds)


def _export(world, url, mode):
    return world.call(
        "POST",
        url,
        world.primary,
        expected=201,
        json={"form_codes": ["101"], "seed": 7, "audience_mode": mode, "artifacts": ["exam_pdfs", "tex_source_zip"]},
    ).json()


def test_exam_print_includes_only_allowed_figures_and_drops_temp_copies(world):
    calls = _serve_figures(world)
    url = _publish_with_figures(world)
    blob_dir = world.client.app.state.blob_store.root

    teacher = _export(world, url, "TEACHER_FULL")
    student = _export(world, url, "STUDENT_SAFE")
    # Library figure fetched for the teacher print only; the missing one is skipped, not fatal.
    assert sorted(calls) == ["lib-fig", "missing", "missing", "shared-fig", "shared-fig"]

    compiler = AssetCompiler()
    store = world.client.app.state.blob_store
    assert process_next_export_job(world.database, store, compiler) == UUID(teacher["id"])
    teacher_tex = compiler.calls[-1][1]
    assert teacher_tex.count("\\includegraphics") == 2
    assert "\\usepackage{graphicx}" in teacher_tex
    name = next(iter(compiler.assets[-1]))
    assert name.startswith("fig-") and compiler.assets[-1][name] == PNG

    assert process_next_export_job(world.database, store, compiler) == UUID(student["id"])
    student_tex = compiler.calls[-1][1]
    assert student_tex.count("\\includegraphics") == 1
    assert "Hình 2" not in student_tex and "Hình 1. Sơ đồ" in student_tex

    # The zip carries the figure next to the .tex so it compiles on Overleaf.
    done = world.call("GET", f"{world.base}/exam-exports/{student['id']}", world.primary).json()
    zip_file = next(f for f in done["files"] if f["kind"] == "tex_source_zip")
    raw = world.call(
        "GET", f"{world.base}/exam-exports/{student['id']}/files/{zip_file['file_id']}", world.primary
    ).content
    assert name in zipfile.ZipFile(io.BytesIO(raw)).namelist()

    # Temporary figure copies are gone; only the produced artifacts remain.
    remaining = {p.name for p in blob_dir.iterdir()}
    produced = {f["blob_ref"] for job in (teacher, student) for f in _files(world, job["id"])}
    assert remaining == produced


def _files(world, job_id):
    with world.database.SessionLocal() as session:
        from app.modules.exam_export.models import ExamExportJob

        return list(session.get(ExamExportJob, UUID(job_id)).output_files_json)


def test_revoked_document_figure_is_left_out_of_new_prints(world):
    calls = _serve_figures(world)
    url = _publish_with_figures(world)
    world.document.revoked = True
    job = _export(world, url, "STUDENT_SAFE")
    assert calls == []
    compiler = AssetCompiler()
    assert process_next_export_job(world.database, world.client.app.state.blob_store, compiler) == UUID(job["id"])
    assert "\\includegraphics" not in compiler.calls[-1][1]


def test_only_generated_figure_names_are_written_next_to_the_tex():
    with pytest.raises(ValueError):
        build_tex_source_zip({"a.tex": ""}, {"../evil.png": PNG})
    with pytest.raises(ValueError):
        build_tex_source_zip({"a.tex": ""}, {"fig-0123456789abcdef.tex": PNG})
