"""Business logic and worker orchestration for LaTeX / PDF exam exports."""

from __future__ import annotations

import copy
import hashlib
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.common.audit import record_audit_event
from app.common.db import Database, ensure_utc, utcnow, write_transaction
from app.common.errors import AppError
from app.integrations.core_client import CurrentUser
from app.integrations.document_client import (
    MAX_FIGURE_BYTES,
    GrantSnapshot,
    optional_figure_png,
)
from app.modules.bank.grading_engine import (
    canonical_content_sha256,
    mask_current_source,
    public_block,
    visible_blocks,
)
from app.modules.bank.models import Activity, ActivityKind, ActivityVersion
from app.modules.exam_export.compiler import (
    LatexCompiler,
    build_tex_source_zip,
    merge_pdfs,
)
from app.modules.exam_export.latex_sanitizer import (
    LatexSanitizationError,
    lint_group_latex,
    lint_question_latex,
    sanitize_plain_text,
)
from app.modules.exam_export.models import ExamExportJob, ExamExportStatus
from app.modules.exam_export.schemas import CreateExamExportRequest
from app.modules.exam_export.shuffler import build_forms_manifest, generate_exam_forms
from app.modules.exam_export.tex_builder import build_export_tex_bundle
from app.storage.blob_store import BlobStore


def _is_question_reviewed(q: dict[str, Any]) -> bool:
    return bool(q.get("reviewed") or q.get("isReviewed"))


def _get_exportable_activity(
    session: Session, school_id: UUID, class_id: UUID, activity_id: UUID
) -> Activity:
    activity = session.scalar(
        select(Activity).where(
            Activity.id == activity_id,
            Activity.school_id == school_id,
            Activity.class_id == class_id,
            Activity.kind.in_((ActivityKind.ASSESSMENT, ActivityKind.PRACTICE)),
        )
    )
    if activity is None:
        raise AppError(404)
    return activity


def _class_grants_only(grants: GrantSnapshot | None) -> GrantSnapshot | None:
    if grants is None:
        return None
    return grants.model_copy(
        update={
            "grants": tuple(
                grant
                for grant in grants.grants
                if getattr(grant, "access_scope", "CLASS_GRANT") == "CLASS_GRANT"
            )
        }
    )


