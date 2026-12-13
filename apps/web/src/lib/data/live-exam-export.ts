import type {
  ExamExportArtifactKind,
  ExamExportAudienceMode,
  ExamExportCompileError,
  ExamExportFile,
  ExamExportJob,
  ExamExportJobStatus,
  ExamExportPort,
  ExamLatexLintResult,
} from '../exam-studio';
import { boolean, enumeration, integer, list, nullable, optional, record, text, timestamp, uuid, learningReader } from './learning-wire';
import type { LiveIdentitySession } from './live-identity';

const EXPORT_STATUSES = ['QUEUED', 'RUNNING', 'COMPLETED', 'FAILED'] as const;
const ARTIFACT_KINDS = [
  'exam_pdfs',
  'merged_exam_pdf',
  'answer_table_pdf',
  'solutions_pdf',
  'bubble_sheet_pdf',
  'matrix_pdf',
  'tex_source_zip',
] as const;

function decodeExportFile(value: unknown): ExamExportFile {
  const row = record(value);
  return {
    fileId: text(row.file_id),
    kind: enumeration(row.kind, ...ARTIFACT_KINDS) as ExamExportArtifactKind,
    formCode: nullable(row.form_code ?? null, text),
    filename: text(row.filename),
    mimeType: text(row.mime_type),
    sizeBytes: integer(row.size_bytes, 0),
    pageCount: integer(row.page_count ?? 0, 0),
    sha256: text(row.sha256),
  };
}

function decodeCompileError(value: unknown): ExamExportCompileError {
  const row = record(value);
  return {
    questionId: optional(row.question_id, text),
    artifact: optional(row.artifact, text),
    file: optional(row.file, text),
    line: optional(row.line, v => integer(v, 0)),
    message: text(row.message),
  };
}

function decodeExportJob(value: unknown): ExamExportJob {
  const row = record(value);
  const cfg = record(row.config);
  const rawHeader = nullable(cfg.header_override ?? null, record);
  return {
    id: uuid(row.id),
    schoolId: uuid(row.school_id),
    classId: uuid(row.class_id),
    activityId: uuid(row.activity_id),
    activityVersionId: uuid(row.activity_version_id),
    contentSha256: text(row.content_sha256),
    requestedBy: uuid(row.requested_by),
    status: enumeration(row.status, ...EXPORT_STATUSES) as ExamExportJobStatus,
    config: {
      formCodes: list(cfg.form_codes, text),
      seed: integer(cfg.seed, 0),
      templateId: text(cfg.template_id),
      audienceMode: enumeration(cfg.audience_mode, 'TEACHER_FULL', 'STUDENT_SAFE') as ExamExportAudienceMode,
      artifacts: list(cfg.artifacts, v => enumeration(v, ...ARTIFACT_KINDS)) as ExamExportArtifactKind[],
      sortByDifficulty: optional(cfg.sort_by_difficulty, boolean) ?? false,
      headerOverride: rawHeader ? {
        departmentName: optional(rawHeader.department_name ?? rawHeader.departmentName, text),
        schoolName: optional(rawHeader.school_name ?? rawHeader.schoolName, text),
        examName: optional(rawHeader.exam_name ?? rawHeader.examName, text),
        subjectName: optional(rawHeader.subject_name ?? rawHeader.subjectName, text),
        schoolYear: optional(rawHeader.school_year ?? rawHeader.schoolYear, text),
        durationMinutes: optional(rawHeader.duration_minutes ?? rawHeader.durationMinutes, v => integer(v, 1)),
        examCode: optional(rawHeader.exam_code ?? rawHeader.examCode, text),
      } : null,
    },
    formsManifest: nullable(row.forms_manifest ?? null, record),
    files: list(row.files ?? [], decodeExportFile),
    compileErrors: list(row.compile_errors ?? [], decodeCompileError),
    errorCode: nullable(row.error_code ?? null, text),
    startedAt: nullable(row.started_at ?? null, timestamp),
    completedAt: nullable(row.completed_at ?? null, timestamp),
    createdAt: timestamp(row.created_at),
    updatedAt: timestamp(row.updated_at),
  };
}

