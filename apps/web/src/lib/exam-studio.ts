import type {
  ClassSummary,
  QuizContent,
  QuizDraftMetadata,
  QuizDraftStatus,
  QuizLevel,
  QuizSectionSummary,
  QuizShortage,
  VisualPlacement,
  VisualQuestionBlock,
} from './domain';

export type ExamAiItemType =
  | 'single_choice'
  | 'multiple_choice'
  | 'true_false_4'
  | 'short_answer'
  | 'short_essay';

export type ExamSourceMode = 'theory' | 'exercise';
export type ExamAnswerFormat = 'text' | 'thpt_4char_numeric';
export type ExamVisualMode = 'auto' | 'prefer' | 'required' | 'off';
export type ExamVisualDomain = 'math' | 'chem' | null;
export type ExamFormat = 'STANDARD' | 'THPT_2025' | 'HYBRID';
export type ExamJobStatus = 'QUEUED' | 'RUNNING' | 'COMPLETED' | 'FAILED';

export const EXAM_VISUAL_MODE_LABELS: Record<ExamVisualMode, string> = {
  auto: 'Tự động',
  prefer: 'Ưu tiên có hình',
  required: 'Bắt buộc có hình',
  off: 'Không vẽ hình',
};

export type ExamSubjectOption = {
  id: string;
  label: string;
  visualSupport: ExamVisualDomain;
  visualHint?: string;
};

export const EXAM_SUBJECT_OPTIONS: readonly ExamSubjectOption[] = [
  {
    id: 'Toán học',
    label: 'Toán học',
    visualSupport: 'math',
    visualHint: 'Hỗ trợ AI tự vẽ hình: Bảng biến thiên, Đồ thị hàm số',
  },
  {
    id: 'Hóa học',
    label: 'Hóa học',
    visualSupport: 'chem',
    visualHint: 'Hỗ trợ AI tự vẽ hình: Công thức cấu tạo 2D',
  },
  { id: 'Vật lí', label: 'Vật lí', visualSupport: null },
  { id: 'Sinh học', label: 'Sinh học', visualSupport: null },
  { id: 'Tin học', label: 'Tin học', visualSupport: null },
  { id: 'Ngữ văn', label: 'Ngữ văn', visualSupport: null },
  { id: 'Lịch sử', label: 'Lịch sử', visualSupport: null },
  { id: 'Địa lí', label: 'Địa lí', visualSupport: null },
  { id: 'GDKTPL', label: 'GDKTPL', visualSupport: null },
  { id: 'Tiếng Anh', label: 'Tiếng Anh', visualSupport: null },
  { id: 'Khác', label: 'Khác / Tổng hợp', visualSupport: null },
];

export type ExamPresetSection = {
  sectionKey: string;
  title: string;
  itemType: string;
  aiItemType: ExamAiItemType;
  count: number;
  pointsPerItem: number;
  answerFormat?: ExamAnswerFormat;
  shuffleItems: boolean;
  shuffleOptions: boolean;
};

export type ExamPreset = {
  id: string;
  label: string;
  description: string;
  durationMinutes: number;
  examFormat: ExamFormat;
  scoringRules: Record<string, unknown>;
  totalItems: number;
  totalPoints: number;
  sections: ExamPresetSection[];
};

export type ExamQuizSource = {
  documentId: string;
  documentVersionId: string;
  sourceId: string;
  title: string;
  versionNumber: number;
  accessScope: 'CLASS_GRANT' | 'TEACHER_LIBRARY';
};

export type ExamMatrixCell = {
  section: string | string[];
  sectionKey?: string;
  type: ExamAiItemType;
  level: QuizLevel;
  count: number;
  source: ExamSourceMode;
  points?: number;
  answerFormat?: ExamAnswerFormat;
  visualMode?: ExamVisualMode;
};

export type ExamPaperHeader = {
  departmentName?: string;
  schoolName?: string;
  examName?: string;
  subjectName?: string;
  schoolYear?: string;
  durationMinutes?: number;
  examCode?: string;
};

export type ExamPreflightStatus = 'ok' | 'tight' | 'uncached' | 'shortage';

