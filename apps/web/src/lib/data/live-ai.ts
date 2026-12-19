import { routeHref } from '@/config/routes';
import { aiOperations } from '../api/ai-operations';
import { learningUuid } from '../api/learning-operations';
import { decodeMutation } from '../api/decoders';
import { ApiError } from '../api/errors';
import type { AiHttpRequest } from '../api/http';
import { assessmentAttemptHref, type AssessmentQuestion, type AssessmentSource } from '../assessment';
import type {
  CitationItem,
  EvidenceQuote,
  HistoryClassData,
  PracticeQuestion,
  QuestionType,
  QuizContent,
  QuizDraftMetadata,
  QuizDraftStatus,
  QuizJobProgress,
  QuizLevel,
  QuizSectionSummary,
  QuizShortage,
  TeacherTutorInstructionConfig,
  TutorClaim,
  TutorConversation,
  TutorMedia,
  TutorMessage,
  WorkspaceData,
} from '../domain';
import { quizContentAllows } from '../domain';
import { boolean, enumeration, evidenceQuotes, firstSpanPage, integer, learningReader, list, nullable, number, optional, optionalServiceRead, readHistoryClass, record, text, timestamp, uuid } from './learning-wire';
import type { LearningCore } from './learning-wire';
import type { LiveDocumentContext } from './live-document';
import type { LiveIdentitySession } from './live-identity';
import type { DataAdapter } from './port';

const tutorUnavailable = 'Trợ lý AI Lumi hiện chưa sẵn sàng trên máy chủ.';
export const quizSourceUnavailable = 'Nguồn tài liệu lớp chưa sẵn sàng để sinh câu hỏi AI.';

function invalid(): never {
  throw new ApiError('CONTRACT_MISMATCH', 'Dữ liệu dịch vụ AI không hợp lệ.', 502);
}

function decodeAi<T>(decode: (value: unknown) => T, value: unknown): T {
  try { return decode(value); }
  catch (error) { if (error instanceof ApiError && error.code === 'CONTRACT_MISMATCH') return invalid(); throw error; }
}

function sourceLocator(location: Record<string, unknown> | undefined) {
  if (location?.page != null) return `Trang ${integer(location.page)}`;
  if (location?.slide != null) return `Slide ${integer(location.slide)}`;
  return optional(location?.section, text) ?? '';
}

const TUTOR_MEDIA_VIA = ['reading', 'anchor', 'caption', 'page'] as const;

/**
 * `rendered.media`: figure references chosen by the AI service. Optional and advisory, so
 * a malformed item is skipped rather than failing the whole conversation.
 */
export function decodeTutorMedia(value: unknown): { media: TutorMedia; claimIndexes: number[] }[] {
  if (!Array.isArray(value)) return [];
  const out: { media: TutorMedia; claimIndexes: number[] }[] = [];
  const seen = new Set<string>();
  for (const item of value.slice(0, 20)) {
    if (!item || typeof item !== 'object' || Array.isArray(item)) continue;
    const row = item as Record<string, unknown>;
    const documentId = typeof row.document_id === 'string' && learningUuid.test(row.document_id) ? row.document_id.toLowerCase() : null;
    const documentVersionId = typeof row.document_version_id === 'string' && learningUuid.test(row.document_version_id)
      ? row.document_version_id.toLowerCase() : null;
    const blockId = typeof row.block_id === 'string' && /^[\w.:-]{1,128}$/.test(row.block_id) ? row.block_id : null;
    if (row.kind !== 'image' || !documentId || !documentVersionId || !blockId) continue;
    const key = `${documentVersionId}:${blockId}`;
    if (seen.has(key)) continue;
    seen.add(key);
    const page = typeof row.page === 'number' && Number.isInteger(row.page) && row.page >= 1 ? row.page : undefined;
    const via = TUTOR_MEDIA_VIA.find(v => v === row.via) ?? 'page';
    const claimIndexes = Array.isArray(row.claim_indexes)
      ? row.claim_indexes.filter((n): n is number => typeof n === 'number' && Number.isInteger(n) && n >= 0)
      : [];
    out.push({
      media: {
        kind: 'image',
        caption: typeof row.caption === 'string' ? row.caption.trim().slice(0, 300) : '',
        documentId,
        documentVersionId,
        blockId,
        ...(page ? { page } : {}),
        via,
      },
      claimIndexes,
    });
  }
  return out;
}

