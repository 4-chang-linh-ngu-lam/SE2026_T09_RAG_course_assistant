import { routeHref } from '@/config/routes';
import { aiOperations } from '../api/ai-operations';
import { decodeMutation } from '../api/decoders';
import { ApiError } from '../api/errors';
import type { AiHttpRequest } from '../api/http';
import type {
  ExamAiItemType,
  ExamCriticReport,
  ExamDraftItem,
  ExamFormat,
  ExamJobStatus,
  ExamMatrixCell,
  ExamPaperExportReceipt,
  ExamPreflightResult,
  ExamPreflightRow,
  ExamPreset,
  ExamPresetSection,
  ExamQuizJob,
  ExamQuizSource,
  ExamStudioBlueprintInput,
  ExamStudioPort,
  VisualBlockCatalog,
} from '../exam-studio';
import type { QuizDraftStatus, QuizLevel, QuizSectionSummary, QuizShortage } from '../domain';
import { parseVisualBlockLenient } from '../visual-geometry';
import { boolean, dictionary, enumeration, integer, invalid, list, nullable, number, optional, record, text, timestamp, uuid } from './learning-wire';
import type { LearningCore } from './learning-wire';
import type { LiveIdentitySession } from './live-identity';

const EXAM_JOB_STATUSES = ['QUEUED', 'RUNNING', 'COMPLETED', 'FAILED'] as const;
const AI_ITEM_TYPES = ['single_choice', 'multiple_choice', 'true_false_4', 'short_answer', 'short_essay'] as const;
const DRAFT_STATUSES = [
  'GENERATED', 'PASSED', 'FLAGGED', 'REJECTED_AUTO',
  'ACCEPTED', 'EDITED_ACCEPTED', 'REJECTED', 'REGENERATE',
  'EXPORT_PENDING', 'EXPORTED', 'BLOCKED',
] as const;

function decodeSectionValue(value: unknown): string | string[] {
  if (Array.isArray(value)) return list(value, text);
  return text(value);
}

function decodePresetSection(value: unknown): ExamPresetSection {
  const row = record(value);
  return {
    sectionKey: text(row.section_key),
    title: text(row.title),
    itemType: text(row.item_type),
    aiItemType: enumeration(row.ai_item_type, ...AI_ITEM_TYPES),
    count: integer(row.count, 1),
    pointsPerItem: number(row.points_per_item),
    answerFormat: optional(row.answer_format, v => enumeration(v, 'text', 'thpt_4char_numeric')),
    shuffleItems: optional(row.shuffle_items, boolean) ?? true,
    shuffleOptions: optional(row.shuffle_options, boolean) ?? true,
  };
}

function decodePreset(value: unknown): ExamPreset {
  const row = record(value);
  return {
    id: text(row.id),
    label: text(row.label),
    description: text(row.description),
    durationMinutes: integer(row.duration_minutes, 1),
    examFormat: enumeration(row.exam_format, 'STANDARD', 'THPT_2025', 'HYBRID') as ExamFormat,
    scoringRules: optional(row.scoring_rules, record) ?? {},
    totalItems: integer(row.total_items, 1),
    totalPoints: number(row.total_points),
    sections: list(row.sections, decodePresetSection),
  };
}

function decodeQuizSource(value: unknown): ExamQuizSource {
  const row = record(value);
  return {
    documentId: uuid(row.document_id),
    documentVersionId: uuid(row.document_version_id),
    sourceId: text(row.source_id),
    title: text(row.title),
    versionNumber: integer(row.version_number, 1),
    accessScope: enumeration(row.access_scope, 'CLASS_GRANT', 'TEACHER_LIBRARY'),
  };
}

function decodeShortage(value: unknown): QuizShortage {
  const row = record(value);
  return {
    rowIndex: integer(row.row_index, 0),
    section: decodeSectionValue(row.section),
    type: text(row.type),
    level: enumeration(row.level, 'biet', 'hieu', 'van_dung'),
    requested: integer(row.requested, 0),
    filled: integer(row.filled, 0),
  };
}