export type ExamPreflightRow = {
  rowIndex: number;
  section: string | string[];
  sectionKey: string;
  type: ExamAiItemType;
  level: QuizLevel;
  source: ExamSourceMode;
  requested: number;
  pointsPerItem: number;
  availableUnits: number;
  contentRichUnits: number;
  cachedUnits: number;
  uncachedUnits: number;
  cachedFactsTotal: number;
  cachedFactsByLevel: Record<QuizLevel, number>;
  bankCandidates: number;
  status: ExamPreflightStatus;
  estimatedExtractCalls: number;
  estimatedItemCalls: number;
};

export type ExamPreflightSummary = {
  totalRequested: number;
  totalPoints: number;
  pointsBySection: Record<string, number>;
  scopedUnitsTotal: number;
  cachedUnitsTotal: number;
  uncachedUnitsTotal: number;
  estimatedLlmCalls: number;
  hasHardShortage: boolean;
  readyToGenerate: boolean;
  bankTotalItems: number;
};

export type ExamPreflightResult = {
  rows: ExamPreflightRow[];
  summary: ExamPreflightSummary;
};

export type ExamCriticReport = {
  totalItems: number;
  usableItems: number;
  flaggedItems: number;
  rejectedItems: number;
  totalPoints: number;
  pointsBySection: Record<string, number>;
  countsBySection: Record<string, number>;
  countsByLevel: Record<QuizLevel, number>;
  keyPositions: Record<string, number>;
  keyDistributionSkewed: boolean;
  latexIssueSlots: string[];
  thptNumericIssueSlots: string[];
  duplicateSlots: string[];
  shortageCount: number;
  warnings: string[];
  flagsBySlot: Record<string, string[]>;
};

export type ExamQuizJob = {
  id: string;
  classId: string;
  status: ExamJobStatus;
  completedItems: number;
  totalItems: number;
  shortages: QuizShortage[];
  errorCode: string | null;
  createdAt: string;
  updatedAt: string;
  jobMode: string;
  blueprint: Record<string, unknown> | null;
  examCritic: ExamCriticReport | null;
};

export type ExamDraftItem = {
  id: string;
  slotId: string;
  status: QuizDraftStatus;
  level: QuizLevel;
  item: Record<string, unknown> | null;
  reviewReason: string | null;
  learningItemId: string | null;
  flags: string[];
  source: ExamSourceMode;
  regenerations: number;
  formIndex: number;
  duplicateOf: string | null;
  rowIndex: number | null;
  sectionKey: string | null;
  points: number | null;
  answerFormat: string | null;
  metadata?: QuizDraftMetadata;
};

export type ExamPaperExportReceipt = {
  classId: string;
  schoolId: string;
  idempotencyKey: string;
  activityId: string;
  versionId: string;
  targetKind: 'ASSESSMENT' | 'PRACTICE';
  questionCount: number;
  learningItemIds: string[];
  editHref?: string;
};

export type ExamStudioContext = {
  classSummary: ClassSummary;
  presets: ExamPreset[];
  sources: ExamQuizSource[];
  recentJobs: ExamQuizJob[];
};

export type ExamStudioBlueprintInput = {
  classId: string;
  purpose: 'PRACTICE' | 'ASSESSMENT_DRAFT';
  subject: string;
  documentVersionIds: string[];
  sectionPaths?: string[][];
  content: QuizContent;
  focusTopic?: string;
  explanations?: boolean;
  allowFactReuse?: boolean;
  matrix: ExamMatrixCell[];
  jobMode?: 'QUICK_QUIZ' | 'THPT_EXAM';
  blueprint?: Record<string, unknown>;
};

export type ExamExportArtifactKind =
  | 'exam_pdfs'
  | 'merged_exam_pdf'
  | 'answer_table_pdf'
  | 'solutions_pdf'
  | 'bubble_sheet_pdf'
  | 'matrix_pdf'
  | 'tex_source_zip';

export type ExamExportAudienceMode = 'TEACHER_FULL' | 'STUDENT_SAFE';
export type ExamExportJobStatus = 'QUEUED' | 'RUNNING' | 'COMPLETED' | 'FAILED';

export type ExamExportFile = {
  fileId: string;
  kind: ExamExportArtifactKind;
  formCode: string | null;
  filename: string;
  mimeType: string;
  sizeBytes: number;
  pageCount: number;
  sha256: string;
};

export type ExamExportCompileError = {
  questionId?: string;
  artifact?: string;
  file?: string;
  line?: number;
  message: string;
};