function decodeMessage(
  value: unknown,
  classId: string,
  conversationId: string,
  documentTitles?: ReadonlyMap<string, string>,
): TutorMessage {
  const row = record(value);
  const base = { id: uuid(row.id), conversationId, timestamp: timestamp(row.created_at) };
  if (enumeration(row.role, 'USER', 'ASSISTANT') === 'USER') {
    return { ...base, role: 'user', content: optional(row.content, text) ?? '' };
  }
  const status = enumeration(row.status, 'COMPLETED', 'STREAMING', 'STOPPED', 'FAILED');
  const rendered = optional(row.rendered, record);
  const claims = list(rendered?.claims ?? [], record);
  const step = optional(rendered?.step, record);
  const stepState = optional(step?.state, value =>
    enumeration(value, 'PLANNED', 'HINT', 'IN_PROGRESS', 'SOLVED', 'REVEALED'));
  const seen = new Set<string>();
  const citations: CitationItem[] = [];
  for (const claim of claims) {
    for (const cite of list(claim.citations ?? [], record)) {
      const sourceId = optional(cite.source_id, text) ?? '';
      const location = optional(cite.location, record);
      const isAccessible = cite.masked !== true && location !== undefined;
      const figureReading = cite.kind === 'figure_reading';
      const figureMeta = figureReading ? optional(cite.figure, record) : undefined;
      const baseLocator = sourceLocator(location);
      const locator = figureReading ? (baseLocator ? `${baseLocator} · hình` : 'Hình') : baseLocator;
      const quote = optional(cite.quote, text) ?? '';
      const excerpt = isAccessible ? quote : '';
      const rawDocumentId = optional(cite.document_id, text) ?? optional(location?.document_id, text);
      const validDocumentId = rawDocumentId && learningUuid.test(rawDocumentId) ? rawDocumentId.toLowerCase() : undefined;
      const pageNumber = isAccessible ? optional(location?.page, integer) : undefined;
      const version = isAccessible ? (optional(location?.version, integer) ?? optional(cite.version, integer)) : undefined;
      const baseReaderHref = isAccessible && validDocumentId && version !== undefined
        ? routeHref('s.reader', { classId, documentId: validDocumentId }) : null;
      const readerQuery = new URLSearchParams();
      if (version !== undefined) readerQuery.set('version', String(version));
      if (pageNumber !== undefined) readerQuery.set('page', String(pageNumber));
      // A figure reading is not text printed in the document: never search the reader for it.
      if (isAccessible && excerpt.trim() && !figureReading) readerQuery.set('quote', excerpt.trim().slice(0, 140));
      const queryString = readerQuery.toString();
      const readerHref = !isAccessible ? '#'
        : baseReaderHref ? (queryString ? `${baseReaderHref}?${queryString}` : baseReaderHref)
        : (routeHref('s.documents', { classId }) ?? '#');
      const locationTitle = optional(location?.document_name, text)?.trim();
      const titleFromClass = rawDocumentId ? documentTitles?.get(rawDocumentId.toLowerCase()) : undefined;
      const documentTitle = locationTitle && locationTitle !== 'Tài liệu lớp học'
        ? locationTitle
        : titleFromClass ?? locationTitle ?? 'Tài liệu lớp học';
      const key = JSON.stringify([sourceId, documentTitle, location?.page, location?.slide, location?.section, quote, isAccessible, figureReading]);
      if (seen.has(key)) continue;
      seen.add(key);
      citations.push({
        id: `${base.id}:${citations.length}`,
        documentId: rawDocumentId ?? sourceId,
        documentTitle,
        ...(version !== undefined ? { version } : {}),
        locator,
        excerpt,
        isAccessible,
        pageNumber,
        readerHref,
        ...(figureReading ? { kind: 'figure_reading' as const } : {}),
        ...(figureReading && figureMeta && typeof figureMeta.document_version_id === 'string' && typeof figureMeta.block_id === 'string'
          ? { figure: { documentVersionId: figureMeta.document_version_id, blockId: figureMeta.block_id } }
          : {}),
      });
    }
  }
  const decodedClaims: TutorClaim[] = [];
  const decodedIndex = new Map<number, number>();
  claims.forEach((claim, rawIndex) => {
    const claimBody = optional(claim.text, text)?.trim();
    if (!claimBody) return;
    const basis = enumeration(claim.basis, 'source', 'general');
    const label = optional(claim.label, text)?.trim();
    const figureReading = basis === 'source'
      && list(claim.citations ?? [], record).some(cite => cite.kind === 'figure_reading' && cite.masked !== true);
    decodedIndex.set(rawIndex, decodedClaims.length);
    decodedClaims.push({
      text: claimBody,
      basis,
      ...(label ? { label } : {}),
      ...(figureReading ? { figureReading: true } : {}),
    });
  });
  const looseMedia: TutorMedia[] = [];
  for (const raw of decodeTutorMedia(rendered?.media)) {
    const target = raw.claimIndexes.map(index => decodedIndex.get(index)).find(index => index !== undefined);
    if (target === undefined) {
      looseMedia.push(raw.media);
      continue;
    }
    const claim = decodedClaims[target];
    claim.media = [...(claim.media ?? []), raw.media];
  }
  const answerStatus = optional(rendered?.status, value =>
    enumeration(value, 'answered', 'partially_answered', 'insufficient_evidence', 'source_access_revoked'),
  );
  const missingParts = list(rendered?.missing_parts ?? [], text)
    .map(part => part.trim())
    .filter(Boolean);
  const rawVisual = rendered?.visual && typeof rendered.visual === 'object' ? (rendered.visual as Record<string, unknown>) : null;
  const visual =
    rawVisual && typeof rawVisual.html === 'string' && rawVisual.html.trim().length > 0
      ? {
          title: typeof rawVisual.title === 'string' ? rawVisual.title : 'Minh họa trực quan',
          kind: (['variation_table', 'plot_2d', 'geometry_2d', 'sandbox_html'].includes(String(rawVisual.kind))
            ? String(rawVisual.kind)
            : 'sandbox_html') as 'variation_table' | 'plot_2d' | 'geometry_2d' | 'sandbox_html',
          html: rawVisual.html,
          ...(typeof rawVisual.caption === 'string' && rawVisual.caption.trim() ? { caption: rawVisual.caption.trim() } : {}),
          interactive: rawVisual.interactive !== false,
          ...(typeof rawVisual.height === 'number' && Number.isFinite(rawVisual.height)
            ? { height: Math.max(180, Math.min(560, Math.round(rawVisual.height))) }
            : {}),
        }
      : undefined;
  const allowSolutionReveal = optional(step?.allow_solution_reveal, boolean);
  const validAttempts = optional(step?.valid_attempts, integer);
  const hintRevealAfter = optional(step?.hint_reveal_after, v => integer(v, 1));
  const attemptsUntilReveal = optional(step?.attempts_until_reveal, integer);
  const canRevealSolution = optional(step?.can_reveal_solution, boolean);
  const claimText = decodedClaims.map(claim => claim.text).join('\n\n');
  const notice = optional(rendered?.notice, text)?.trim();
  const fallback = status === 'STOPPED' ? 'Câu trả lời đã dừng trước khi hoàn tất.'
    : status === 'FAILED' ? 'Lumi chưa thể trả lời. Bạn có thể thử lại.' : '';
  const knowledgeType = decodedClaims.some(claim => claim.basis === 'source')
    ? ('CLASS_SOURCE' as const)
    : decodedClaims.some(claim => claim.basis === 'general')
      ? ('GENERAL_KNOWLEDGE' as const)
      : undefined;
  return {
    ...base, role: 'assistant', content: claimText || notice || fallback, citations,
    ...(looseMedia.length > 0 ? { media: looseMedia } : {}),
    ...(visual ? { visual } : {}),
    ...(decodedClaims.length > 0 ? { claims: decodedClaims } : {}),
    ...(answerStatus ? { answerStatus } : {}),
    ...(notice ? { notice } : {}),
    ...(missingParts.length > 0 ? { missingParts } : {}),
    ...(allowSolutionReveal !== undefined ? { allowSolutionReveal } : {}),
    ...(validAttempts !== undefined ? { validAttempts } : {}),
    ...(hintRevealAfter !== undefined ? { hintRevealAfter } : {}),
    ...(attemptsUntilReveal !== undefined ? { attemptsUntilReveal } : {}),
    ...(canRevealSolution !== undefined ? { canRevealSolution } : {}),
    stepNumber: optional(step?.step, integer), totalSteps: optional(step?.total_steps, integer),
    ...(stepState ? { stepState } : {}),
    isIncomplete: status === 'STOPPED', isFailed: status === 'FAILED', isStreaming: status === 'STREAMING',
    ...(knowledgeType ? { knowledgeType } : {}),
  };
}

