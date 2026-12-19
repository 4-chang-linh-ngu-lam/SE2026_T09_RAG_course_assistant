export type Role = 'STUDENT' | 'LECTURER' | 'ADMIN';
export type User = { id: string; email: string | null; username: string | null; school_id: string | null; display_name: string | null; roles: Role[]; status: 'ACTIVE' | 'PENDING_VERIFICATION' | 'LOCKED' };
export type Login = { username: string; password: string; email?: never } | { email: string; password: string; username?: never };
export type DataRequestType = 'ACCESS' | 'EXPORT' | 'CORRECTION' | 'DELETE';
export type DataRequest = { id: string; user_id: string; type: DataRequestType; reason: string | null; status: 'PENDING' | 'IN_REVIEW' | 'COMPLETED' | 'REJECTED'; resolution_note: string | null; created_at: string; updated_at: string };
export type Page<T> = { items: T[]; next_cursor: string | null };
export type IssuedCode = { student: Pick<User, 'id' | 'email' | 'username' | 'school_id' | 'status'>; purpose: 'ACTIVATION' | 'PASSWORD_RESET'; code: string; expires_at: string };

// Frontend view models, NOT unapproved service payloads.
export type ClassSummary = {
  id: string;
  code: string;
  name: string;
  status: 'ACTIVE' | 'ARCHIVED';
  metadata: string;
  teachingRole?: 'PRIMARY' | 'ASSISTING';
  teacherName?: string;
  studentCount?: number;
  membershipStatus?: 'ACTIVE' | 'ENDED';
};

export type FeedComment = {
  id: string;
  postId: string;
  authorId: string;
  authorName: string;
  authorRole?: 'TEACHER' | 'STUDENT';
  authorClass?: string;
  content: string;
  createdAt: string;
  canDelete?: boolean;
};

export type FeedPost = {
  id: string;
  classId: string;
  authorId: string;
  authorName: string;
  authorRole?: 'TEACHER' | 'STUDENT';
  authorAvatar?: string;
  title?: string;
  content: string;
  createdAt: string;
  updatedAt?: string;
  isAnnouncement?: boolean;
  canEdit?: boolean;
  canDelete?: boolean;
  comments: FeedComment[];
  commentsNextCursor?: string | null;
};

export type CalendarEvent = {
  id: string;
  classId?: string;
  className?: string;
  title: string;
  description?: string;
  category: 'CLASS' | 'ASSIGNMENT' | 'EXAM' | 'OTHER';
  start: string; // e.g. "2026-10-16T07:00:00" or time string
  end?: string;
  date: string; // YYYY-MM-DD
  timeRange?: string; // e.g. "07:00 – 09:15"
  readOnly?: boolean; // Learning deadlines are projected read-only
  teacherName?: string;
  location?: string;
  href?: string;
};

export type NotificationItem = {
  id: string;
  userId: string;
  eventType?: string;
  title: string;
  content: string;
  category: 'MATERIAL' | 'ASSIGNMENT' | 'EXAM' | 'CLASS' | 'SYSTEM';
  categoryLabel?: string;
  createdAt: string;
  isRead: boolean;
  classId?: string;
  className?: string;
  targetHref?: string;
  targetLabel?: string;
  secondaryHref?: string;
  secondaryLabel?: string;
  actionHint?: string;
};

export type TutorSuggestionItem = {
  classId: string;
  prompt: string;
};

export type StudentHomeOverview = {
  activeClasses: ClassSummary[];
  upcomingTasks: {
    id: string;
    type: 'ASSIGNMENT' | 'EXAM' | 'MATERIAL';
    title: string;
    className: string;
    dueDetail: string;
    daysLeftLabel: string;
    badgeStyle?: string;
    href: string;
    actionLabel: string;
  }[];
  recentStudies: {
    id: string;
    type: 'MATERIAL' | 'PRACTICE';
    title: string;
    className: string;
    progressText: string;
    progressPercent: number;
    href: string;
    actionLabel: string;
    extraNote?: string;
  }[];
  tutorSuggestions: TutorSuggestionItem[];
};

export type TeacherHomeOverview = {
  termLabel?: string;
  assignedClasses: ClassSummary[];
  recentDiscussions: {
    id: string;
    studentName: string;
    className: string;
    classId: string;
    createdAt: string;
    content: string;
  }[];
  todaySchedule: CalendarEvent[];
  stats?: {
    totalClasses: number;
    totalStudents: number;
    pendingGrading?: number;
  };
};