def _strip_sources_for_student(
    settings: dict[str, Any],
    questions: list[dict[str, Any]],
    grants: GrantSnapshot | None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Enforce Rule B6/B7: hide TEACHER_LIBRARY and revoked sources from student-safe exports."""
    safe_grants = _class_grants_only(grants)
    clean_settings = copy.deepcopy(settings)
    for key in ("question_groups", "questionGroups"):
        groups = clean_settings.get(key)
        if isinstance(groups, list):
            for grp in groups:
                if not isinstance(grp, dict):
                    continue
                if "source_ref" in grp:
                    grp["source_ref"] = mask_current_source(grp.get("source_ref"), safe_grants)
                if "sourceRef" in grp:
                    grp["sourceRef"] = mask_current_source(grp.get("sourceRef"), safe_grants)

    clean_questions = copy.deepcopy(questions)
    for q in clean_questions:
        if "source" in q:
            q["source"] = mask_current_source(q.get("source"), safe_grants)
        if "sourceRef" in q:
            q["sourceRef"] = mask_current_source(q.get("sourceRef"), safe_grants)
        if isinstance(q.get("blocks"), list):
            # Visuals lose spec/engine and solution-placed ones are dropped; images stay (their
            # access is enforced when the figures are fetched).
            q["blocks"] = [
                shown
                for shown in (public_block(b, audience="student") for b in q["blocks"])
                if shown is not None
            ]
    return clean_settings, clean_questions


MAX_EXPORT_FIGURES = 40
FigureKey = tuple[str, str, str]


def _figure_key(block: dict[str, Any]) -> FigureKey:
    return (
        str(block.get("document_id")),
        str(block.get("document_version_id")),
        str(block.get("block_id")),
    )


async def prepare_export_figures(
    session: Session,
    scope: tuple[UUID, UUID, UUID],
    version_id: UUID,
    *,
    grants: GrantSnapshot | None,
    include_library: bool,
    document: object,
    blob_store: BlobStore,
    correlation_id: str,
) -> dict[FigureKey, dict[str, str]]:
    """Fetch the figures this print may show, now, and park them in the blob store.

    Image rule (owner decision 08/12): a figure follows its document's current access.
    Student-safe prints use class grants only; teacher prints may also use the teacher's
    library. A figure that is revoked, unknown or unavailable is left out of the print.
    """
    school_id, class_id, activity_id = scope
    activity = _get_exportable_activity(session, school_id, class_id, activity_id)
    version = session.scalar(
        select(ActivityVersion).where(
            ActivityVersion.id == version_id, ActivityVersion.activity_id == activity.id
        )
    )
    figures: dict[FigureKey, dict[str, str]] = {}
    if version is None or grants is None:
        session.rollback()
        return figures
    content_snapshot = list(version.content_snapshot_json or [])
    # Release DB connection before awaiting up to 40 Document PNG HTTP calls + disk writes.
    session.rollback()
    try:
        for question in content_snapshot:
            blocks = question.get("blocks") if isinstance(question, dict) else None
            for block in visible_blocks(
                blocks,
                grants,
                include_library=include_library,
                # Teacher prints (library figures allowed) are teacher views; student-safe is not.
                audience="teacher" if include_library else "student",
            ):
                key = _figure_key(block)
                if block.get("kind") != "image" or key in figures:
                    continue
                if len(figures) >= MAX_EXPORT_FIGURES:
                    break
                png = await optional_figure_png(document, *key, correlation_id)
                if png is None:
                    continue
                name = f"fig-{hashlib.sha256(png).hexdigest()[:16]}.png"
                same = next((f for f in figures.values() if f["name"] == name), None)
                if same is not None:  # identical image: one file serves both references
                    figures[key] = same
                    continue
                stored = blob_store.put(
                    file_name="figure.png",
                    mime_type="image/png",
                    content=png,
                    max_bytes=MAX_FIGURE_BYTES,
                )
                figures[key] = {"name": name, "blob_ref": stored.blob_ref}
    except BaseException:
        discard_export_figures(blob_store, figures)
        raise
    return figures


def discard_export_figures(blob_store: BlobStore, figures: dict[FigureKey, dict[str, str]]) -> None:
    for figure in {f["blob_ref"]: f for f in figures.values()}.values():
        try:
            blob_store.delete(figure["blob_ref"])
        except AppError:
            continue


def _attach_figures(
    questions: list[dict[str, Any]], figures: dict[FigureKey, dict[str, str]]
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Replace image references by the fetched file names; drop figures not fetched."""
    used: dict[str, str] = {}
    for question in questions:
        blocks = question.get("blocks")
        if not isinstance(blocks, list):
            continue
        kept: list[Any] = []
        for block in blocks:
            if not isinstance(block, dict) or block.get("kind") != "image":
                kept.append(block)
                continue
            figure = figures.get(_figure_key(block))
            if figure is None:
                continue
            used[figure["name"]] = figure["blob_ref"]
            kept.append(
                {"kind": "image", "caption": str(block.get("caption") or ""), "asset": figure["name"]}
            )
        if kept:
            question["blocks"] = kept
        else:
            question.pop("blocks", None)
    return questions, [{"name": n, "blob_ref": r} for n, r in sorted(used.items())]


def _lint_snapshot(
    questions: list[dict[str, Any]],
    question_groups: list[dict[str, Any]],
    header_override: dict[str, Any] | None = None,
) -> list[dict[str, str]]:
    errors: list[dict[str, str]] = []
    for grp in question_groups:
        if isinstance(grp, dict):
            errors.extend(lint_group_latex(grp))
    for q in questions:
        if isinstance(q, dict):
            errors.extend(lint_question_latex(q))
    if header_override:
        for k, v in header_override.items():
            if isinstance(v, str) and v:
                try:
                    sanitize_plain_text(v, field=f"header.{k}")
                except LatexSanitizationError as exc:
                    errors.append(
                        {
                            "question_id": "",
                            "field": f"header.{k}",
                            "detail": exc.detail,
                            "offending_token": exc.offending_token,
                        }
                    )
    return errors


def lint_exam_latex_payload(
    questions: list[dict[str, Any]],
    question_groups: list[dict[str, Any]],
) -> dict[str, Any]:
    errors = _lint_snapshot(questions, question_groups)
    return {"valid": not errors, "errors": errors}


def _export_view(job: ExamExportJob) -> dict[str, Any]:
    public_files = [
        {
            "file_id": f["file_id"],
            "kind": f["kind"],
            "form_code": f.get("form_code"),
            "filename": f["filename"],
            "mime_type": f["mime_type"],
            "size_bytes": f["size_bytes"],
            "page_count": f.get("page_count", 0),
            "sha256": f["sha256"],
        }
        for f in (job.output_files_json or [])
    ]
    return {
        "id": job.id,
        "school_id": job.school_id,
        "class_id": job.class_id,
        "activity_id": job.activity_id,
        "activity_version_id": job.activity_version_id,
        "content_sha256": job.content_sha256,
        "requested_by": job.requested_by,
        "status": job.status,
        "config": job.config_json,
        "forms_manifest": job.forms_manifest_json,
        "files": public_files,
        "compile_errors": job.compile_errors_json or [],
        "error_code": job.error_code,
        "started_at": ensure_utc(job.started_at) if job.started_at else None,
        "completed_at": ensure_utc(job.completed_at) if job.completed_at else None,
        "created_at": ensure_utc(job.created_at),
        "updated_at": ensure_utc(job.updated_at),
    }


def create_export_job(
    session: Session,
    scope: tuple[UUID, UUID, UUID],
    version_id: UUID,
    actor: CurrentUser,
    body: CreateExamExportRequest,
    *,
    grants: GrantSnapshot | None,
    correlation_id: str,
    figures: dict[FigureKey, dict[str, str]] | None = None,
) -> dict[str, Any]:
    school_id, class_id, activity_id = scope
    with write_transaction(session):
        activity = _get_exportable_activity(session, school_id, class_id, activity_id)
        version = session.scalar(
            select(ActivityVersion).where(
                ActivityVersion.id == version_id,
                ActivityVersion.activity_id == activity.id,
            )
        )
        if version is None:
            raise AppError(404)

        raw_questions = list(version.content_snapshot_json or [])
        if not raw_questions:
            raise AppError(422, "NO_QUESTIONS")
        if not all(_is_question_reviewed(q) for q in raw_questions):
            raise AppError(422, "UNREVIEWED_QUESTIONS")

        raw_settings = dict(version.settings_json or {})
        raw_groups = list(
            raw_settings.get("question_groups") or raw_settings.get("questionGroups") or []
        )
        lint_errors = _lint_snapshot(raw_questions, raw_groups, body.header_override)
        if lint_errors:
            raise AppError(422, "INVALID_LATEX_SYNTAX")

        if body.audience_mode == "STUDENT_SAFE":
            snap_settings, snap_questions = _strip_sources_for_student(
                raw_settings, raw_questions, grants
            )
        else:
            snap_settings = copy.deepcopy(raw_settings)
            snap_questions = copy.deepcopy(raw_questions)
        snap_questions, figure_assets = _attach_figures(snap_questions, figures or {})

        content_sha = canonical_content_sha256(snap_questions, snap_settings)
        seed = (
            body.seed
            if body.seed is not None
            else int.from_bytes(uuid4().bytes[:4], "big") % (2**31 - 1)
        )
        config_json = {
            "form_codes": list(body.form_codes),
            "seed": seed,
            "template_id": body.template_id,
            "audience_mode": body.audience_mode,
            "artifacts": list(body.artifacts),
            "sort_by_difficulty": body.sort_by_difficulty,
            "header_override": copy.deepcopy(body.header_override) if body.header_override else None,
        }
        snapshot_json = {
            "activity_title": activity.title,
            "activity_topic": activity.topic,
            "version_number": version.version_number,
            "settings": snap_settings,
            "questions": snap_questions,
            # Figure PNGs fetched at request time (access checked then); removed after the job.
            "figure_assets": figure_assets,
        }

        job = ExamExportJob(
            school_id=school_id,
            class_id=class_id,
            activity_id=activity.id,
            activity_version_id=version.id,
            content_sha256=content_sha,
            requested_by=actor.id,
            status=ExamExportStatus.QUEUED,
            config_json=config_json,
            snapshot_json=snapshot_json,
            output_files_json=[],
            compile_errors_json=[],
        )
        session.add(job)
        session.flush()
        record_audit_event(
            session,
            correlation_id=correlation_id,
            school_id=school_id,
            class_id=class_id,
            actor_id=actor.id,
            actor_roles=actor.roles,
            action="EXAM_EXPORT_REQUESTED",
            target_type="EXAM_EXPORT",
            target_id=job.id,
            metadata={
                "activity_id": str(activity.id),
                "version_id": str(version.id),
                "audience_mode": body.audience_mode,
                "form_codes": list(body.form_codes),
            },
        )
        session.refresh(job)
        return _export_view(job)


def list_export_jobs(
    session: Session, scope: tuple[UUID, UUID, UUID], version_id: UUID
) -> list[dict[str, Any]]:
    school_id, class_id, activity_id = scope
    _get_exportable_activity(session, school_id, class_id, activity_id)
    rows = session.scalars(
        select(ExamExportJob)
        .where(
            ExamExportJob.school_id == school_id,
            ExamExportJob.class_id == class_id,
            ExamExportJob.activity_id == activity_id,
            ExamExportJob.activity_version_id == version_id,
        )
        .order_by(desc(ExamExportJob.created_at), desc(ExamExportJob.id))
        .limit(50)
    )
    return [_export_view(row) for row in rows]


def _get_scoped_export_job(
    session: Session, school_id: UUID, class_id: UUID, export_id: UUID
) -> ExamExportJob:
    job = session.scalar(
        select(ExamExportJob).where(
            ExamExportJob.id == export_id,
            ExamExportJob.school_id == school_id,
            ExamExportJob.class_id == class_id,
        )
    )
    if job is None:
        raise AppError(404)
    return job


def get_export_job(
    session: Session, school_id: UUID, class_id: UUID, export_id: UUID
) -> dict[str, Any]:
    return _export_view(_get_scoped_export_job(session, school_id, class_id, export_id))


def download_export_file(
    session: Session,
    blob_store: BlobStore,
    school_id: UUID,
    class_id: UUID,
    export_id: UUID,
    file_id: str,
) -> tuple[bytes, str, str]:
    job = _get_scoped_export_job(session, school_id, class_id, export_id)
    if job.status != ExamExportStatus.COMPLETED:
        raise AppError(409, "EXAM_EXPORT_NOT_READY")
    entry = next(
        (f for f in (job.output_files_json or []) if str(f.get("file_id")) == file_id),
        None,
    )
    if entry is None:
        raise AppError(404)
    content = blob_store.get(str(entry["blob_ref"]))
    return content, str(entry["filename"]), str(entry["mime_type"])


def process_next_export_job(
    database: Database,
    blob_store: BlobStore,
    compiler: LatexCompiler,
    *,
    timeout_seconds: float = 30.0,
    max_artifact_bytes: int = 50 * 1024 * 1024,
) -> UUID | None:
    """Claim one QUEUED exam export job, compile artifacts, and persist blobs + manifest."""
    with database.SessionLocal() as session, write_transaction(session):
        job = session.scalar(
            select(ExamExportJob)
            .where(ExamExportJob.status == ExamExportStatus.QUEUED)
            .order_by(ExamExportJob.created_at, ExamExportJob.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if job is None:
            return None
        job.status = ExamExportStatus.RUNNING
        job.started_at = utcnow()
        job.error_code = None
        job.compile_errors_json = []
        job_id = job.id
        config = dict(job.config_json)
        snapshot = dict(job.snapshot_json)

    form_codes = list(config["form_codes"])
    seed = int(config["seed"])
    audience_mode = str(config["audience_mode"])
    artifacts = list(config["artifacts"])
    wanted = set(artifacts)
    sort_by_difficulty = bool(config.get("sort_by_difficulty", False))
    header_override = config.get("header_override")

    pending_artifacts: list[tuple[str, str | None, str, str, bytes, int]] = []
    manifest: dict[str, Any] | None = None
    compile_errors: list[dict[str, Any]] = []
    error_code: str | None = None

    figure_assets = [a for a in snapshot.get("figure_assets") or [] if isinstance(a, dict)]
    assets: dict[str, bytes] = {}
    try:
        for asset in figure_assets:
            assets[str(asset["name"])] = blob_store.get(str(asset["blob_ref"]))
        extra = {"assets": assets} if assets else {}
        forms = generate_exam_forms(
            snapshot,
            form_codes=form_codes,
            seed=seed,
            sort_by_difficulty=sort_by_difficulty,
            header_override=header_override,
        )
        manifest = build_forms_manifest(forms, seed=seed)
        tex_bundle = build_export_tex_bundle(
            forms, snapshot, audience_mode=audience_mode, artifacts=artifacts
        )

        # Compile individual form PDFs if exam_pdfs or merged_exam_pdf is requested.
        exam_pdf_bytes: list[bytes] = []
        if {"exam_pdfs", "merged_exam_pdf"} & wanted:
            for code in form_codes:
                fname = f"De_{code}.tex"
                res = compiler.compile_tex(
                    fname, tex_bundle[fname], timeout_seconds=timeout_seconds, **extra
                )
                if not res.ok or res.pdf_bytes is None:
                    compile_errors.extend(
                        {**err, "artifact": fname} for err in (res.errors or [{"message": "Failed"}])
                    )
                else:
                    exam_pdf_bytes.append(res.pdf_bytes)
                    if "exam_pdfs" in wanted:
                        pending_artifacts.append(
                            (
                                "exam_pdfs",
                                code,
                                f"De_{code}.pdf",
                                "application/pdf",
                                res.pdf_bytes,
                                res.page_count,
                            )
                        )
            if not compile_errors and "merged_exam_pdf" in wanted and exam_pdf_bytes:
                merged_bytes, merged_pages = merge_pdfs(exam_pdf_bytes)
                pending_artifacts.append(
                    (
                        "merged_exam_pdf",
                        None,
                        "De_tong_hop.pdf",
                        "application/pdf",
                        merged_bytes,
                        merged_pages,
                    )
                )

        single_pdf_jobs = [
            ("answer_table_pdf", "Dap_an_tong_hop.tex", "Dap_an_tong_hop.pdf"),
            ("solutions_pdf", "Loi_giai_chi_tiet.tex", "Loi_giai_chi_tiet.pdf"),
            ("bubble_sheet_pdf", "Phieu_to_THPT_2025.tex", "Phieu_to_THPT_2025.pdf"),
            ("matrix_pdf", "Ma_tran_dac_ta.tex", "Ma_tran_dac_ta.pdf"),
        ]
        for kind, tex_name, pdf_name in single_pdf_jobs:
            if compile_errors:
                break
            if kind in wanted:
                res = compiler.compile_tex(
                    tex_name, tex_bundle[tex_name], timeout_seconds=timeout_seconds, **extra
                )
                if not res.ok or res.pdf_bytes is None:
                    compile_errors.extend(
                        {**err, "artifact": tex_name}
                        for err in (res.errors or [{"message": "Failed"}])
                    )
                else:
                    pending_artifacts.append(
                        (
                            kind,
                            None,
                            pdf_name,
                            "application/pdf",
                            res.pdf_bytes,
                            res.page_count,
                        )
                    )

        if compile_errors:
            error_code = "LATEX_COMPILE_FAILED"
        elif "tex_source_zip" in wanted:
            zip_bytes = build_tex_source_zip(tex_bundle, assets)
            pending_artifacts.append(
                (
                    "tex_source_zip",
                    None,
                    "Ma_nguon_LaTeX.zip",
                    "application/zip",
                    zip_bytes,
                    0,
                )
            )
    except LatexSanitizationError as exc:
        error_code = "INVALID_LATEX_SYNTAX"
        compile_errors = [
            {
                "question_id": exc.question_id,
                "field": exc.field,
                "message": exc.detail,
                "offending_token": exc.offending_token,
            }
        ]
    except Exception as exc:  # noqa: BLE001 - fail job cleanly instead of leaving RUNNING forever
        error_code = "INTERNAL_ERROR"
        compile_errors = [
            {
                "question_id": "",
                "line": 0,
                "message": f"Lỗi xử lý worker: {type(exc).__name__}",
            }
        ]

    stored_files: list[dict[str, Any]] = []
    if not error_code:
        try:
            for kind, form_code, filename, mime_type, content, page_count in pending_artifacts:
                blob = blob_store.put(
                    file_name=filename,
                    mime_type=mime_type,
                    content=content,
                    max_bytes=max_artifact_bytes,
                )
                stored_files.append(
                    {
                        "file_id": uuid4().hex,
                        "kind": kind,
                        "form_code": form_code,
                        "filename": blob.file_name,
                        "mime_type": blob.mime_type,
                        "blob_ref": blob.blob_ref,
                        "size_bytes": blob.file_size_bytes,
                        "sha256": blob.file_sha256,
                        "page_count": page_count,
                    }
                )
        except Exception:
            for item in stored_files:
                blob_store.delete(str(item["blob_ref"]))
            raise

    try:
        with database.SessionLocal() as session, write_transaction(session):
            job = session.get(ExamExportJob, job_id)
            if job is None:
                return job_id
            job.completed_at = utcnow()
            if error_code:
                job.status = ExamExportStatus.FAILED
                job.error_code = error_code
                job.compile_errors_json = compile_errors
                job.output_files_json = []
            else:
                job.status = ExamExportStatus.COMPLETED
                job.error_code = None
                job.compile_errors_json = []
                job.forms_manifest_json = manifest
                job.output_files_json = stored_files
    except BaseException:
        for item in stored_files:
            blob_store.delete(str(item["blob_ref"]))
        raise
    finally:
        # Figures were fetched for this job only: never keep a copy past its outcome.
        for asset in figure_assets:
            try:
                blob_store.delete(str(asset["blob_ref"]))
            except AppError:
                continue

    return job_id