function decodeConversation(value: unknown, classId: string): TutorConversation {
  const row = record(value);
  if (uuid(row.class_id) !== classId) return invalid();
  return { id: uuid(row.id), classId, title: text(row.title), updatedAt: timestamp(row.updated_at), preview: '', messages: [] };
}

function decodeConfig(value: unknown, classId: string): TeacherTutorInstructionConfig {
  const row = record(value);
  const version = nullable(row.version, value => integer(value, 1));
  const hintRevealAfter = integer(row.hint_reveal_after, 1);
  const maxAnswerWords = integer(row.max_answer_words, 40);
  if (hintRevealAfter > 10 || maxAnswerWords > 300) return invalid();
  return {
    classId, instructions: '', updatedAt: version === null ? 'Mặc định hệ thống' : `Phiên bản ${version}`,
    maxChars: 2000,
    disclaimer: 'Giáo viên chỉ cấu hình chính sách sư phạm chung của lớp. Lịch sử hỏi đáp cá nhân của học sinh được giữ riêng tư.',
    policy: {
      allowGeneralKnowledge: boolean(row.allow_general_knowledge),
      hintRevealAfter,
      allowSolutionReveal: boolean(row.allow_solution_reveal),
      guidanceLevel: enumeration(row.guidance_level, 'light', 'balanced', 'strong'),
      maxAnswerWords, version,
    },
  };
}

type QuizInput = {
  classId: string;
  documentVersionId: string;
  purpose: 'PRACTICE' | 'ASSESSMENT_DRAFT';
  type: QuestionType;
  count: number;
  /** Teacher's optional focus ("chú trọng phần …"); a ranking hint, never a wider scope. */
  focusTopic?: string;
  /** Lesson facts (default), exercise variants or both; exercise rows allow one-answer/short-answer only. */
  content?: QuizContent;
  /** Optional target cognitive level (`biet`, `hieu`, `van_dung`) selected by the teacher. */
  level?: QuizLevel;
  /** Optional chapter/section paths within the selected document version. */
  sectionPaths?: string[][];
  /** Include AI explanations with generated questions (default true). */
  explanations?: boolean;
  /** Allow reusing facts when the selected source/section is short (default false). */
  allowFactReuse?: boolean;
  onProgress?: (progress: QuizJobProgress) => void;
  onShortages?: (shortages: QuizShortage[]) => void;
  signal?: AbortSignal;
};

type QuizSectionsInput = {
  classId: string;
  documentVersionId: string;
  content?: QuizContent;
  signal?: AbortSignal;
};

type RegenerateQuizInput = {
  classId: string;
  draftId: string;
  type: QuestionType;
  instruction?: string;
  signal?: AbortSignal;
};

export const QUIZ_FOCUS_TOPIC_MAX = 300;
export const QUIZ_INSTRUCTION_MAX = 300;
const QUIZ_JOB_TIMEOUT_MS = 180_000;

function proposalMatrix(value: unknown, type: string, total: number, levelOverride?: QuizLevel) {
  const matrix = list(value, entry => {
    const row = record(entry);
    const source = row.source == null ? 'theory' : enumeration(row.source, 'theory', 'exercise');
    const proposedLevel = enumeration(row.level, 'biet', 'hieu', 'van_dung');
    return {
      section: Array.isArray(row.section) ? list(row.section, nonEmpty) : nonEmpty(row.section),
      level: levelOverride ?? proposedLevel,
      count: integer(row.count, 1), type,
      ...(source === 'exercise' ? { source } : {}),
    };
  });
  if (!matrix.length) throw new ApiError('UNAVAILABLE', 'AI chưa tìm được nội dung để sinh câu hỏi từ nguồn này.', 503);
  const proposed = matrix.reduce((sum, row) => sum + row.count, 0);
  if (proposed > total) return invalid();
  // AI can propose fewer slots when the source has few facts. The job may return fewer usable drafts.
  matrix[0].count += total - proposed;
  // Overriding the item type or level can collapse cells that originally differed only by that field.
  const cells = new Map<string, (typeof matrix)[number]>();
  for (const row of matrix) {
    const key = JSON.stringify([row.section, row.level, row.source ?? 'theory']);
    const existing = cells.get(key);
    if (existing) existing.count += row.count;
    else cells.set(key, row);
  }
  return [...cells.values()];
}

function nonEmpty(value: unknown) {
  const result = text(value).trim();
  return result || invalid();
}

function hashString(value: string): number {
  let hash = 2166136261;
  for (let i = 0; i < value.length; i += 1) {
    hash ^= value.charCodeAt(i);
    hash = Math.imul(hash, 16777619);
  }
  return hash >>> 0;
}

function shuffleDeterministic<T>(items: readonly T[], seed: number): T[] {
  const copy = [...items];
  let state = (seed >>> 0) || 1;
  for (let i = copy.length - 1; i > 0; i -= 1) {
    state ^= state << 13;
    state ^= state >>> 17;
    state ^= state << 5;
    const j = (state >>> 0) % (i + 1);
    [copy[i], copy[j]] = [copy[j], copy[i]];
  }
  return copy;
}