export type ClassOverviewData = {
  summary: ClassSummary;
  announcement?: {
    id: string;
    authorName: string;
    authorRole: string;
    authorInitials: string;
    timeAgo: string;
    title: string;
    content: string;
    deadlineNotice?: string;
  };
  recentMaterials: {
    id: string;
    title: string;
    format: DocumentFormat;
    detail: string;
    href: string;
    sourceMeta?: string;
  }[];
  upcomingActivities: {
    id: string;
    type: 'ASSIGNMENT' | 'PRACTICE' | 'EXAM';
    title: string;
    dueDetail: string;
    badgeLabel: string;
    badgeStyle: string;
    href: string;
    actionLabel: string;
    isOfficial?: boolean;
    duration?: string;
  }[];
};

export type HistoryClassData = {
  summary: ClassSummary;
  historyNotice: string;
  conversations: {
    id: string;
    title: string;
    date: string;
    preview: string;
    messages: {
      role: 'user' | 'assistant';
      content: string;
      timestamp: string;
    }[];
  }[];
  notes?: {
    id: string;
    title: string;
    date: string;
    content: string;
  }[];
};

// Stage 2: Document, Library, Reader, Notes and AI Tutor View Models
export type DocumentFormat = 'PDF' | 'PPTX' | 'DOCX' | 'TXT' | 'MD' | 'UNKNOWN';
export type ProcessingStatus = 'READY' | 'PROCESSING' | 'PENDING' | 'NEEDS_REVIEW' | 'FAILED';

export type DocumentCapabilityPolicy = {
  maxSizeBytes: number;
  maxPages?: number;
  allowedExtensions: string[];
  allowedMimeTypes: string[];
};

export type DocumentItem = {
  id: string;
  title: string;
  description?: string;
  format: DocumentFormat;
  currentVersion: number;
  /** Opaque serving version ID used only by Document's authorized original-file route. */
  activeVersionId?: string;
  processingStatus: ProcessingStatus;
  processingError?: string;
  ownerId: string;
  ownerName: string;
  createdAt: string;
  updatedAt: string;
  locatorCountLabel?: string; // e.g. "12 trang", "18 slide", "4 mục", "5 mục"
  pageCount?: number;
  slideCount?: number;
  sectionCount?: number;
  sharedClassCount?: number;
  sharedClasses?: { classId: string; className: string; grantedAt: string }[];
  isBookmarked?: boolean;
  canManageSource?: boolean; // true if logged-in teacher is owner
  canRevokeGrant?: boolean; // true if teacher has grant permission in class (Rule O1)
};

export type DocumentVersion = {
  id?: string;
  versionNumber: number;
  filename: string;
  fileSizeFormatted: string;
  uploadedAt: string;
  status: ProcessingStatus;
  errorMessage?: string;
  isServing?: boolean;
  isSuperseded?: boolean;
  reviewSummary?: { reviewItemCount: number; flagCodes: string[]; flaggedPages: number[] };
};

export type ClassDocumentGrant = {
  grantId?: string;
  classId: string;
  className: string;
  classCode: string;
  isShared: boolean;
  grantedAt?: string;
  servingVersion: number;
  classStatus?: ClassSummary['status'];
  canRevoke?: boolean;
};

export type PersonalNoteItem = {
  id: string;
  userId?: string;
  documentId: string;
  documentTitle: string;
  documentFormat: DocumentFormat;
  version?: number;
  classId: string;
  className: string;
  classStatus?: ClassSummary['status'];
  locator: string; // e.g. "Trang 3", "Slide 5", "Mục 2"
  pageNumber?: number;
  sourceQuote?: string;
  isSourceAccessible: boolean;
  noteText: string;
  updatedAt: string;
  isArchivedClassEditable?: boolean; // Rule O2
};

export type BookmarkItem = {
  id: string;
  userId?: string;
  documentId: string;
  documentTitle: string;
  documentFormat: DocumentFormat;
  version?: number;
  classId: string;
  className: string;
  classStatus?: ClassSummary['status'];
  locator: string;
  pageNumber?: number;
  createdAt: string;
  isSourceAccessible: boolean;
};