function parseFilenameFromDisposition(disposition: string | null): string | undefined {
  const encoded = disposition?.match(/(?:^|;)\s*filename\*=utf-8'[^']*'([^;]+)/i)?.[1];
  const plain = disposition?.match(/(?:^|;)\s*filename=(?:"([^"]*)"|([^;]*))/i);
  let filename = plain?.[1] ?? plain?.[2]?.trim();
  if (encoded) {
    try { filename = decodeURIComponent(encoded.trim()); } catch { /* Fall back to plain filename */ }
  }
  return filename?.split(/[/\\]/).pop()?.replace(/[\u0000-\u001f\u007f]/g, '') || undefined;
}

export function createLiveExamExport(session: LiveIdentitySession): ExamExportPort {
  const read = learningReader(session);

  return {
    lintLatex({ classId, questions, questionGroups = [] }): Promise<ExamLatexLintResult> {
      return read('lintExamLatex', {
        pathParams: { classId },
        body: { questions, question_groups: questionGroups },
      }, value => {
        const row = record(value);
        return {
          valid: boolean(row.valid),
          errors: list(row.errors ?? [], entry => {
            const err = record(entry);
            return {
              questionId: text(err.question_id),
              field: text(err.field),
              detail: text(err.detail),
              offendingToken: text(err.offending_token),
            };
          }),
        };
      });
    },
    createExport(input) {
      const header = input.headerOverride;
      const cleanHeader = header ? {
        ...(header.departmentName?.trim() ? { department_name: header.departmentName.trim() } : {}),
        ...(header.schoolName?.trim() ? { school_name: header.schoolName.trim() } : {}),
        ...(header.examName?.trim() ? { exam_name: header.examName.trim() } : {}),
        ...(header.subjectName?.trim() ? { subject_name: header.subjectName.trim() } : {}),
        ...(header.schoolYear?.trim() ? { school_year: header.schoolYear.trim() } : {}),
        ...(header.durationMinutes ? { duration_minutes: header.durationMinutes } : {}),
        ...(header.examCode?.trim() ? { exam_code: header.examCode.trim() } : {}),
      } : undefined;
      return read('createExamExport', {
        pathParams: { classId: input.classId, activityId: input.activityId, versionId: input.versionId },
        body: {
          form_codes: input.formCodes,
          ...(input.seed !== undefined ? { seed: input.seed } : {}),
          template_id: input.templateId ?? 'thpt_2025_standard',
          audience_mode: input.audienceMode,
          artifacts: input.artifacts,
          sort_by_difficulty: input.sortByDifficulty ?? false,
          ...(cleanHeader && Object.keys(cleanHeader).length > 0 ? { header_override: cleanHeader } : {}),
        },
      }, decodeExportJob);
    },
    listExports({ classId, activityId, versionId, signal }) {
      return read('listExamExports', {
        pathParams: { classId, activityId, versionId },
        signal,
      }, value => list(record(value).items, decodeExportJob));
    },
    getExport({ classId, exportId, signal }) {
      return read('getExamExport', { pathParams: { classId, exportId }, signal }, decodeExportJob);
    },
    async downloadExportFile({ classId, exportId, fileId }) {
      let filename: string | undefined;
      let mimeType = 'application/octet-stream';
      const raw = await session.authenticatedLearning(request =>
        request('examExportFile', {
          pathParams: { classId, exportId, artifactId: fileId },
          onResponse: response => {
            filename = parseFilenameFromDisposition(response.headers.get('content-disposition'));
            const contentType = response.headers.get('content-type')?.split(';')[0]?.trim().toLowerCase();
            if (contentType) mimeType = contentType;
          },
        }),
      );
      if (!(raw instanceof Uint8Array)) {
        throw new Error('Dữ liệu tệp xuất đề không hợp lệ.');
      }
      const bytes = raw;
      const copy = new Uint8Array(bytes.byteLength);
      copy.set(bytes);
      return {
        blob: new Blob([copy.buffer], { type: mimeType }),
        filename: filename ?? `${fileId}.${mimeType === 'application/pdf' ? 'pdf' : mimeType.includes('zip') ? 'zip' : 'bin'}`,
        mimeType,
      };
    },
  };
}