function decodeQuizItem(
  id: string,
  item: Record<string, unknown>,
  type: QuestionType,
  points: number,
  batchIndex = 0,
  batchSeed = 0,
) {
  if (item.type !== (type === 'true_false' ? 'true_false_4' : type)) return invalid();
  const base = { id, prompt: nonEmpty(item.stem ?? item.context ?? item.prompt), points, explanation: optional(item.explanation, text) ?? '' };
  const practice = { ...base, isAiProposed: true, isReviewed: false };
  const assessment = { ...base, rubric: optional(item.rubric, text) ?? '', aiProposed: true, reviewed: false };
  if (type === 'single_choice' || type === 'multiple_choice') {
    const correct = type === 'single_choice' ? [nonEmpty(item.correct_answer)] : list(item.correct_answers, nonEmpty);
    const distractors = list(item.distractors, value => nonEmpty(typeof value === 'string' ? value : record(value).text));
    if (correct.length < (type === 'single_choice' ? 1 : 2) || !distractors.length) return invalid();
    let options: { id: string; label: string; text: string }[];
    let correctIds: string[];
    if (type === 'single_choice') {
      const shuffledDistractors = shuffleDeterministic(distractors, hashString(id) ^ 0x9e3779b9);
      const total = shuffledDistractors.length + 1;
      const targetPos = ((batchSeed + batchIndex) >>> 0) % total;
      const ordered = [
        ...shuffledDistractors.slice(0, targetPos),
        correct[0],
        ...shuffledDistractors.slice(targetPos),
      ];
      options = ordered.map((text, index) => ({ id: `opt-${index + 1}`, label: String.fromCharCode(65 + index), text }));
      correctIds = [options[targetPos].id];
    } else {
      const tagged = shuffleDeterministic(
        [
          ...correct.map(text => ({ text, isCorrect: true })),
          ...distractors.map(text => ({ text, isCorrect: false })),
        ],
        hashString(id),
      );
      options = tagged.map((entry, index) => ({ id: `opt-${index + 1}`, label: String.fromCharCode(65 + index), text: entry.text }));
      correctIds = options.filter((_, index) => tagged[index].isCorrect).map(option => option.id);
    }
    return {
      practice: type === 'single_choice'
        ? { ...practice, type, options, correctOptionId: correctIds[0] }
        : { ...practice, type, options, correctOptionIds: correctIds },
      assessment: { ...assessment, type, options, key: type === 'single_choice' ? correctIds[0] : correctIds },
    };
  }
  if (type === 'true_false') {
    const statements = list(item.statements, value => {
      const row = record(value);
      return { text: nonEmpty(row.text), isCorrect: boolean(row.truth) };
    }).map((row, index) => ({ ...row, id: `stmt-${index + 1}`, label: String.fromCharCode(97 + index) }));
    if (statements.length !== 4) return invalid();
    return {
      practice: { ...practice, type, statements },
      assessment: { ...assessment, type, statements: statements.map(({ id, label, text }) => ({ id, label, text })),
        key: Object.fromEntries(statements.map(statement => [statement.id, statement.isCorrect])) },
    };
  }
  if (type === 'short_essay') {
    const modelAnswer = optional(item.model_answer ?? item.expected_answer, text)?.trim() ?? '';
    return {
      practice: { ...practice, type, modelAnswer, expectedAnswer: modelAnswer, rubric: assessment.rubric, manualGradingRequired: true },
      assessment: { ...assessment, type, modelAnswer, key: modelAnswer, manualGradingRequired: true },
    };
  }
  const answer = optional(item.answer, record);
  const manualGradingRequired = !answer && item.manual_grading_required === true;
  const rawExpected = answer?.value ?? answer?.canonical ?? item.expected_answer;
  const expectedAnswer = manualGradingRequired ? (optional(rawExpected, text)?.trim() ?? '') : nonEmpty(rawExpected);
  const acceptedAnswers = list(answer?.accepted ?? [], nonEmpty).slice(0, 5);
  const tolerance = optional(answer?.tolerance, number) ?? 1e-6;
  if (tolerance < 0) return invalid();
  return {
    practice: { ...practice, type, expectedAnswer, acceptedAnswers, tolerance, manualGradingRequired },
    assessment: { ...assessment, type, key: expectedAnswer, acceptedAnswers, tolerance, manualGradingRequired },
  };
}

function decodeShortage(value: unknown): QuizShortage {
  const row = record(value);
  return {
    rowIndex: integer(row.row_index, 0),
    section: Array.isArray(row.section) ? list(row.section, nonEmpty) : nonEmpty(row.section),
    type: text(row.type),
    level: enumeration(row.level, 'biet', 'hieu', 'van_dung'),
    requested: integer(row.requested, 0),
    filled: integer(row.filled, 0),
  };
}

function decodeDraftMeta(id: string, row: Record<string, unknown>): QuizDraftMetadata | undefined {
  if (row.slot_id == null && row.status == null && row.level == null && row.flags == null) {
    return undefined;
  }
  const status: QuizDraftStatus = row.status == null
    ? 'GENERATED'
    : enumeration(
        row.status,
        'GENERATED',
        'PASSED',
        'FLAGGED',
        'REJECTED_AUTO',
        'ACCEPTED',
        'EDITED_ACCEPTED',
        'REJECTED',
        'REGENERATE',
        'EXPORT_PENDING',
        'EXPORTED',
        'BLOCKED',
      );
  return {
    draftId: id,
    slotId: row.slot_id == null ? id : text(row.slot_id),
    status,
    level: row.level == null ? 'hieu' : enumeration(row.level, 'biet', 'hieu', 'van_dung'),
    flags: row.flags == null ? [] : list(row.flags, text),
    source: row.source == null ? 'theory' : enumeration(row.source, 'theory', 'exercise'),
    regenerations: row.regenerations == null ? 0 : integer(row.regenerations, 0),
    formIndex: row.form_index == null ? 1 : integer(row.form_index, 1),
    duplicateOf: row.duplicate_of == null ? null : text(row.duplicate_of),
    rowIndex: row.row_index == null ? undefined : integer(row.row_index, 0),
    sectionKey: optional(row.section_key, text),
    points: optional(row.points, number),
    answerFormat: optional(row.answer_format, v => enumeration(v, 'text', 'thpt_4char_numeric')),
  };
}

function decodeQuizSection(value: unknown): QuizSectionSummary {
  const row = record(value);
  return {
    documentVersionId: uuid(row.document_version_id),
    sectionPath: list(row.section_path, nonEmpty),
    label: nonEmpty(row.label),
    theoryUnits: integer(row.theory_units, 0),
    exerciseUnits: integer(row.exercise_units, 0),
  };
}