function decodeCriticReport(value: unknown): ExamCriticReport {
  const row = record(value);
  const levelMap = optional(row.counts_by_level, v => dictionary(v, val => integer(val, 0))) ?? {};
  return {
    totalItems: integer(row.total_items, 0),
    usableItems: integer(row.usable_items, 0),
    flaggedItems: integer(row.flagged_items, 0),
    rejectedItems: integer(row.rejected_items, 0),
    totalPoints: number(row.total_points),
    pointsBySection: optional(row.points_by_section, v => dictionary(v, number)) ?? {},
    countsBySection: optional(row.counts_by_section, v => dictionary(v, val => integer(val, 0))) ?? {},
    countsByLevel: {
      biet: levelMap.biet ?? 0,
      hieu: levelMap.hieu ?? 0,
      van_dung: levelMap.van_dung ?? 0,
    },
    keyPositions: optional(row.key_positions, v => dictionary(v, val => integer(val, 0))) ?? {},
    keyDistributionSkewed: optional(row.key_distribution_skewed, boolean) ?? false,
    latexIssueSlots: list(row.latex_issue_slots ?? [], text),
    thptNumericIssueSlots: list(row.thpt_numeric_issue_slots ?? [], text),
    duplicateSlots: list(row.duplicate_slots ?? [], text),
    shortageCount: integer(row.shortage_count ?? 0, 0),
    warnings: list(row.warnings ?? [], text),
    flagsBySlot: optional(row.flags_by_slot, v => dictionary(v, fs => list(fs, text))) ?? {},
  };
}

function decodeQuizJob(value: unknown): ExamQuizJob {
  const row = record(value);
  return {
    id: uuid(row.id),
    classId: uuid(row.class_id),
    status: enumeration(row.status, ...EXAM_JOB_STATUSES) as ExamJobStatus,
    completedItems: integer(row.completed_items ?? 0, 0),
    totalItems: integer(row.total_items ?? 0, 0),
    shortages: list(row.shortages ?? [], decodeShortage),
    errorCode: nullable(row.error_code ?? null, text),
    createdAt: timestamp(row.created_at),
    updatedAt: timestamp(row.updated_at),
    jobMode: optional(row.job_mode, text) ?? 'QUICK_QUIZ',
    blueprint: nullable(row.blueprint ?? null, record),
    examCritic: nullable(row.exam_critic ?? null, decodeCriticReport),
  };
}

function decodeSectionSummary(value: unknown): QuizSectionSummary {
  const row = record(value);
  return {
    documentVersionId: uuid(row.document_version_id),
    sectionPath: list(row.section_path, text),
    label: text(row.label),
    theoryUnits: integer(row.theory_units ?? 0, 0),
    exerciseUnits: integer(row.exercise_units ?? 0, 0),
  };
}

function decodePreflightRow(value: unknown): ExamPreflightRow {
  const row = record(value);
  const byLevel = optional(row.cached_facts_by_level, v => dictionary(v, val => integer(val, 0))) ?? {};
  return {
    rowIndex: integer(row.row_index, 0),
    section: decodeSectionValue(row.section),
    sectionKey: text(row.section_key),
    type: enumeration(row.type, ...AI_ITEM_TYPES) as ExamAiItemType,
    level: enumeration(row.level, 'biet', 'hieu', 'van_dung'),
    source: enumeration(row.source, 'theory', 'exercise'),
    requested: integer(row.requested, 0),
    pointsPerItem: number(row.points_per_item),
    availableUnits: integer(row.available_units, 0),
    contentRichUnits: integer(row.content_rich_units, 0),
    cachedUnits: integer(row.cached_units, 0),
    uncachedUnits: integer(row.uncached_units, 0),
    cachedFactsTotal: integer(row.cached_facts_total, 0),
    cachedFactsByLevel: {
      biet: byLevel.biet ?? 0,
      hieu: byLevel.hieu ?? 0,
      van_dung: byLevel.van_dung ?? 0,
    },
    bankCandidates: integer(row.bank_candidates, 0),
    status: enumeration(row.status, 'ok', 'tight', 'uncached', 'shortage'),
    estimatedExtractCalls: integer(row.estimated_extract_calls, 0),
    estimatedItemCalls: integer(row.estimated_item_calls, 0),
  };
}