export type ExamExportJob = {
  id: string;
  schoolId: string;
  classId: string;
  activityId: string;
  activityVersionId: string;
  contentSha256: string;
  requestedBy: string;
  status: ExamExportJobStatus;
  config: {
    formCodes: string[];
    seed: number;
    templateId: string;
    audienceMode: ExamExportAudienceMode;
    artifacts: ExamExportArtifactKind[];
    sortByDifficulty: boolean;
    headerOverride: ExamPaperHeader | null;
  };
  formsManifest: Record<string, unknown> | null;
  files: ExamExportFile[];
  compileErrors: ExamExportCompileError[];
  errorCode: string | null;
  startedAt: string | null;
  completedAt: string | null;
  createdAt: string;
  updatedAt: string;
};

export type ExamLatexLintError = {
  questionId: string;
  field: string;
  detail: string;
  offendingToken: string;
};

export type ExamLatexLintResult = {
  valid: boolean;
  errors: ExamLatexLintError[];
};

export type VisualCatalogMathClass = {
  id: string;
  label: string;
  example: string;
};

export type VisualCatalogChemCompound = {
  dictId: string;
  name: string;
  formula: string;
  smiles: string;
};

export type VisualBlockCatalog = {
  mathClasses: VisualCatalogMathClass[];
  chemCompounds: VisualCatalogChemCompound[];
};

export type VisualBlockBuildInput = {
  classId: string;
  kind: 'variation_table' | 'function_plot' | 'chem_structure';
  spec: Record<string, unknown>;
  placement?: VisualPlacement;
  caption?: string;
  alt?: string;
  blockId?: string;
  signal?: AbortSignal;
};

export type VisualVariantsInput = {
  classId: string;
  kind: 'variation_table' | 'function_plot';
  spec: Record<string, unknown>;
  count?: number;
  signal?: AbortSignal;
};

export interface ExamStudioPort {
  loadContext(classId: string, signal?: AbortSignal): Promise<ExamStudioContext>;
  listSections(input: {
    classId: string;
    documentVersionIds: string[];
    content?: QuizContent;
    signal?: AbortSignal;
  }): Promise<QuizSectionSummary[]>;
  preflight(input: ExamStudioBlueprintInput & { includeBankCoverage?: boolean; signal?: AbortSignal }): Promise<ExamPreflightResult>;
  createExamJob(input: ExamStudioBlueprintInput & { signal?: AbortSignal }): Promise<{ id: string; status: 'QUEUED' }>;
  getExamJob(input: { classId: string; jobId: string; signal?: AbortSignal }): Promise<ExamQuizJob>;
  cancelExamJob(input: { classId: string; jobId: string }): Promise<{ cancelled: boolean; status: ExamJobStatus }>;
  listJobDrafts(input: { classId: string; jobId: string; signal?: AbortSignal }): Promise<ExamDraftItem[]>;
  reviewDraft(input: {
    classId: string;
    draftId: string;
    decision: 'accept' | 'edit' | 'reject' | 'regenerate';
    reason?: string;
    editedItem?: Record<string, unknown>;
  }): Promise<{ status: QuizDraftStatus }>;
  reviewBatch(input: {
    classId: string;
    jobId: string;
    draftIds: string[];
    decision: 'accept' | 'reject';
    reason?: string;
  }): Promise<{ updated: number }>;
  regenerateDraft(input: { classId: string; draftId: string; instruction?: string }): Promise<ExamDraftItem>;
  regenerateCell(input: {
    classId: string;
    jobId: string;
    rowIndex: number;
    instruction?: string;
  }): Promise<ExamDraftItem[]>;
  exportExamPaper(input: {
    classId: string;
    jobId: string;
    targetKind: 'ASSESSMENT' | 'PRACTICE';
    title?: string;
    topic?: string;
    code?: string;
    paperHeader?: ExamPaperHeader;
    durationMinutes?: number;
    draftIds?: string[];
    formIndex?: number;
    idempotencyKey?: string;
  }): Promise<ExamPaperExportReceipt>;
  getVisualCatalog?(input: { classId: string; signal?: AbortSignal }): Promise<VisualBlockCatalog>;
  buildVisualBlock?(input: VisualBlockBuildInput): Promise<VisualQuestionBlock>;
  /** Engine-made distractor figures of a function figure (placement 'option', not yet bound). */
  buildVisualVariants?(input: VisualVariantsInput): Promise<Array<{ label: string; block: VisualQuestionBlock }>>;
}