function quizDraft(
  id: string,
  item: Record<string, unknown>,
  type: QuestionType,
  batchIndex = 0,
  batchSeed = 0,
  meta?: QuizDraftMetadata,
) {
  const decoded = decodeQuizItem(id, item, type, 1, batchIndex, batchSeed);
  const evidence = [
    ...list(item.evidence ?? [], record).map(citation => ({ citation, statementLabel: undefined as string | undefined })),
    ...list(item.statements ?? [], record).flatMap((statement, index) =>
      list(statement.evidence ?? [], record).map(citation => ({
        citation,
        statementLabel: String.fromCharCode(97 + index),
      })),
    ),
  ];
  const sourceFields = (source: AssessmentSource) => {
    const matching = evidence.filter(({ citation }) => citation.source_id === source.sourceId);
    const spans = matching.flatMap(({ citation }) => list(citation.source_spans ?? [], record));
    const pageNumber = firstSpanPage(spans);
    const locator = source.locator || (pageNumber ? `Trang ${pageNumber}` : '');
    const quotes = evidenceQuotes(matching.map(({ citation, statementLabel }) => {
      const citationSpans = list(citation.source_spans ?? [], record);
      const citationPage = firstSpanPage(citationSpans);
      return {
        quote: citation.quote,
        ...(citationPage !== undefined ? { pageNumber: citationPage } : {}),
        ...(statementLabel ? { statementLabel } : {}),
      };
    }));
    return {
      pageNumber,
      quotes,
      wire: {
        document_id: source.documentId,
        document_version_id: source.documentVersionId,
        source_id: source.sourceId,
        source_spans: spans,
        locator,
        ...(pageNumber !== undefined ? { pageNumber } : {}),
        ...(quotes ? { quotes } : {}),
        ...(source.accessScope ? { access_scope: source.accessScope } : {}),
      },
    };
  };
  return {
    id,
    meta,
    practiceQuestion(source: AssessmentSource, points: number): PracticeQuestion {
      const { pageNumber, quotes, wire } = sourceFields(source);
      const sourceRef = {
        ...wire, documentId: source.documentId, documentTitle: source.title,
        versionNumber: source.version, locator: wire.locator, displayText: source.title,
        isAccessible: source.accessible,
        ...(pageNumber !== undefined ? { pageNumber } : {}),
        ...(quotes ? { quotes } : {}),
        ...(source.accessScope ? { accessScope: source.accessScope } : {}),
      };
      return { ...decoded.practice, points, sourceRef, ...(meta ? { aiMeta: meta } : {}) };
    },
    assessmentQuestion(source: AssessmentSource): AssessmentQuestion {
      const { pageNumber, quotes, wire } = sourceFields(source);
      const effectivePage = pageNumber ?? source.pageNumber;
      const effectiveQuotes: EvidenceQuote[] | undefined = quotes ?? source.quotes;
      return {
        ...decoded.assessment,
        ...(meta ? { aiMeta: meta } : {}),
        source: {
          ...source,
          locator: wire.locator,
          ...(effectivePage !== undefined ? { pageNumber: effectivePage } : {}),
          ...(effectiveQuotes ? { quotes: effectiveQuotes } : {}),
          wire: { ...source.wire, ...wire, title: source.title, version: source.version, locator: wire.locator, accessible: source.accessible },
        },
      };
    },
  };
}

function pollDelay(ms: number, signal: AbortSignal): Promise<void> {
  signal.throwIfAborted();
  return new Promise((resolve, reject) => {
    const abort = () => { clearTimeout(timer); reject(signal.reason); };
    const timer = setTimeout(() => {
      signal.removeEventListener('abort', abort);
      resolve();
    }, ms);
    signal.addEventListener('abort', abort, { once: true });
  });
}

function aiReader(session: LiveIdentitySession) {
  return async function read<T>(id: Parameters<AiHttpRequest>[0], options: Parameters<AiHttpRequest>[1], decode: (value: unknown) => T) {
    const mutation = aiOperations[id].method !== 'GET';
    const decoder = (value: unknown) => decodeAi(decode, value);
    return session.authenticatedAi(async request => {
      const value = await request(id, options);
      return mutation ? decodeMutation(decoder, value) : decoder(value);
    }, mutation);
  };
}

function checkSession(session: LiveIdentitySession, generation: number, mutation = false) {
  if (session.sessionGeneration() !== generation) {
    throw new ApiError('SESSION_CHANGED', 'Phiên đăng nhập đã thay đổi. Hãy tải lại nội dung.', 401, mutation ? 'unknown' : 'rejected');
  }
}

type QuizOptions = { pollDelayMs?: number };
type LiveAiOptions = QuizOptions & { documentContext?: LiveDocumentContext };

const quizFailureMessages: Record<string, string> = {
  NO_USABLE_UNITS: 'Tài liệu đã chọn chưa có đoạn nội dung phù hợp để sinh câu hỏi AI.',
  SOURCE_ACCESS_REVOKED: 'Quyền truy cập tài liệu nguồn đã thay đổi trong lúc AI xử lý.',
  JOB_CANCELLED: 'Đã hủy quá trình sinh câu hỏi theo yêu cầu.',
  QUIZ_JOB_FAILED: 'AI không thể sinh câu hỏi từ nguồn đã chọn.',
};