export type DocumentDiagram =
  | { kind: 'parabola'; title: string; direction: 'UP' | 'DOWN'; vertexLabel: string; axisLabel: string }
  | { kind: 'variation'; title: string; xLabels: [string, string, string]; extremumLabel: string; directions: ['UP' | 'DOWN', 'UP' | 'DOWN'] };

export type DocumentReaderModel = {
  document: DocumentItem;
  servingVersion: number;
  viewingVersion?: number;
  isSourceAccessible: boolean;
  revokedReason?: string;
  outline: { id: string; label: string; pageNumber: number }[];
  currentPage: number;
  totalPages: number;
  pageContents?: {
    pageNumber: number;
    title: string;
    diagramType?: 'parabola' | 'variation_table' | 'formula_list' | 'text_section';
    diagrams?: DocumentDiagram[];
    paragraphs: string[];
    formulas?: string[];
  }[];
  notes: PersonalNoteItem[];
};

export type TutorMode = 'QUICK_QA' | 'STEP_BY_STEP';

export type CitationItem = {
  id: string;
  documentId: string;
  documentTitle: string;
  version?: number;
  locator: string;
  pageNumber?: number;
  excerpt: string;
  readerHref: string;
  isAccessible: boolean;
  /** BUSINESS_RULES C7: the excerpt is a machine reading of a figure, never printed document text. */
  kind?: 'figure_reading';
  figure?: { documentVersionId: string; blockId: string };
};

/** A document figure shown with a tutor answer (reference only; Document serves it under the viewer's grant). */
export type TutorMedia = QuestionImageBlock & {
  /** Why the figure belongs to the answer: its reading was cited, the cited text refers to it, its caption was quoted, or (last resort) it is on the cited page. */
  via: 'reading' | 'anchor' | 'caption' | 'page';
};

export type TutorVisualWidget = {
  title: string;
  kind: 'variation_table' | 'plot_2d' | 'geometry_2d' | 'sandbox_html';
  html: string;
  caption?: string;
  interactive?: boolean;
  height?: number;
};

export type TutorClaim = {
  text: string;
  basis: 'source' | 'general';
  label?: string;
  /** BUSINESS_RULES C7: the claim rests on a machine reading of a figure. */
  figureReading?: boolean;
  /** Figures that go with this claim. */
  media?: TutorMedia[];
};

export type TutorMessage = {
  id: string;
  conversationId: string;
  role: 'user' | 'assistant';
  content: string;
  claims?: TutorClaim[];
  visual?: TutorVisualWidget;
  answerStatus?: 'answered' | 'partially_answered' | 'insufficient_evidence' | 'source_access_revoked';
  notice?: string;
  missingParts?: string[];
  allowSolutionReveal?: boolean;
  validAttempts?: number;
  hintRevealAfter?: number;
  attemptsUntilReveal?: number;
  canRevealSolution?: boolean;
  timestamp: string;
  stepNumber?: number;
  totalSteps?: number;
  stepState?: 'PLANNED' | 'HINT' | 'IN_PROGRESS' | 'SOLVED' | 'REVEALED';
  pedagogicalHint?: string;
  knowledgeType?: 'CLASS_SOURCE' | 'GENERAL_KNOWLEDGE';
  citations?: CitationItem[];
  /** Figures not tied to any displayed claim. */
  media?: TutorMedia[];
  isStreaming?: boolean;
  isFailed?: boolean;
  isIncomplete?: boolean;
};

export type TutorConversation = {
  id: string;
  userId?: string;
  classId: string;
  title: string;
  updatedAt: string;
  preview: string;
  messages: TutorMessage[];
};

export type StudentTutorWorkspaceData = {
  classSummary: ClassSummary;
  conversations: TutorConversation[];
  activeConversationId: string | null;
  isOfficialAssessmentActive: boolean; // Rule D6
  assessmentTitle?: string;
  assessmentHref?: string;
  classHasSources: boolean; // AI01 state
  classDocuments?: DocumentItem[];
  citations: CitationItem[];
  quickNotes: PersonalNoteItem[];
};

export type TutorPolicyConfig = {
  allowGeneralKnowledge: boolean;
  hintRevealAfter: number;
  allowSolutionReveal: boolean;
  guidanceLevel: 'light' | 'balanced' | 'strong';
  maxAnswerWords: number;
  version: number | null;
};