function decodePreflight(value: unknown): ExamPreflightResult {
  const row = record(value);
  const sum = record(row.summary);
  return {
    rows: list(row.rows, decodePreflightRow),
    summary: {
      totalRequested: integer(sum.total_requested, 0),
      totalPoints: number(sum.total_points),
      pointsBySection: optional(sum.points_by_section, v => dictionary(v, number)) ?? {},
      scopedUnitsTotal: integer(sum.scoped_units_total, 0),
      cachedUnitsTotal: integer(sum.cached_units_total, 0),
      uncachedUnitsTotal: integer(sum.uncached_units_total, 0),
      estimatedLlmCalls: integer(sum.estimated_llm_calls, 0),
      hasHardShortage: boolean(sum.has_hard_shortage),
      readyToGenerate: boolean(sum.ready_to_generate),
      bankTotalItems: integer(sum.bank_total_items ?? 0, 0),
    },
  };
}

function decodeDraftItem(value: unknown): ExamDraftItem {
  const row = record(value);
  const id = uuid(row.id);
  const status = enumeration(row.status, ...DRAFT_STATUSES) as QuizDraftStatus;
  const level = enumeration(row.level, 'biet', 'hieu', 'van_dung') as QuizLevel;
  const flags = list(row.flags ?? [], text);
  const source = row.source == null ? 'theory' : enumeration(row.source, 'theory', 'exercise');
  const regenerations = integer(row.regenerations ?? 0, 0);
  const formIndex = integer(row.form_index ?? 1, 1);
  const duplicateOf = nullable(row.duplicate_of ?? null, text);
  const rowIndex = nullable(row.row_index ?? null, v => integer(v, 0));
  const sectionKey = nullable(row.section_key ?? null, text);
  const points = nullable(row.points ?? null, number);
  const answerFormat = nullable(row.answer_format ?? null, text);
  const slotId = text(row.slot_id);
  return {
    id,
    slotId,
    status,
    level,
    item: nullable(row.item ?? null, record),
    reviewReason: nullable(row.review_reason ?? null, text),
    learningItemId: nullable(row.learning_item_id ?? null, uuid),
    flags,
    source,
    regenerations,
    formIndex,
    duplicateOf,
    rowIndex,
    sectionKey,
    points,
    answerFormat,
    metadata: {
      draftId: id,
      slotId,
      status,
      level,
      flags,
      source,
      regenerations,
      formIndex,
      duplicateOf,
      ...(rowIndex !== null ? { rowIndex } : {}),
      ...(sectionKey !== null ? { sectionKey } : {}),
      ...(points !== null ? { points } : {}),
      ...(answerFormat === 'text' || answerFormat === 'thpt_4char_numeric' ? { answerFormat } : {}),
    },
  };
}

function encodeMatrixCell(cell: ExamMatrixCell) {
  return {
    section: cell.section,
    type: cell.type,
    level: cell.level,
    count: cell.count,
    source: cell.source,
    ...(cell.sectionKey ? { section_key: cell.sectionKey } : {}),
    ...(cell.points !== undefined ? { points: cell.points } : {}),
    ...(cell.answerFormat ? { answer_format: cell.answerFormat } : {}),
    ...(cell.visualMode && cell.visualMode !== 'auto' ? { visual_mode: cell.visualMode } : {}),
  };
}

function encodeJobBody(input: ExamStudioBlueprintInput) {
  const sections = (input.sectionPaths ?? []).map(path => path.map(p => p.trim()).filter(Boolean)).filter(p => p.length > 0);
  const scope = input.documentVersionIds.map(id => ({
    document_version_id: id,
    ...(sections.length ? { section_paths: sections } : {}),
  }));
  const cleanFocus = (input.focusTopic ?? '').replace(/\s+/g, ' ').trim();
  const options: Record<string, boolean> = {};
  if (input.explanations === false) options.explanations = false;
  if (input.allowFactReuse === true) options.allow_fact_reuse = true;
  return {
    purpose: input.purpose,
    subject: input.subject.trim(),
    language: 'vi' as const,
    scope,
    content: input.content,
    ...(cleanFocus ? { focus_topic: cleanFocus } : {}),
    ...(Object.keys(options).length ? { options } : {}),
    matrix: input.matrix.map(encodeMatrixCell),
    job_mode: input.jobMode ?? 'THPT_EXAM',
    ...(input.blueprint ? { blueprint: input.blueprint } : {}),
  };
}