export async function generateQuizDrafts(
  {
    classId,
    documentVersionId,
    purpose,
    type,
    count,
    focusTopic,
    content = 'theory',
    level,
    sectionPaths,
    explanations = true,
    allowFactReuse = false,
    onProgress,
    onShortages,
    signal,
  }: QuizInput,
  session: LiveIdentitySession,
  { pollDelayMs = 1500 }: QuizOptions = {},
) {
  if (!Number.isInteger(count) || count < 1 || count > 100) {
    throw new ApiError('BAD_REQUEST', 'Số câu hỏi AI phải từ 1 đến 100.', 400);
  }
  signal?.throwIfAborted();
  const read = aiReader(session);
  const generation = session.sessionGeneration();
  const pathParams = { classId };
  const normalizedSections = (sectionPaths ?? [])
    .map(path => path.map(part => part.trim()).filter(Boolean))
    .filter(path => path.length > 0);
  const scope = [{
    document_version_id: documentVersionId,
    ...(normalizedSections.length > 0 ? { section_paths: normalizedSections } : {}),
  }];
  const focus = (focusTopic ?? '').replace(/\s+/g, ' ').trim();
  if (focus.length > QUIZ_FOCUS_TOPIC_MAX) {
    throw new ApiError('BAD_REQUEST', `Trọng tâm sinh câu hỏi tối đa ${QUIZ_FOCUS_TOPIC_MAX} ký tự.`, 400);
  }
  if (!quizContentAllows(content, type)) {
    throw new ApiError('BAD_REQUEST', 'Câu hỏi từ bài tập chỉ hỗ trợ dạng Một đáp án hoặc Trả lời ngắn.', 400);
  }
  const focusField = { ...(focus ? { focus_topic: focus } : {}), ...(content !== 'theory' ? { content } : {}) };
  const optionsPayload: Record<string, boolean> = {};
  if (explanations === false) optionsPayload.explanations = false;
  if (allowFactReuse === true) optionsPayload.allow_fact_reuse = true;
  const optionsField = Object.keys(optionsPayload).length > 0 ? { options: optionsPayload } : {};
  const aiType = type === 'true_false' ? 'true_false_4' : type;

  onProgress?.({ stage: 'proposing', completedItems: 0, totalItems: count });
  const matrix = await read('proposeQuiz', { pathParams, body: { purpose, scope, total: count, ...focusField, ...optionsField }, signal },
    value => proposalMatrix(value, aiType, count, level));
  checkSession(session, generation);
  const jobId = await read('createQuizJob', { pathParams, body: { purpose, scope, matrix, ...focusField, ...optionsField }, signal }, value => {
    const row = record(value);
    enumeration(row.status, 'QUEUED');
    return uuid(row.id);
  });
  onProgress?.({ stage: 'queued', completedItems: 0, totalItems: count });

  const deadline = AbortSignal.timeout(QUIZ_JOB_TIMEOUT_MS);
  const pollSignal = signal ? AbortSignal.any([signal, deadline]) : deadline;
  const jobParams = { classId, jobId };
  let finished = false;
  try {
    while (true) {
      checkSession(session, generation);
      const job = await read('getQuizJob', { pathParams: jobParams, signal: pollSignal }, value => {
        const row = record(value);
        if (uuid(row.id) !== jobId || uuid(row.class_id) !== classId) return invalid();
        return {
          status: enumeration(row.status, 'QUEUED', 'RUNNING', 'COMPLETED', 'FAILED'),
          completedItems: row.completed_items == null ? undefined : integer(row.completed_items, 0),
          totalItems: row.total_items == null ? undefined : integer(row.total_items, 0),
          shortages: row.shortages == null ? [] : list(row.shortages, decodeShortage),
          errorCode: row.error_code == null ? null : text(row.error_code),
        };
      });
      if (job.status === 'COMPLETED') {
        finished = true;
        if (job.shortages.length > 0) onShortages?.(job.shortages);
        onProgress?.({
          stage: 'loading',
          completedItems: job.completedItems ?? count,
          totalItems: job.totalItems ?? count,
        });
        break;
      }
      if (job.status === 'FAILED') {
        finished = true;
        const code = job.errorCode || 'QUIZ_JOB_FAILED';
        throw new ApiError(
          code,
          quizFailureMessages[code] ?? quizFailureMessages.QUIZ_JOB_FAILED,
          code === 'SOURCE_ACCESS_REVOKED' ? 403 : 502,
        );
      }
      onProgress?.({
        stage: job.status === 'QUEUED' ? 'queued' : 'running',
        completedItems: job.completedItems ?? 0,
        totalItems: job.totalItems ?? count,
      });
      await pollDelay(pollDelayMs, pollSignal);
    }
  } catch (error) {
    if (!finished && signal?.aborted && session.sessionGeneration() === generation) {
      void read('cancelQuizJob', { pathParams: jobParams }, () => true).catch(() => undefined);
    }
    if (deadline.aborted && !signal?.aborted) throw new ApiError('QUIZ_JOB_TIMEOUT', 'AI chưa sinh xong câu hỏi trong thời gian chờ.', 504);
    throw error;
  }
  checkSession(session, generation);
  const batchSeed = hashString(jobId);
  return read('listQuizJobItems', { pathParams: jobParams, signal }, value => {
    let draftIndex = 0;
    const drafts = list(value, entry => {
      const row = record(entry);
      if (row.item === null) return null;
      try {
        const id = uuid(row.id);
        const decoded = quizDraft(id, record(row.item), type, draftIndex, batchSeed, decodeDraftMeta(id, row));
        draftIndex += 1;
        return decoded;
      } catch (error) {
        if (error instanceof ApiError && error.code === 'CONTRACT_MISMATCH') return null;
        throw error;
      }
    }).filter(draft => draft !== null);
    if (!drafts.length) throw new ApiError('UNAVAILABLE', 'AI không trả về câu hỏi có thể dùng từ nguồn hiện tại.', 503);
    return drafts;
  });
}

export async function listQuizSections(
  { classId, documentVersionId, content = 'mixed', signal }: QuizSectionsInput,
  session: LiveIdentitySession,
): Promise<QuizSectionSummary[]> {
  signal?.throwIfAborted();
  const read = aiReader(session);
  const generation = session.sessionGeneration();
  const sections = await read(
    'listQuizSections',
    {
      pathParams: { classId },
      body: {
        scope: [{ document_version_id: documentVersionId }],
        ...(content !== 'mixed' ? { content } : {}),
      },
      signal,
    },
    value => list(value, decodeQuizSection),
  );
  checkSession(session, generation);
  return sections;
}

export async function regenerateQuizDraft(
  { classId, draftId, type, instruction, signal }: RegenerateQuizInput,
  session: LiveIdentitySession,
) {
  signal?.throwIfAborted();
  const cleanInstruction = (instruction ?? '').replace(/\s+/g, ' ').trim();
  if (cleanInstruction.length > QUIZ_INSTRUCTION_MAX) {
    throw new ApiError('BAD_REQUEST', `Yêu cầu chỉnh sửa tối đa ${QUIZ_INSTRUCTION_MAX} ký tự.`, 400);
  }
  const read = aiReader(session);
  const generation = session.sessionGeneration();
  try {
    await read(
      'reviewQuizItem',
      { pathParams: { classId, draftId }, body: { decision: 'regenerate' }, signal },
      () => true,
    );
  } catch (error) {
    // Allow retrying regeneration when the draft is already marked REGENERATE.
    if (!(error instanceof ApiError && error.status === 409)) throw error;
  }
  checkSession(session, generation);
  return read(
    'regenerateQuizItem',
    {
      pathParams: { classId, draftId },
      body: cleanInstruction ? { instruction: cleanInstruction } : {},
      signal,
    },
    value => {
      const row = record(value);
      if (row.item === null) {
        throw new ApiError('UNAVAILABLE', 'AI không thể sinh lại câu hỏi này từ nguồn hiện tại.', 503);
      }
      const id = uuid(row.id);
      return quizDraft(id, record(row.item), type, 0, hashString(draftId), decodeDraftMeta(id, row));
    },
  );
}