export type TeacherTutorInstructionConfig = {
  classId: string;
  instructions: string;
  updatedAt: string;
  maxChars: number;
  disclaimer: string;
  policy?: TutorPolicyConfig;
};

// Stage 3 Learning Domain Types
export type EvidenceQuote = {
  quote: string;
  pageNumber?: number;
  statementLabel?: string;
};

export type LearningSourceReference = {
  documentId: string;
  documentTitle: string;
  versionNumber: number;
  locator: string;
  displayText: string;
  isAccessible?: boolean;
  pageNumber?: number;
  quotes?: EvidenceQuote[];
  accessScope?: 'CLASS_GRANT' | 'TEACHER_LIBRARY';
};

export type QuestionType = 'single_choice' | 'multiple_choice' | 'true_false' | 'short_answer' | 'short_essay';
/** Where AI questions come from: lesson facts, new problems modelled on the book's exercises, or both. */
export type QuizContent = 'theory' | 'exercise' | 'mixed';
export const QUIZ_CONTENT_LABELS: Record<QuizContent, string> = {
  theory: 'Lý thuyết trong bài học',
  exercise: 'Bài tập (biến thể từ bài tập trong sách)',
  mixed: 'Kết hợp lý thuyết và bài tập',
};
/** Exercise-based questions allow single-choice, short-answer and short-essay items. */
export const quizContentAllows = (content: QuizContent, type: QuestionType) =>
  content === 'theory' || type === 'single_choice' || type === 'short_answer' || type === 'short_essay';

export type QuizLevel = 'biet' | 'hieu' | 'van_dung';
export const QUIZ_LEVEL_LABELS: Record<QuizLevel, string> = {
  biet: 'Nhận biết (Biết)',
  hieu: 'Thông hiểu (Hiểu)',
  van_dung: 'Vận dụng',
};
export const QUIZ_FLAG_LABELS: Record<string, string> = {
  answer_in_stem: 'Đáp án lộ trong đề',
  correct_option_longest: 'Đáp án đúng dài vượt trội',
  option_length_imbalance: 'Độ dài phương án chênh lệch',
  banned_option_phrase: 'Chứa cụm từ bị cấm',
  correct_echoes_stem: 'Đáp án lặp từ đề bài',
  key_number_not_in_source: 'Số liệu chưa rõ trong nguồn',
  key_contradicts_evidence: 'Đáp án mâu thuẫn trích dẫn',
  true_statement_number_not_in_source: 'Số liệu mệnh đề đúng chưa rõ',
  true_statement_contradicts_evidence: 'Mệnh đề đúng mâu thuẫn trích dẫn',
  negative_stem_auto_uppercased: 'Đã viết hoa từ phủ định',
  exercise_variant: 'Biến thể bài tập (cần kiểm tra)',
  exercise_numbers_unchanged: 'Chưa đổi số liệu so với sách',
  source_quality_warning: 'Nguồn có cảnh báo chất lượng',
  judge_unavailable: 'Chưa kiểm chứng được entailment',
  key_not_entailed: 'Đáp án chưa được nguồn suy ra rõ',
  solver_unavailable: 'Chưa chạy giải thử tự động',
  solver_undetermined: 'AI giải thử chưa chốt đáp án',
  solver_disagrees: 'AI giải thử ra đáp án khác',
  near_duplicate: 'Gần trùng câu hỏi đã có',
  cross_part_fact_overlap: 'Trùng ý giữa các phần thi',
  possible_answer_leakage: 'Có thể lộ đáp án sang câu khác',
  latex_math_syntax_issue: 'Công thức không in được (sai cú pháp, lệnh ngoài danh sách hoặc ký hiệu ngoài $…$)',
  thpt_4char_numeric_invalid: 'Đáp án Phần III vượt quá 4 ký tự (-, 0-9)',
  non_self_contained_reference: 'Câu hỏi còn tham chiếu tài liệu/hình vẽ ngoài',
  equivalent_numeric_options: 'Có 2 phương án trùng giá trị số học',
  true_false_trivial_negation_pair: 'Cặp mệnh đề Đúng/Sai chỉ đảo phủ định máy móc',
  essay_rubric_copies_model_answer: 'Rubric giáo viên bị trùng nguyên văn đáp án mẫu',
  visual_requested_missing: 'Thiếu hình minh họa theo yêu cầu ma trận',
  visual_key_unverified: 'Chưa đối chiếu được đáp án với hình',
};
export type QuizRejectReason =
  | 'wrong_key'
  | 'ambiguous'
  | 'off_curriculum'
  | 'too_easy'
  | 'too_hard'
  | 'language'
  | 'duplicate'
  | 'unsupported_by_source'
  | 'other';