export interface ExamExportPort {
  lintLatex(input: {
    classId: string;
    questions: Record<string, unknown>[];
    questionGroups?: Record<string, unknown>[];
  }): Promise<ExamLatexLintResult>;
  createExport(input: {
    classId: string;
    activityId: string;
    versionId: string;
    formCodes: string[];
    seed?: number;
    templateId?: 'thpt_2025_standard';
    audienceMode: ExamExportAudienceMode;
    artifacts: ExamExportArtifactKind[];
    sortByDifficulty?: boolean;
    headerOverride?: ExamPaperHeader;
  }): Promise<ExamExportJob>;
  listExports(input: {
    classId: string;
    activityId: string;
    versionId: string;
    signal?: AbortSignal;
  }): Promise<ExamExportJob[]>;
  getExport(input: { classId: string; exportId: string; signal?: AbortSignal }): Promise<ExamExportJob>;
  downloadExportFile(input: {
    classId: string;
    exportId: string;
    fileId: string;
  }): Promise<{ blob: Blob; filename: string; mimeType: string }>;
}

const DEFAULT_LEVEL_CYCLE: readonly QuizLevel[] = ['biet', 'hieu', 'van_dung'];
const EXERCISE_ELIGIBLE_TYPES = new Set<ExamAiItemType>(['single_choice', 'short_answer', 'short_essay']);

export function defaultSchoolYearLabel(now = new Date()): string {
  const year = now.getMonth() >= 7 ? now.getFullYear() : now.getFullYear() - 1;
  return `${year} - ${year + 1}`;
}

function foldSubjectText(value: string): string {
  return value
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .replace(/[đĐ]/g, 'd')
    .toLowerCase();
}

export function subjectVisualSupport(subjectDomain: string): ExamVisualDomain {
  const matched = EXAM_SUBJECT_OPTIONS.find(opt => opt.id === subjectDomain);
  if (matched) return matched.visualSupport;
  const norm = foldSubjectText(subjectDomain);
  const words = new Set(norm.match(/[a-z0-9]+/g) ?? []);
  if (words.has('toan') || norm.includes('math')) return 'math';
  if (words.has('hoa') || norm.includes('chem')) return 'chem';
  return null;
}

export function inferExamSubject(
  presetId: string,
  ...hints: Array<string | undefined>
): string {
  for (const hint of hints) {
    if (typeof hint !== 'string' || !hint.trim()) continue;
    const norm = foldSubjectText(hint);
    const words = new Set(norm.match(/[a-z0-9]+/g) ?? []);
    if (words.has('toan') || norm.includes('math')) return 'Toán học';
    if (words.has('hoa') || norm.includes('chem')) return 'Hóa học';
    if (norm.includes('vat li') || norm.includes('vat ly') || norm.includes('phys')) return 'Vật lí';
    if (words.has('sinh') || norm.includes('bio')) return 'Sinh học';
    if (words.has('tin') || norm.includes('informatic')) return 'Tin học';
    if (norm.includes('ngu van') || words.has('van') || norm.includes('literature')) return 'Ngữ văn';
    if (norm.includes('lich su') || words.has('su') || norm.includes('history')) return 'Lịch sử';
    if (norm.includes('dia li') || norm.includes('dia ly') || words.has('dia') || norm.includes('geograph')) return 'Địa lí';
    if (words.has('gdktpl') || norm.includes('kinh te phap luat')) return 'GDKTPL';
    if (norm.includes('tieng anh') || words.has('anh') || norm.includes('english')) return 'Tiếng Anh';
  }
  if (presetId === 'thpt_2025_toan') return 'Toán học';
  return 'Khác';
}

export function resolveApiSubject(subjectDomain: string, paperSubjectName?: string): string {
  const cleanDomain = subjectDomain.trim();
  if (cleanDomain && cleanDomain !== 'Khác') return cleanDomain;
  return (paperSubjectName ?? '').trim();
}

const VISUAL_BOOST_PRIORITY: Record<ExamAiItemType, number> = {
  single_choice: 0,
  true_false_4: 1,
  short_answer: 2,
  multiple_choice: 3,
  short_essay: 4,
};