function aiReader(session: LiveIdentitySession) {
  return async function read<T>(id: Parameters<AiHttpRequest>[0], options: Parameters<AiHttpRequest>[1], decode: (value: unknown) => T) {
    const mutation = aiOperations[id].method !== 'GET';
    const wrap = (value: unknown) => {
      try { return decode(value); }
      catch (err) {
        if (err instanceof ApiError && err.code === 'CONTRACT_MISMATCH') {
          throw new ApiError('CONTRACT_MISMATCH', 'Dữ liệu dịch vụ sinh đề AI không hợp lệ.', 502);
        }
        throw err;
      }
    };
    return session.authenticatedAi(async request => {
      const value = await request(id, options);
      return mutation ? decodeMutation(wrap, value) : wrap(value);
    }, mutation);
  };
}

export function createLiveExamStudio(session: LiveIdentitySession, core: Pick<LearningCore, 'readClass'>): ExamStudioPort {
  const read = aiReader(session);

  return {
    async loadContext(classId, signal) {
      const [classSummary, presets, sources, recentJobs] = await Promise.all([
        core.readClass(classId, signal),
        read('listQuizPresets', { pathParams: { classId }, signal }, v => list(v, decodePreset)),
        read('listQuizSources', { pathParams: { classId }, signal }, v => list(v, decodeQuizSource)),
        read('listQuizJobs', { pathParams: { classId }, query: { limit: 20 }, signal }, v => list(v, decodeQuizJob)),
      ]);
      return { classSummary, presets, sources, recentJobs };
    },
    listSections({ classId, documentVersionIds, content = 'mixed', signal }) {
      return read('listQuizSections', {
        pathParams: { classId },
        body: { scope: documentVersionIds.map(id => ({ document_version_id: id })), content },
        signal,
      }, v => list(v, decodeSectionSummary));
    },
    preflight(input) {
      const { includeBankCoverage = true, signal, ...rest } = input;
      return read('preflightQuiz', {
        pathParams: { classId: input.classId },
        body: { ...encodeJobBody(rest), include_bank_coverage: includeBankCoverage },
        signal,
      }, decodePreflight);
    },
    createExamJob(input) {
      const { signal, ...rest } = input;
      return read('createQuizJob', {
        pathParams: { classId: input.classId },
        body: encodeJobBody(rest),
        signal,
      }, value => {
        const row = record(value);
        enumeration(row.status, 'QUEUED');
        return { id: uuid(row.id), status: 'QUEUED' as const };
      });
    },
    getExamJob({ classId, jobId, signal }) {
      return read('getQuizJob', { pathParams: { classId, jobId }, signal }, decodeQuizJob);
    },
    cancelExamJob({ classId, jobId }) {
      return read('cancelQuizJob', { pathParams: { classId, jobId } }, value => {
        const row = record(value);
        return { cancelled: boolean(row.cancelled), status: enumeration(row.status, ...EXAM_JOB_STATUSES) };
      });
    },
    listJobDrafts({ classId, jobId, signal }) {
      return read('listQuizJobItems', { pathParams: { classId, jobId }, signal }, v => list(v, decodeDraftItem));
    },
    reviewDraft({ classId, draftId, decision, reason, editedItem }) {
      return read('reviewQuizItem', {
        pathParams: { classId, draftId },
        body: {
          decision,
          ...(reason ? { reason } : {}),
          ...(editedItem ? { edited_item: editedItem } : {}),
        },
      }, value => ({ status: enumeration(record(value).status, ...DRAFT_STATUSES) }));
    },
    reviewBatch({ classId, jobId, draftIds, decision, reason }) {
      return read('reviewQuizBatch', {
        pathParams: { classId, jobId },
        body: { draft_ids: draftIds, decision, ...(reason ? { reason } : {}) },
      }, value => ({ updated: integer(record(value).updated, 0) }));
    },
    regenerateDraft({ classId, draftId, instruction }) {
      const clean = instruction?.trim();
      return read('regenerateQuizItem', {
        pathParams: { classId, draftId },
        body: clean ? { instruction: clean } : {},
      }, decodeDraftItem);
    },
    regenerateCell({ classId, jobId, rowIndex, instruction }) {
      const clean = instruction?.trim();
      return read('regenerateQuizCell', {
        pathParams: { classId, jobId, rowIndex: String(rowIndex) },
        body: clean ? { instruction: clean } : {},
      }, v => list(v, decodeDraftItem));
    },
    exportExamPaper(input): Promise<ExamPaperExportReceipt> {
      const { classId, jobId, targetKind, title, topic, code, paperHeader, durationMinutes, draftIds, formIndex, idempotencyKey } = input;
      return read('exportExamPaper', {
        pathParams: { classId, jobId },
        body: {
          target_kind: targetKind,
          ...(title?.trim() ? { title: title.trim() } : {}),
          ...(topic?.trim() ? { topic: topic.trim() } : {}),
          ...(code?.trim() ? { code: code.trim() } : {}),
          ...(paperHeader ? {
            paper_header: {
              ...(paperHeader.departmentName ? { department_name: paperHeader.departmentName } : {}),
              ...(paperHeader.schoolName ? { school_name: paperHeader.schoolName } : {}),
              ...(paperHeader.examName ? { exam_name: paperHeader.examName } : {}),
              ...(paperHeader.subjectName ? { subject_name: paperHeader.subjectName } : {}),
              ...(paperHeader.schoolYear ? { school_year: paperHeader.schoolYear } : {}),
              ...(paperHeader.durationMinutes ? { duration_minutes: paperHeader.durationMinutes } : {}),
              ...(paperHeader.examCode ? { exam_code: paperHeader.examCode } : {}),
            },
          } : {}),
          ...(durationMinutes ? { duration_minutes: durationMinutes } : {}),
          ...(draftIds?.length ? { draft_ids: draftIds } : {}),
          ...(formIndex !== undefined ? { form_index: formIndex } : {}),
          ...(idempotencyKey ? { idempotency_key: idempotencyKey } : {}),
        },
      }, value => {
        const row = record(value);
        if (uuid(row.class_id) !== classId) invalid();
        const activityId = uuid(row.activity_id);
        const versionId = uuid(row.version_id);
        const kind = enumeration(row.target_kind, 'ASSESSMENT', 'PRACTICE');
        const editHref = kind === 'ASSESSMENT'
          ? routeHref('t.assessmentEditor', { classId, assessmentId: activityId }) ?? undefined
          : routeHref('t.practiceEditor', { classId, practiceId: activityId }) ?? undefined;
        return {
          classId,
          schoolId: uuid(row.school_id),
          idempotencyKey: uuid(row.idempotency_key),
          activityId,
          versionId,
          targetKind: kind,
          questionCount: integer(row.question_count, 1),
          learningItemIds: list(row.learning_item_ids, uuid),
          ...(editHref ? { editHref } : {}),
        };
      });
    },
    getVisualCatalog({ classId, signal }) {
      return read('getVisualBlockCatalog', { pathParams: { classId }, signal }, (value): VisualBlockCatalog => {
        const row = record(value);
        return {
          mathClasses: list(row.math_classes, item => {
            const entry = record(item);
            return {
              id: text(entry.id),
              label: text(entry.label),
              example: text(entry.example),
            };
          }),
          chemCompounds: list(row.chem_compounds, item => {
            const entry = record(item);
            return {
              dictId: text(entry.dict_id),
              name: text(entry.name),
              formula: text(entry.formula),
              smiles: text(entry.smiles),
            };
          }),
        };
      });
    },
    buildVisualBlock({ classId, kind, spec, placement = 'stem', caption = '', alt = '', blockId, signal }) {
      return read('buildVisualBlock', {
        pathParams: { classId },
        body: {
          kind,
          spec,
          placement,
          caption,
          alt,
          ...(blockId?.trim() ? { block_id: blockId.trim() } : {}),
        },
        signal,
      }, value => parseVisualBlockLenient(value) ?? invalid());
    },
    buildVisualVariants({ classId, kind, spec, count = 3, signal }) {
      return read('buildVisualVariants', {
        pathParams: { classId },
        body: { kind, spec, count },
        signal,
      }, value =>
        list(record(value).variants, item => {
          const entry = record(item);
          return { label: text(entry.label), block: parseVisualBlockLenient(entry.block) ?? invalid() };
        }),
      );
    },
  };
}