export const QUIZ_REJECT_REASON_LABELS: Record<QuizRejectReason, string> = {
  wrong_key: 'Sai đáp án / lời giải',
  ambiguous: 'Câu hỏi mơ hồ, có thể hiểu nhiều nghĩa',
  off_curriculum: 'Ngoài phạm vi kiến thức / ma trận',
  too_easy: 'Quá dễ so với mức độ mục tiêu',
  too_hard: 'Quá khó / vượt mức độ mục tiêu',
  language: 'Lỗi diễn đạt, chính tả hoặc ký hiệu toán',
  duplicate: 'Trùng hoặc quá giống câu khác',
  unsupported_by_source: 'Không đủ căn cứ từ tài liệu lớp',
  other: 'Lý do khác',
};

export function isValidThpt4CharNumeric(raw: string): boolean {
  const val = raw.trim().replace(/\./g, ',');
  if (!val || val.length > 4) return false;
  if (!/^-?\d+(?:,\d+)?$/.test(val)) return false;
  return Number.isFinite(Number(val.replace(',', '.')));
}
export type QuizDraftStatus =
  | 'GENERATED'
  | 'PASSED'
  | 'FLAGGED'
  | 'REJECTED_AUTO'
  | 'ACCEPTED'
  | 'EDITED_ACCEPTED'
  | 'REJECTED'
  | 'REGENERATE'
  | 'EXPORT_PENDING'
  | 'EXPORTED'
  | 'BLOCKED';
export type QuizJobProgress = {
  stage: 'proposing' | 'queued' | 'running' | 'loading';
  completedItems: number;
  totalItems: number;
};
export type QuizShortage = {
  rowIndex: number;
  section: string | string[];
  type: string;
  level: QuizLevel;
  requested: number;
  filled: number;
};
export type QuizSectionSummary = {
  documentVersionId: string;
  sectionPath: string[];
  label: string;
  theoryUnits: number;
  exerciseUnits: number;
};
export type QuizDraftMetadata = {
  draftId: string;
  slotId: string;
  status: QuizDraftStatus;
  level: QuizLevel;
  flags: string[];
  source: 'theory' | 'exercise';
  regenerations: number;
  formIndex: number;
  duplicateOf: string | null;
  rowIndex?: number;
  sectionKey?: string;
  points?: number;
  answerFormat?: 'text' | 'thpt_4char_numeric';
};

export function quizStageLabel(progress: QuizJobProgress): string {
  if (progress.stage === 'proposing') return 'Đang lập dàn ý câu hỏi…';
  if (progress.stage === 'queued') return 'Đang chờ hàng xử lý AI…';
  if (progress.stage === 'loading') return 'Đang tải danh sách câu hỏi…';
  if (progress.totalItems > 0) {
    return `Đang sinh & kiểm chứng câu hỏi (${progress.completedItems}/${progress.totalItems})…`;
  }
  return 'Đang sinh câu hỏi…';
}

export function summarizeQuizShortages(shortages: QuizShortage[]): string {
  const filled = shortages.reduce((sum, item) => sum + item.filled, 0);
  const requested = shortages.reduce((sum, item) => sum + item.requested, 0);
  return `Nguồn hiện tại chỉ đủ tạo ${filled}/${requested} câu hỏi đạt kiểm chứng. Hãy bật "Khai thác nhiều góc độ" hoặc chọn phạm vi rộng hơn nếu cần thêm.`;
}

/** Content printed with a question: an evidence table copied by the AI service or written by the teacher. */
/** Figure printed with a question: a reference to a document figure, loaded with the viewer's own access. */
export type QuestionImageBlock = { kind: 'image'; caption: string; documentId: string; documentVersionId: string; blockId: string; page?: number };
export type VisualPlacement = 'stem' | 'option' | 'solution';
export type VisualOrigin = 'ai_spec' | 'teacher' | 'teacher_manual';
export type VariationTablePos = 'bottom' | 'mid' | 'top';
export type VariationTableYCell =
  | { kind: 'value' | 'inf'; v: string; pos: VariationTablePos }
  | { kind: 'jump'; left: { v: string; pos: VariationTablePos }; right: { v: string; pos: VariationTablePos } };