export function createLiveAi(session: LiveIdentitySession, core: Pick<LearningCore, 'readClass'>, options: LiveAiOptions = {}) {
  const read = aiReader(session);
  const learning = learningReader(session);
  const documentTitlesByClass = new Map<string, ReadonlyMap<string, string>>();
  const decodeTutorMessage = (value: unknown, classId: string, conversationId: string) =>
    decodeMessage(value, classId, conversationId, documentTitlesByClass.get(classId.toLowerCase()));

  async function loadAssessmentLock(classId: string, signal?: AbortSignal) {
    try {
      return await learning('assessments', { pathParams: { classId }, signal }, value => {
        const active = list(record(value).items, record).find(row => row.active_attempt_id != null);
        return active ? {
          isOfficialAssessmentActive: true, assessmentTitle: text(active.title),
          assessmentHref: assessmentAttemptHref({ classId, assessmentId: uuid(active.id), attemptId: uuid(active.active_attempt_id) }),
        } : { isOfficialAssessmentActive: false };
      });
    } catch (error) {
      if (error instanceof ApiError && error.status !== 401) return { isOfficialAssessmentActive: false };
      throw error;
    }
  }

  type Stream = { generation: number; started: Promise<string | null>; stop?: Promise<void> };
  const activeStreams = new Map<string, Stream>();
  const tutor: DataAdapter['tutor'] = {
    async updateConfig() {
      throw new ApiError('UNAVAILABLE', 'Cấu hình Lumi trên máy chủ sử dụng các trường chính sách sư phạm.', 503);
    },
    updatePolicyConfig: (classId, policy) => read('updateTutorConfig', {
      pathParams: { classId },
      body: {
        allow_general_knowledge: policy.allowGeneralKnowledge, hint_reveal_after: policy.hintRevealAfter,
        allow_solution_reveal: policy.allowSolutionReveal, guidance_level: policy.guidanceLevel,
        max_answer_words: policy.maxAnswerWords, expected_version: policy.expectedVersion,
      },
    }, value => decodeConfig(value, classId)),
    createConversation(classId, title) {
      const name = [...(title?.trim() || 'Cuộc trò chuyện mới')].slice(0, 200).join('');
      return read('createTutorConversation', {
        pathParams: { classId },
        body: { title: name, default_mode: 'QUICK_QA' },
      }, value => ({ id: uuid(record(value).id), classId, title: name, updatedAt: new Date().toISOString(), preview: '', messages: [] }));
    },
    async listMessages(classId, conversationId, signal) {
      const generation = session.sessionGeneration();
      const messages = await read(
        'listTutorMessages',
        { pathParams: { conversationId }, signal },
        value => list(value, item => decodeTutorMessage(item, classId, conversationId)),
      );
      checkSession(session, generation);
      return messages;
    },
    async sendMessage(input) {
      const { classId, conversationId, mode, signal } = input;
      signal?.throwIfAborted();
      const generation = session.sessionGeneration();
      if (activeStreams.get(conversationId)?.generation === generation) {
        throw new ApiError('CONFLICT', 'Cuộc trò chuyện đang có câu trả lời chưa hoàn tất.', 409);
      }
      let markStarted!: (id: string | null) => void;
      const started = new Promise<string | null>(resolve => { markStarted = resolve; });
      const stream: Stream = { generation, started };
      activeStreams.set(conversationId, stream);
      let messageId: string | undefined;
      let finalMessage: TutorMessage | undefined;
      const operation = input.operation ?? 'ASK';
      const retryOfMessageId =
        input.isRetry && input.retryUserMessageId && learningUuid.test(input.retryUserMessageId)
          ? input.retryUserMessageId
          : undefined;
      try {
        return await session.authenticatedAi(async request => {
          await request('sendTutorMessage', {
            pathParams: { conversationId }, signal,
            body: {
              operation,
              mode,
              ...(operation === 'ASK' || operation === 'CHECK' ? { text: input.content } : {}),
              ...(retryOfMessageId ? { retry_of_message_id: retryOfMessageId } : {}),
              ...(input.viewportDocumentId && learningUuid.test(input.viewportDocumentId)
                ? { viewport_document_id: input.viewportDocumentId }
                : {}),
              ...(typeof input.viewportPage === 'number' && Number.isInteger(input.viewportPage) && input.viewportPage >= 1
                ? { viewport_page: input.viewportPage }
                : {}),
            },
            onEvent({ event, data }) {
              checkSession(session, generation, true);
              if (event === 'start') {
                if (messageId) invalid();
                messageId = decodeAi(value => uuid(record(value).message_id), data);
                markStarted(messageId);
              }
              if (event === 'status' && input.onStatus) {
                const payload = typeof data === 'object' && data !== null && !Array.isArray(data)
                  ? (data as Record<string, unknown>)
                  : null;
                if (!payload) return;
                if (
                  typeof payload.message_id === 'string' &&
                  messageId &&
                  payload.message_id.toLowerCase() !== messageId
                ) {
                  return;
                }
                const stage = payload.stage;
                if (stage === 'retrieving' || stage === 'generating' || stage === 'locating') {
                  input.onStatus(stage);
                }
              }
              if (event === 'delta') {
                const payload = typeof data === 'object' && data !== null && !Array.isArray(data)
                  ? (data as Record<string, unknown>)
                  : null;
                if (!payload) return;
                if (
                  typeof payload.message_id === 'string' &&
                  messageId &&
                  payload.message_id.toLowerCase() !== messageId
                ) {
                  return;
                }
                if (typeof payload.text === 'string' && payload.text) {
                  input.onChunk?.(payload.text);
                }
              }
              if (event === 'message') {
                const message = decodeAi(value => decodeTutorMessage(value, classId, conversationId), data);
                if (message.id !== messageId || message.role !== 'assistant' || message.isStreaming || finalMessage) invalid();
                finalMessage = message;
                input.onChunk?.(message.content);
              }
            },
          });
          if (!finalMessage) throw new ApiError('INVALID_RESPONSE', 'Luồng AI kết thúc khi chưa có câu trả lời xác nhận.', 502, 'unknown');
          return finalMessage;
        }, true);
      } finally {
        markStarted(null);
        if (activeStreams.get(conversationId) === stream) activeStreams.delete(conversationId);
      }
    },
    async stopStreaming(conversationId) {
      const stream = activeStreams.get(conversationId);
      if (!stream || stream.generation !== session.sessionGeneration()) return;
      stream.stop ??= stream.started.then(async messageId => {
        if (!messageId) return;
        checkSession(session, stream.generation, true);
        await read('stopTutorMessage', { pathParams: { conversationId, messageId } }, value => boolean(record(value).stopped));
      }).catch(error => {
        stream.stop = undefined;
        throw error;
      });
      await stream.stop;
    },
    async renameConversation(classId, conversationId, title) {
      const cleaned = title.trim();
      if (!cleaned) {
        throw new ApiError('VALIDATION_ERROR', 'Tên cuộc trò chuyện không được để trống.', 422);
      }
      return read(
        'renameTutorConversation',
        { pathParams: { conversationId }, body: { title: cleaned } },
        value => decodeConversation(value, classId),
      );
    },
    async deleteConversation(_classId, conversationId) {
      const stream = activeStreams.get(conversationId);
      if (stream) {
        activeStreams.delete(conversationId);
      }
      await read(
        'deleteTutorConversation',
        { pathParams: { conversationId } },
        value => boolean(record(value).deleted),
      );
    },
  };

  const workspace: DataAdapter['workspace'] & { handles(routeId: string): boolean } = {
    handles: routeId => routeId === 's.tutor' || routeId === 't.tutor' || routeId === 's.history',
    async load(routeId, params, signal): Promise<WorkspaceData> {
      const { classId } = params;
      const generation = session.sessionGeneration();
      try {
        if (routeId === 't.tutor') {
          const [classSummary, teacherTutorConfig] = await Promise.all([
            core.readClass(classId, signal),
            read('getTutorConfig', { pathParams: { classId }, signal }, value => decodeConfig(value, classId)),
          ]);
          checkSession(session, generation);
          return { kind: 'ready', classSummary, teacherTutorConfig };
        }
        if (routeId === 's.history') {
          if (!classId) throw new ApiError('NOT_FOUND', 'Không tìm thấy lớp học.', 404);
          const docContext = options.documentContext;
          const [classSummary, conversations, classNotes] = await Promise.all([
            readHistoryClass(core, classId, signal),
            read('listTutorConversations', { pathParams: { classId }, signal }, value => list(value, item => decodeConversation(item, classId))),
            docContext
              ? optionalServiceRead(() => docContext.listClassNotes(classId, signal), [], signal)
              : Promise.resolve([]),
          ]);
          checkSession(session, generation);
          const historyConversations = await Promise.all(
            conversations.map(async conv => {
              const messages = await read(
                'listTutorMessages',
                { pathParams: { conversationId: conv.id }, signal },
                value => list(value, item => decodeTutorMessage(item, classId, conv.id)),
              );
              return {
                id: conv.id,
                title: conv.title,
                date: conv.updatedAt,
                preview: messages.at(-1)?.content ?? '',
                messages: messages.map(msg => ({
                  role: msg.role,
                  content: msg.content,
                  timestamp: msg.timestamp,
                })),
              };
            }),
          );
          checkSession(session, generation);
          const summary = classSummary ?? {
            id: classId,
            code: 'LỚP HỌC',
            name: 'Lịch sử lớp học',
            status: 'ARCHIVED' as const,
            metadata: 'Lịch sử ghi danh cá nhân',
            membershipStatus: 'ENDED' as const,
          };
          const historyData: HistoryClassData = {
            summary,
            historyNotice: summary.membershipStatus === 'ENDED'
              ? 'Ghi danh đã kết thúc. Dữ liệu hội thoại AI Tutor trước đây được giữ ở chế độ CHỈ ĐỌC theo quy định bảo lưu.'
              : 'Lớp học đang ở trạng thái lưu trữ. Các cuộc hội thoại với Lumi được giữ ở chế độ CHỈ ĐỌC.',
            conversations: historyConversations,
            ...(classNotes.length ? {
              notes: classNotes.map(note => ({
                id: note.id,
                title: `${note.documentTitle}${note.locator ? ` · ${note.locator}` : ''}`,
                date: note.updatedAt,
                content: note.noteText,
              })),
            } : {}),
          };
          return { kind: 'ready', ...(classSummary ? { classSummary } : {}), historyData };
        }
        if (routeId !== 's.tutor') throw new ApiError('NOT_FOUND', 'Không tìm thấy trang trợ lý AI.', 404);
        const docContext = options.documentContext;
        const prefetchedConvId = params.compose === 'new' ? undefined : params.conversationId;
        const [classSummary, conversations, lock, loadedDocs, quickNotes, prefetchedMessages] = await Promise.all([
          core.readClass(classId, signal),
          read('listTutorConversations', { pathParams: { classId }, signal }, value => list(value, item => decodeConversation(item, classId))),
          loadAssessmentLock(classId, signal),
          docContext
            ? optionalServiceRead(() => docContext.listClassDocuments(classId, signal), null, signal)
            : Promise.resolve(null),
          docContext
            ? optionalServiceRead(() => docContext.listClassNotes(classId, signal), [], signal)
            : Promise.resolve([]),
          prefetchedConvId
            ? read('listTutorMessages', { pathParams: { conversationId: prefetchedConvId }, signal },
                value => list(value, item => decodeTutorMessage(item, classId, prefetchedConvId)))
              .then(messages => ({ ok: true as const, messages }))
              .catch(error => ({ ok: false as const, error }))
            : Promise.resolve(null),
        ]);
        const classHasSources = loadedDocs === null ? true : loadedDocs.length > 0;
        const classDocuments = loadedDocs ?? [];
        if (loadedDocs !== null) {
          const titles = new Map<string, string>();
          for (const item of classDocuments) {
            titles.set(item.id.toLowerCase(), item.title);
            if (item.activeVersionId) titles.set(item.activeVersionId.toLowerCase(), item.title);
          }
          documentTitlesByClass.set(classId.toLowerCase(), titles);
        }
        checkSession(session, generation);
        const active = params.compose === 'new' ? undefined
          : conversations.find(conversation => conversation.id === params.conversationId) ?? conversations[0];
        const resolvedLock = { ...lock };
        if (active && !resolvedLock.isOfficialAssessmentActive) {
          try {
            if (prefetchedConvId && active.id === prefetchedConvId && prefetchedMessages) {
              if (!prefetchedMessages.ok) throw prefetchedMessages.error;
              active.messages = prefetchedMessages.messages;
            } else {
              active.messages = await read('listTutorMessages', { pathParams: { conversationId: active.id }, signal },
                value => list(value, item => decodeTutorMessage(item, classId, active.id)));
            }
            active.preview = active.messages.at(-1)?.content ?? '';
          } catch (error) {
            if (error instanceof ApiError && (error.code === 'ASSESSMENT_LOCK_ACTIVE' || error.status === 403)) {
              resolvedLock.isOfficialAssessmentActive = true;
              active.messages = [];
            } else {
              throw error;
            }
          }
        }
        checkSession(session, generation);
        return { kind: 'ready', classSummary, tutorWorkspace: {
          classSummary, conversations, activeConversationId: active?.id ?? null, ...resolvedLock, classHasSources, classDocuments,
          citations: active?.messages.filter(message => message.role === 'assistant').at(-1)?.citations ?? [], quickNotes,
        } };
      } catch (error) {
        if (error instanceof ApiError && error.status === 503) return { kind: 'unavailable', message: tutorUnavailable };
        throw error;
      }
    },
  };

  return {
    tutor,
    workspace,
    generateQuizDrafts: (input: QuizInput) => generateQuizDrafts(input, session, options),
    listQuizSections: (input: QuizSectionsInput) => listQuizSections(input, session),
    regenerateQuizDraft: (input: RegenerateQuizInput) => regenerateQuizDraft(input, session),
  };
}

export type LiveQuizGenerator = Pick<ReturnType<typeof createLiveAi>, 'generateQuizDrafts'> &
  Partial<Pick<ReturnType<typeof createLiveAi>, 'listQuizSections' | 'regenerateQuizDraft'>>;