export function applyMatrixVisualPreset(
  matrix: ExamMatrixCell[],
  preset: 'off' | 'auto' | 'boost',
): ExamMatrixCell[] {
  if (preset === 'off') {
    return matrix.map(cell => ({ ...cell, visualMode: 'off' }));
  }
  if (preset === 'auto') {
    return matrix.map(cell => {
      const next = { ...cell };
      delete next.visualMode;
      return next;
    });
  }
  const totalCount = matrix.reduce((sum, cell) => sum + cell.count, 0);
  const targetCount = Math.max(1, Math.round(totalCount * 0.25));
  const candidateIndices = matrix
    .map((cell, idx) => ({ cell, idx }))
    .filter(item => item.cell.type !== 'short_essay')
    .sort((a, b) => {
      const diff = VISUAL_BOOST_PRIORITY[a.cell.type] - VISUAL_BOOST_PRIORITY[b.cell.type];
      return diff !== 0 ? diff : a.idx - b.idx;
    });
  const picked = new Set<number>();
  let acc = 0;
  for (const item of candidateIndices) {
    if (acc >= targetCount) break;
    picked.add(item.idx);
    acc += item.cell.count;
  }
  return matrix.map((cell, idx) => {
    if (picked.has(idx)) {
      return { ...cell, visualMode: 'prefer' as const };
    }
    const next = { ...cell };
    delete next.visualMode;
    return next;
  });
}

// Levels whose items a content mode takes from the book's exercises (mirrors presets.py).
const EXERCISE_LEVELS: Record<QuizContent, readonly QuizLevel[]> = {
  theory: [],
  mixed: ['van_dung'],
  exercise: ['hieu', 'van_dung'],
};

/**
 * Distribute a preset's parts across sections and cognitive levels (same rule as
 * `build_matrix_from_preset` in services/rag). Each part cycles Biết → Hiểu → Vận dụng
 * item by item, so every part carries all levels. `content` decides which levels of the
 * exercise-eligible parts come from the book's exercises (mixed: Vận dụng; exercise: Hiểu
 * and Vận dụng); Biết items and true/false parts stay on theory. `hasExercises(index)`
 * says whether a section contains exercises; sections without keep those items on theory.
 */
export function buildMatrixFromPreset(
  preset: ExamPreset,
  sections: readonly (string | string[])[],
  content: QuizContent = 'theory',
  hasExercises: (sectionIndex: number) => boolean = () => true,
): ExamMatrixCell[] {
  if (!sections.length) return [];
  const rows: ExamMatrixCell[] = [];
  const secCount = sections.length;
  let remainderOffset = 0;
  for (const part of preset.sections) {
    const base = Math.floor(part.count / secCount);
    const rem = part.count % secCount;
    let levelCursor = 0;
    sections.forEach((sec, index) => {
      // Rotate which sections receive the remainder so the first one is not always favoured.
      const qty = base + ((((index - remainderOffset) % secCount) + secCount) % secCount < rem ? 1 : 0);
      if (qty <= 0) return;
      const perLevel: Record<QuizLevel, number> = { biet: 0, hieu: 0, van_dung: 0 };
      for (let i = 0; i < qty; i += 1) {
        perLevel[DEFAULT_LEVEL_CYCLE[levelCursor % DEFAULT_LEVEL_CYCLE.length]] += 1;
        levelCursor += 1;
      }
      let exerciseCount = 0;
      if (EXERCISE_ELIGIBLE_TYPES.has(part.aiItemType) && hasExercises(index)) {
        for (const level of EXERCISE_LEVELS[content]) {
          exerciseCount += perLevel[level];
          perLevel[level] = 0;
        }
      }
      const cells: [QuizLevel, number, ExamSourceMode][] = [
        ...DEFAULT_LEVEL_CYCLE.map((level): [QuizLevel, number, ExamSourceMode] => [level, perLevel[level], 'theory']),
        ['van_dung', exerciseCount, 'exercise'],
      ];
      for (const [level, count, source] of cells) {
        if (count <= 0) continue;
        rows.push({
          section: Array.isArray(sec) ? [...sec] : sec,
          sectionKey: part.sectionKey,
          type: part.aiItemType,
          level,
          count,
          source,
          points: part.pointsPerItem,
          ...(part.answerFormat ? { answerFormat: part.answerFormat } : {}),
        });
      }
    });
    remainderOffset = (remainderOffset + rem) % secCount;
  }
  return rows;
}