export type VariationTableComputed = {
  xs: Array<{ tex: string; exact: string }>;
  d_marks: Array<'' | '0' | 'd'>;
  signs: Array<'+' | '-'>;
  arrows: Array<'up' | 'down'>;
  /** Empty when `rows` is `['sign']` (bảng xét dấu đạo hàm). */
  ys: VariationTableYCell[];
  /** Row labels: y'/y (default), f'(x)/f(x) or g'(x)/g(x). */
  fn?: 'y' | 'f' | 'g';
  /** `['sign']` = sign table of the derivative only; absent = full variation table. */
  rows?: ['sign'];
};
export type FunctionPlotAsymptote =
  | { type: 'v'; x: number }
  | { type: 'h'; y: number }
  | { type: 'oblique'; slope: number; intercept: number };
export type FunctionPlotComputed = {
  window: { x0: number; x1: number; y0: number; y1: number };
  segments: Array<Array<[number, number]>>;
  asymptotes: FunctionPlotAsymptote[];
  points: Array<{ x: number; y: number; label: string; guides: boolean }>;
  ticks: { x: number[]; y: number[] };
  axis_labels: { x: string; y: string; origin: string };
};
export type ChemStructureComputed = {
  atoms: Array<{ id: number; el: string; x: number; y: number; charge: number; h: number }>;
  bonds: Array<{ a: number; b: number; order: 1 | 2 | 3; aromatic: boolean }>;
  viewBox: [number, number, number, number];
  formula: string;
  style: 'condensed_2d' | 'expanded' | 'skeletal';
  name: string;
};
export type VisualBlockEnvelope<K extends 'variation_table' | 'function_plot' | 'chem_structure', C> = {
  id: string;
  kind: K;
  schema_version: 1;
  origin: VisualOrigin;
  placement: VisualPlacement;
  /** With `placement: 'option'`: the id of the answer option this figure illustrates. */
  option_id?: string;
  computed: C;
  spec_hash: string;
  caption: string;
  alt: string;
  spec?: Record<string, unknown>;
  engine?: { name: string; version: string };
};
export type VariationTableBlock = VisualBlockEnvelope<'variation_table', VariationTableComputed>;
export type FunctionPlotBlock = VisualBlockEnvelope<'function_plot', FunctionPlotComputed>;
export type ChemStructureBlock = VisualBlockEnvelope<'chem_structure', ChemStructureComputed>;
export type VisualQuestionBlock = VariationTableBlock | FunctionPlotBlock | ChemStructureBlock;
export type QuestionBlock =
  | QuestionImageBlock
  | { kind: 'table'; caption: string; headers: string[]; rows: string[][] }
  | { kind: 'note'; caption: string; text: string }
  | VisualQuestionBlock;

export type SingleChoiceOption = { id: string; label: string; text: string };
export type SingleChoiceQuestion = {
  id: string;
  type: 'single_choice';
  prompt: string;
  options: SingleChoiceOption[];
  correctOptionId?: string; // stripped from student attempt snapshot
  explanation?: string;
  sourceReference?: string;
  sourceRef?: LearningSourceReference;
  blocks?: QuestionBlock[];
  points?: number;
  topic?: string;
  isReviewed?: boolean;
  isAiProposed?: boolean;
  aiMeta?: QuizDraftMetadata;
};

export type MultipleChoiceOption = { id: string; label: string; text: string };
export type MultipleChoiceQuestion = {
  id: string;
  type: 'multiple_choice';
  prompt: string;
  options: MultipleChoiceOption[];
  correctOptionIds?: string[]; // stripped from student attempt snapshot
  explanation?: string;
  sourceReference?: string;
  sourceRef?: LearningSourceReference;
  blocks?: QuestionBlock[];
  points?: number;
  topic?: string;
  isReviewed?: boolean;
  isAiProposed?: boolean;
  aiMeta?: QuizDraftMetadata;
};

export type TrueFalseStatement = { id: string; label: string; text: string; isCorrect?: boolean };
export type TrueFalseQuestion = {
  id: string;
  type: 'true_false';
  prompt: string;
  statements: TrueFalseStatement[];
  explanation?: string;
  sourceReference?: string;
  sourceRef?: LearningSourceReference;
  blocks?: QuestionBlock[];
  points?: number;
  topic?: string;
  isReviewed?: boolean;
  isAiProposed?: boolean;
  aiMeta?: QuizDraftMetadata;
};

export type ShortAnswerQuestion = {
  id: string;
  type: 'short_answer';
  prompt: string;
  expectedAnswer?: string; // stripped from student attempt snapshot
  manualGradingRequired?: boolean;
  explanation?: string;
  sourceReference?: string;
  sourceRef?: LearningSourceReference;
  blocks?: QuestionBlock[];
  points?: number;
  topic?: string;
  isReviewed?: boolean;
  isAiProposed?: boolean;
  aiMeta?: QuizDraftMetadata;
  acceptedAnswers?: string[];
  tolerance?: number;
};

export type ShortEssayQuestion = {
  id: string;
  type: 'short_essay';
  prompt: string;
  expectedAnswer?: string; // stripped from student attempt snapshot
  modelAnswer?: string; // student self-check answer after check/result
  manualGradingRequired?: boolean;
  explanation?: string;
  rubric?: string;
  sourceReference?: string;
  sourceRef?: LearningSourceReference;
  blocks?: QuestionBlock[];
  points?: number;
  topic?: string;
  isReviewed?: boolean;
  isAiProposed?: boolean;
  aiMeta?: QuizDraftMetadata;
};

export type PracticeQuestion =
  | SingleChoiceQuestion
  | MultipleChoiceQuestion
  | TrueFalseQuestion
  | ShortAnswerQuestion
  | ShortEssayQuestion;

export type PracticeAnswer = {
  questionId: string;
  singleChoiceValue?: string;
  multipleChoiceValues?: string[];
  trueFalseValues?: Record<string, boolean>;
  shortAnswerValue?: string;
};

export type PracticeQuestionFeedback = {
  questionId: string;
  isCorrect: boolean | null;
  isSelfCheck?: boolean;
  score?: number | null;
  maxScore?: number;
  checkCount?: number;
  modelAnswer?: string;
  feedbackTitle: string;
  explanation: string;
  sourceReference?: string;
  sourceRef?: LearningSourceReference;
  pedagogicalHint?: string;
};

export type PracticeHistoryItem = {
  attemptId: string;
  practiceId: string;
  practiceTitle: string;
  attemptNumber: number;
  completedAt: string;
  score: { correct: number; total: number; percentage: number };
  durationMinutes: number;
  resultHref: string;
};

export type PracticeActivity = {
  id: string;
  classId: string;
  title: string;
  topic: string;
  questionCount: number;
  status: 'NOT_STARTED' | 'IN_PROGRESS' | 'COMPLETED';
  publishedVersionId: string;
  publishedVersionNumber: number;
  lastCompletedAt?: string;
  lastScore?: { correct: number; total: number; percentage: number };
  activeAttemptId?: string;
  latestResultAttemptId?: string;
  currentQuestionIndex?: number;
  totalAttempts?: number;
  history?: PracticeHistoryItem[];
  activeAttemptVersionNumber?: number;
  activeAttemptQuestionCount?: number;
};

export type PracticeAttemptDetail = {
  attemptId: string;
  practiceId: string;
  classId: string;
  ownerUserId: string;
  publishedVersionId: string;
  publishedVersionNumber: number;
  className: string;
  title: string;
  topic: string;
  teachingRole?: 'PRIMARY' | 'ASSISTING';
  primaryTeacherName: string;
  questions: PracticeQuestion[];
  savedAnswers: Record<string, PracticeAnswer>;
  checkedFeedbacks: Record<string, PracticeQuestionFeedback>;
  lastSavedAt: string;
  startedAt: string;
  currentQuestionIndex: number;
  isCompleted: boolean;
  completedAt?: string;
};

export type PracticeResultQuestionItem = {
  id: string;
  questionNumber: number;
  prompt: string;
  type: QuestionType;
  studentAnswerText: string;
  correctAnswerText: string;
  isCorrect: boolean | null;
  isSelfCheck?: boolean;
  score?: number | null;
  maxScore?: number;
  modelAnswer?: string;
  explanation: string;
  sourceReference?: string;
  sourceRef?: LearningSourceReference;
};

export type PracticeResultDetail = {
  attemptId: string;
  practiceId: string;
  classId: string;
  ownerUserId: string;
  publishedVersionId: string;
  publishedVersionNumber: number;
  className?: string;
  title: string;
  attemptNumber: number;
  completedAt: string;
  startedAt?: string;
  durationMinutes: number;
  score: { correct: number; total: number; percentage: number; earnedPoints?: number; maxPoints?: number };
  gradableCount?: number;
  selfCheckCount?: number;
  correctCount: number;
  incorrectCount: number;
  unansweredCount: number;
  studyTip?: string;
  questions: PracticeResultQuestionItem[];
};

export type PublishedPracticeVersion = {
  id: string;
  practiceId: string;
  classId: string;
  versionNumber: number;
  title: string;
  topic: string;
  questions: PracticeQuestion[];
  publishedAt: string;
  publishedByUserId: string;
};

export type TeacherActivityItem = {
  id: string;
  classId: string;
  resourceId: string;
  title: string;
  type: 'PRACTICE' | 'ASSESSMENT' | 'ASSIGNMENT';
  topic: string;
  status: 'PUBLISHED' | 'PENDING_APPROVAL' | 'DRAFT';
  dueOrTimeLabel: string;
  pendingGradingCount?: number;
  editHref?: string;
  submissionsHref?: string;
  notes?: string;
};

export type StudentPracticeListModel = {
  classId: string;
  className?: string;
  classSummary?: ClassSummary;
  activities: PracticeActivity[];
  completedHistoryCount?: number;
  history?: PracticeHistoryItem[];
};

export type TeacherActivityListModel = {
  classId?: string;
  className?: string;
  classSummary?: ClassSummary;
  activities: TeacherActivityItem[];
  teacherRoleLabel?: string;
  assignedClasses?: { id: string; name: string; isCurrent: boolean }[];
};

export type TeacherPracticeEditorModel = {
  practiceId: string;
  classId: string;
  className: string;
  title: string;
  topic: string;
  versionLabel: string;
  versionId?: string;
  currentVersionNumber: number;
  isDraft: boolean;
  questions: PracticeQuestion[];
  reviewedCount: number;
  totalQuestions: number;
  canPublish: boolean;
  availableClassSources: { id: string; title: string; version: number; isReady: boolean; documentVersionId?: string; sourceId?: string; accessScope?: 'CLASS_GRANT' | 'TEACHER_LIBRARY' }[];
};

export type WorkspaceData =
  | {
      kind: 'ready';
      classes?: ClassSummary[];
      classSummary?: ClassSummary;
      classMembers?: { id: string; displayName?: string }[];
      rows?: { id: string; title: string; detail: string; href?: string; status?: string }[];
      // Rich typed view models:
      studentHome?: StudentHomeOverview;
      teacherHome?: TeacherHomeOverview;
      classOverview?: ClassOverviewData;
      teacherMetrics?: { pendingGrading: number; openActivities: number };
      feedPosts?: FeedPost[];
      feedNextCursor?: string | null;
      calendarEvents?: CalendarEvent[];
      notifications?: NotificationItem[];
      historyData?: HistoryClassData;
      displayDate?: string;
      notificationUnreadCount?: number;
      notificationNextCursor?: string | null;
      pendingCapabilities?: string[];
      // Stage 2 specific view models:
      libraryDocuments?: DocumentItem[];
      sourceDocumentDetail?: {
        document: DocumentItem;
        versions: DocumentVersion[];
        grants: ClassDocumentGrant[];
      shareableClasses?: ClassSummary[]; // Current assigned ACTIVE classes, independent of existing grants.
      };
      capabilityPolicy?: DocumentCapabilityPolicy;
      classDocuments?: DocumentItem[];
      readerModel?: DocumentReaderModel;
      studentNotes?: PersonalNoteItem[];
      studentBookmarks?: BookmarkItem[];
      tutorWorkspace?: StudentTutorWorkspaceData;
      teacherTutorConfig?: TeacherTutorInstructionConfig;
      // Stage 3 Learning view models:
      practiceList?: StudentPracticeListModel;
      practiceAttempt?: PracticeAttemptDetail;
      practiceResult?: PracticeResultDetail;
      teacherActivities?: TeacherActivityListModel;
      teacherPracticeEditor?: TeacherPracticeEditorModel;
    }
  | { kind: 'unavailable'; message: string }
  | { kind: 'empty'; message: string };

export type RouteParams = Record<string, string>;
