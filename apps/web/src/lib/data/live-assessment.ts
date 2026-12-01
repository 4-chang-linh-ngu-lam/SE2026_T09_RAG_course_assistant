import { assessmentAttemptHref, type AssessmentAnswer, type AssessmentAnswers, type AssessmentAttempt, type AssessmentDifficulty, type AssessmentDraft, type AssessmentGrading, type AssessmentGradeHistory, type AssessmentLoad, type AssessmentPage, type AssessmentPort, type AssessmentQuestion, type AssessmentReceipt, type AssessmentResult, type AssessmentSettings, type AssessmentSource, type AssessmentSourceRef, type AssessmentSubmission, type AssessmentSummary, type AssessmentTarget, type OfficialCorrectionTarget, type PublicAssessmentQuestion } from '../assessment';
import { routeHref } from '@/config/routes';
import { ApiError } from '../api/errors';
import type { HttpRequest } from '../api/http';
import type { ClassSummary, RouteParams, TeacherActivityItem, WorkspaceData } from '../domain';
import type { LiveIdentitySession } from './live-identity';

type Row = Record<string, unknown>;
const invalid = (): never => { throw new ApiError('CONTRACT_MISMATCH', 'Dữ liệu học tập từ máy chủ chưa đúng hợp đồng.', 502); };
const row = (value: unknown): Row => typeof value === 'object' && value !== null && !Array.isArray(value) ? value as Row : invalid();
const str = (value: unknown): string => typeof value === 'string' ? value : invalid();
const optStr = (value: unknown): string | null => value == null ? null : str(value);
const iso = (value: unknown): string => { const result = new Date(str(value)); return Number.isFinite(result.getTime()) ? result.toISOString() : invalid(); };
const optIso = (value: unknown): string | null => value == null ? null : iso(value);
const number = (value: unknown): number => { const parsed = typeof value === 'number' ? value : typeof value === 'string' ? Number(value) : NaN; return Number.isFinite(parsed) ? parsed : invalid(); };
const integer = (value: unknown, fallback = 0): number => value == null ? fallback : typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : invalid();
const num = number;
const rows = (value: unknown): Row[] => { const source = row(value); return Array.isArray(source.items) ? source.items.map(row) : invalid(); };
const uuid = (value: string) => /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(value);
const noData = () => new ApiError('UNAVAILABLE', 'Learning chưa có hợp đồng cho thao tác này.', 503);
const errorNotFound = (): never => { throw new ApiError('NOT_FOUND', 'Không tìm thấy nội dung kiểm tra.', 404); };
const SHORT_ESSAY_GENERATION_ENABLED = process.env.NEXT_PUBLIC_LEARNING_AI_SHORT_ESSAY_ENABLED === 'true';
const statusLabel = (status: unknown): TeacherActivityItem['status'] => status === 'PUBLISHED' ? 'PUBLISHED' : status === 'PENDING_APPROVAL' ? 'PENDING_APPROVAL' : 'DRAFT';
async function thisAssignments(request: HttpRequest, classId: string) { return rows(await request('learningAssignments', { pathParams: { classId } })); }
function requiredClassSummary(data: WorkspaceData): ClassSummary {
  if (data.kind === 'ready' && data.classSummary) return data.classSummary;
  return errorNotFound();
}

async function classroomAssessmentSources(request: HttpRequest, classId: string): Promise<AssessmentSource[]> {
  try {
    const page = row(await request('classroomDocuments', { pathParams: { classId }, query: { limit: 100 } }));
    if (!Array.isArray(page.items)) return [];
    return page.items.flatMap(value => {
      const document = row(value);
      if (document.status !== 'ACTIVE' || document.rag_ready !== true || document.active_rag_version == null) return [];
      const version = row(document.active_rag_version);
      return [{
        documentId: str(document.id),
        documentVersionId: str(version.id),
        title: str(document.title),
        version: integer(version.version_number, 1),
        locator: '',
        accessible: true,
      }];
    });
  } catch {
    return [];
  }
}

function questionFromRead(value: unknown, itemId?: string): AssessmentQuestion {
  const source = row(value), content = row(source.content);
  const type = ({ SINGLE_CHOICE: 'single_choice', MULTIPLE_CHOICE: 'multiple_choice', TRUE_FALSE: 'true_false', SHORT_ESSAY: 'short_essay' } as Record<string, AssessmentQuestion['type']>)[str(source.type)];
  if (!type) return invalid();
  const difficulty: AssessmentDifficulty | undefined = source.difficulty == null ? undefined : source.difficulty as AssessmentDifficulty;
  if (difficulty !== undefined && difficulty !== 'biet' && difficulty !== 'hieu' && difficulty !== 'van_dung') return invalid();
  const key = source.answer_key == null ? null : row(source.answer_key);
  const rubric = source.rubric == null ? null : row(source.rubric);
  const sourceRefs: AssessmentSourceRef[] = Array.isArray(source.source_refs)
    ? source.source_refs.map(value => {
        const reference = row(value);
        return {
          documentId: str(reference.document_id),
          versionId: str(reference.version_id),
          indexRef: str(reference.index_ref),
        };
      })
    : [];
  const opts = Array.isArray(content.options) ? content.options.map(value => { const option = row(value); return { id: str(option.id), text: str(option.text) }; }) : [];
  const statements = Array.isArray(content.statements) ? content.statements.map(value => { const statement = row(value); return { id: str(statement.id), text: str(statement.text) }; }) : [];
  let answerKey: AssessmentQuestion['key'] = '';
  if (type === 'single_choice') answerKey = optStr(key?.value) ?? '';
  else if (type === 'multiple_choice') answerKey = Array.isArray(key?.selected_options) ? key!.selected_options as string[] : [];
  else if (type === 'true_false') answerKey = key?.value == null ? {} : row(key.value) as Record<string, boolean>;
  else answerKey = '';
  return {
    id: itemId ?? str(source.id), type, prompt: str(content.prompt), points: number(source.max_score), difficulty, versionNumber: integer(source.version, 1),
    ...(type === 'single_choice' || type === 'multiple_choice' ? { options: opts } : {}),
    ...(type === 'true_false' ? { statements } : {}),
    key: answerKey, explanation: optStr(content.explanation) ?? '', rubric: typeof rubric?.text === 'string' ? rubric.text : '', sourceRefs,
    reviewed: source.reviewed === true || source.status === 'ACTIVE', aiProposed: source.status === 'DRAFT',
  } as AssessmentQuestion;
}
function attemptQuestion(value: unknown): PublicAssessmentQuestion {
  const source = row(value), content = row(source.content), itemId = str(source.item_id);
  const type = ({ SINGLE_CHOICE: 'single_choice', MULTIPLE_CHOICE: 'multiple_choice', TRUE_FALSE: 'true_false', SHORT_ESSAY: 'short_essay' } as Record<string, PublicAssessmentQuestion['type']>)[str(source.type)];
  if (!type) return invalid();
  const difficulty: AssessmentDifficulty | undefined = source.difficulty == null ? undefined : source.difficulty as AssessmentDifficulty;
  if (difficulty !== undefined && difficulty !== 'biet' && difficulty !== 'hieu' && difficulty !== 'van_dung') return invalid();
  const base = { id: itemId, prompt: str(content.prompt), points: number(source.max_score), difficulty };
  if (type === 'single_choice' || type === 'multiple_choice') {
    if (!Array.isArray(content.options)) return invalid();
    return { ...base, type, options: content.options.map(value => { const item = row(value); return { id: str(item.id), text: str(item.text) }; }) };
  }
  if (type === 'true_false') {
    if (!Array.isArray(content.statements)) return invalid();
    return { ...base, type, statements: content.statements.map(value => { const item = row(value); return { id: str(item.id), text: str(item.text) }; }) };
  }
  return { ...base, type: 'short_essay' };
}
function answerFromApi(question: PublicAssessmentQuestion, value: unknown): AssessmentAnswer {
  const raw = row(value), answer = row(raw.answer);
  let answerValue: AssessmentAnswer['value'];
  if (question.type === 'single_choice') answerValue = str(answer.value);
  else if (question.type === 'multiple_choice') answerValue = Array.isArray(answer.selected_options) ? answer.selected_options.map(str) : invalid();
  else if (question.type === 'true_false') answerValue = answer.value == null ? invalid() : row(answer.value) as Record<string, boolean>;
  else answerValue = str(answer.text);
  return { questionId: question.id, value: answerValue };
}
function answerToApi(question: PublicAssessmentQuestion, answer: AssessmentAnswer): Row {
  if (question.id !== answer.questionId) return invalid();
  if (question.type === 'single_choice') return { value: answer.value };
  if (question.type === 'multiple_choice') return { selected_options: answer.value };
  if (question.type === 'true_false') return { value: answer.value };
  return { text: answer.value };
}
function decodeReceipt(value: unknown, classId: string, assignmentId: string, attempt: Row): AssessmentReceipt {
  const receipt = row(value), version = str(attempt.assessment_version_id);
  return { id: str(receipt.id), classId, assessmentId: assignmentId, attemptId: str(receipt.id), versionId: version, versionNumber: integer(attempt.assessment_version_number, 1),
    reason: receipt.reason === 'MANUAL' || receipt.reason === 'TIMEOUT' ? receipt.reason : null, submittedAt: iso(receipt.submitted_at), savedAnswerCount: integer(receipt.saved_answer_count), totalQuestionCount: integer(receipt.total_question_count), savedRevision: integer(receipt.saved_revision), resultReleased: receipt.result_released === true };
}
function decodeAttempt(value: unknown, className: string, ownerId: string): AssessmentAttempt {
  const source = row(value), assignmentId = optStr(source.assignment_id);
  if (!assignmentId) return invalid();
  const questions = Array.isArray(source.items) ? source.items.map(attemptQuestion) : invalid();
  const rawAnswers = row(source.answers ?? {}), savedAnswers: AssessmentAnswers = {};
  let savedRevision = 0, savedAt = iso(source.started_at);
  for (const question of questions) {
    const raw = rawAnswers[question.id];
    if (raw === undefined) continue;
    const saved = row(raw); savedAnswers[question.id] = answerFromApi(question, saved);
    savedRevision += integer(saved.revision);
    if (saved.saved_at && iso(saved.saved_at) > savedAt) savedAt = iso(saved.saved_at);
  }
  const attemptId = str(source.id), classId = str(source.classroom_id), versionId = str(source.assessment_version_id);
  return { classId, assessmentId: assignmentId, attemptId, ownerId, title: str(source.assessment_title), code: optStr(source.assessment_code) ?? '', className,
    versionId, versionNumber: integer(source.assessment_version_number, 1), attemptNumber: integer(source.attempt_number, 1), questions, savedAnswers, savedRevision,
    savedAt, serverNow: iso(source.server_now), startedAt: iso(source.started_at), endsAt: optIso(source.effective_deadline),
    status: source.status === 'IN_PROGRESS' ? 'IN_PROGRESS' : 'SUBMITTED', receipt: source.receipt == null ? null : decodeReceipt(source.receipt, classId, assignmentId, source) };
}
function assignmentSummary(assignment: Row, own: Row, serverNow: string): AssessmentSummary {
  const policy = row(assignment.policy ?? {}), attempts = Array.isArray(own.items) ? own.items.map(row) : invalid();
  const active = attempts.find(attempt => attempt.status === 'IN_PROGRESS'), completed = attempts.find(attempt => attempt.status === 'PUBLISHED');
  const status = assignment.status === 'CLOSED' ? 'CLOSED' as const : assignment.status !== 'PUBLISHED' ? 'CLOSED' as const : (() => {
    const now = Date.parse(serverNow), opens = assignment.opens_at == null ? null : Date.parse(iso(assignment.opens_at)), due = assignment.due_at == null ? null : Date.parse(iso(assignment.due_at));
    return opens !== null && now < opens ? 'UPCOMING' as const : due !== null && now > due ? 'CLOSED' as const : 'OPEN' as const;
  })();
  const remaining = integer(own.attempts_remaining), unavailableReason = status === 'UPCOMING' ? 'Bài kiểm tra chưa mở theo thời gian máy chủ.' : status === 'CLOSED' ? 'Bài kiểm tra đã đóng theo thời gian máy chủ.' : !active && remaining === 0 ? 'Bạn đã sử dụng hết số lượt được giao.' : null;
  return { id: str(assignment.id), activityType: assignment.assessment_type === 'ASSIGNMENT' ? 'ASSIGNMENT' : 'ASSESSMENT', title: str(assignment.title), code: optStr(assignment.assessment_code) ?? '', versionNumber: integer(assignment.assessment_version_number, 1), questionCount: integer(assignment.question_count), totalPoints: number(assignment.total_points),
    opensAt: optIso(assignment.opens_at), closesAt: optIso(assignment.due_at), durationMinutes: assignment.time_limit_seconds == null ? null : Math.ceil(number(assignment.time_limit_seconds) / 60), resultsAt: optIso(policy.results_at),
    maxAttempts: integer(assignment.max_attempts, 1), gradingPolicy: policy.attempt_scoring === 'BEST' || policy.attempt_scoring === 'LATEST' || policy.attempt_scoring === 'AVERAGE' ? policy.attempt_scoring : null,
    status, usedAttempts: attempts.length, activeAttemptId: active ? str(active.id) : null, completedAttemptId: completed ? str(completed.id) : null,
    canStart: Boolean(active) || status === 'OPEN' && remaining > 0, unavailableReason };
}
function submissionState(value: unknown, classId: string, assignmentId: string, attemptId: string): AssessmentSubmission {
  const source = row(value);
  if (source.status === 'IN_PROGRESS') return invalid();
  const receipt = decodeReceipt(source, classId, assignmentId, { assessment_version_id: source.assessment_version_id ?? '', assessment_version_number: source.assessment_version_number ?? 1, id: source.id, classroom_id: classId });
  return { state: 'CONFIRMED', receipt: { ...receipt, attemptId, id: str(source.id) } };
}
function encodeQuestion(question: AssessmentQuestion) {
  let type: string, content: Row, answer_key: Row | null, rubric: Row | null;
  if (question.type === 'single_choice') { type = 'SINGLE_CHOICE'; content = { prompt: question.prompt, options: question.options.map(item => ({ id: item.id, text: item.text })), explanation: question.explanation }; answer_key = { value: question.key }; rubric = null; }
  else if (question.type === 'multiple_choice') { type = 'MULTIPLE_CHOICE'; content = { prompt: question.prompt, options: question.options.map(item => ({ id: item.id, text: item.text })), explanation: question.explanation }; answer_key = { selected_options: Array.isArray(question.key) ? question.key : [] }; rubric = null; }
  else if (question.type === 'true_false') { type = 'TRUE_FALSE'; content = { prompt: question.prompt, statements: question.statements.map(item => ({ id: item.id, text: item.text })), explanation: question.explanation }; answer_key = { value: question.key }; rubric = null; }
  else { type = 'SHORT_ESSAY'; content = { prompt: question.prompt, explanation: question.explanation }; answer_key = null; rubric = { text: question.rubric }; }
  return { id: question.id, type, content, answer_key, rubric, source_refs: (question.sourceRefs ?? []).map(reference => ({ document_id: reference.documentId, version_id: reference.versionId, index_ref: reference.indexRef })), max_score: String(question.points), difficulty: question.difficulty, ai_proposed: question.aiProposed === true };
}
function draftFromApi(value: unknown, classSummary: ClassSummary, actorId: string, actorName: string, canApprove: boolean, availableSources: AssessmentSource[]): AssessmentDraft {
  const assessment = row(value), current = assessment.current == null ? null : row(assessment.current);
  if (!current) return invalid();
  const policy = row(current.policy ?? {}), items = Array.isArray(current.items) ? current.items.map(row) : invalid();
  const questions = items.map(item => {
    const question = row(item.question);
    const parsed = questionFromRead(question, str(question.id));
    const reference = parsed.sourceRefs?.[0];
    const matched = reference && availableSources.find(source => source.documentVersionId === reference.versionId);
    return { ...parsed, ...(matched ? { source: { ...matched, locator: 'Nguồn tài liệu', accessible: true } } : {}), reviewed: item.reviewed === true };
  });
  const pending = assessment.status === 'PENDING_APPROVAL';
  return { classId: classSummary.id, assessmentId: str(assessment.id), revision: integer(current.revision, 1), versionNumber: integer(current.version, 1),
    settings: { title: str(assessment.title), code: optStr(policy.assessment_code) ?? '', opensAt: optIso(policy.opens_at) ?? '', closesAt: optIso(policy.closes_at) ?? '', durationMinutes: policy.duration_minutes == null ? null : integer(policy.duration_minutes), maxAttempts: policy.max_attempts == null ? null : integer(policy.max_attempts), gradingPolicy: policy.attempt_scoring === 'BEST' || policy.attempt_scoring === 'LATEST' || policy.attempt_scoring === 'AVERAGE' ? policy.attempt_scoring : null, resultsAt: optIso(policy.results_at) ?? '' },
    questions, status: pending ? 'PENDING_APPROVAL' : assessment.status === 'PUBLISHED' ? 'PUBLISHED' : 'DRAFT', authorName: assessment.creator_id === actorId ? actorName : 'Giáo viên lớp', rejectionReason: optStr(current.rejection_reason), availableSources, canApprove };
}
function generatedQuestion(value: unknown, input: Parameters<AssessmentPort['generateQuestions']>[0], selectedSource: AssessmentSource): AssessmentQuestion {
  const raw = row(value);
  const type = raw.type;
  if (type === 'SHORT_ESSAY' && !SHORT_ESSAY_GENERATION_ENABLED) return invalid();
  const question = questionFromRead({
    ...raw,
    id: crypto.randomUUID(),
    version: 1,
    status: 'DRAFT',
    max_score: raw.max_score ?? '1',
  });
  if (question.type !== input.type || question.difficulty !== input.difficulty) return invalid();
  if (!question.sourceRefs?.length || question.sourceRefs.some(reference =>
    reference.documentId !== selectedSource.documentId || reference.versionId !== selectedSource.documentVersionId
  )) return invalid();
  if (question.type === 'short_essay' && (raw.answer_key != null || !question.rubric.trim())) return invalid();
  return {
    ...question,
    source: { ...selectedSource, locator: '', accessible: true },
    reviewed: false,
    aiProposed: true,
  };
}
function makeReceipt(attempt: AssessmentAttempt, value: unknown): AssessmentReceipt {
  const source = row(value);
  return { id: str(source.id), classId: attempt.classId, assessmentId: attempt.assessmentId, attemptId: attempt.attemptId, versionId: attempt.versionId, versionNumber: attempt.versionNumber, reason: source.reason === 'TIMEOUT' || source.reason === 'MANUAL' ? source.reason : null, submittedAt: iso(source.submitted_at), savedAnswerCount: integer(source.saved_answer_count), totalQuestionCount: integer(source.total_question_count), savedRevision: integer(source.saved_revision), resultReleased: source.result_released === true };
}
function resultFromApi(value: unknown, attempt: AssessmentAttempt): AssessmentResult {
  const source = row(value), questions = Array.isArray(source.questions) ? source.questions.map(row) : invalid();
  const gradeHistory = Array.isArray(source.grade_history) ? source.grade_history.map((entry, index) => gradeHistoryItem(entry, index)) : [];
  const effective = source.effective_grade == null ? null : row(source.effective_grade);
  return { classId: attempt.classId, assessmentId: attempt.assessmentId, attemptId: attempt.attemptId, title: str(source.assessment_title), versionNumber: integer(source.assessment_version_number, attempt.versionNumber), released: source.released === true, receipt: makeReceipt(attempt, source.receipt),
    effectiveGrade: effective ? { version: integer(effective.version), score: num(effective.score), feedback: optStr(effective.feedback) ?? '', reason: optStr(effective.reason) ?? '', at: iso(effective.at), approvedBy: optStr(effective.approved_by) } : null,
    questions: questions.map(item => { const itemId = str(item.item_id), question = publicQuestion({ ...row(item.question), item_id: itemId }), answer = item.answer == null ? null : answerFromApi(question, { answer: item.answer }); return { question, answer, score: item.score == null ? 0 : num(item.score), maximum: num(item.max_score), feedback: optStr(item.feedback) ?? '', releasedSolution: optStr(item.released_solution) ?? '', source: null }; }),
    gradeHistory, appeal: (() => { const appeal = row(source.appeal); return { allowed: appeal.allowed === true, reason: optStr(appeal.reason), status: appeal.status === 'PENDING' || appeal.status === 'RESOLVED' ? appeal.status : 'NONE', submittedReason: optStr(appeal.submitted_reason) }; })(), pendingGradeProposal: source.pending_grade_proposal === true };
}
function gradeHistoryItem(value: unknown, index: number): AssessmentGradeHistory {
  const source = row(value);
  return { version: index + 1, score: num(source.new_score), feedback: '', reason: str(source.reason), at: iso(source.changed_at), approvedBy: null };
}
function publicQuestion(value: unknown): PublicAssessmentQuestion {
  const source = row(value);
  return attemptQuestion({ item_id: source.item_id ?? source.id, type: source.type, content: source.content, max_score: source.max_score });
}

export function createLiveAssessmentPort(session: LiveIdentitySession, loadCore: (routeId: string, params: RouteParams, signal?: AbortSignal) => Promise<WorkspaceData>): AssessmentPort {
  async function actor() {
    const current = session.currentUser() ?? await session.identity.restore();
    if (!current) throw new ApiError('UNAUTHENTICATED', 'Phiên đăng nhập đã hết hạn.', 401);
    return current;
  }
  async function classData(classId: string, role: 's' | 't', signal?: AbortSignal) {
    const value = await loadCore(role === 's' ? 's.overview' : 't.overview', { classId }, signal);
    if (value.kind !== 'ready' || !value.classSummary) return value;
    return value;
  }
  async function toDraft(value: unknown, classSummary: ClassSummary, current: { id: string; display_name?: string | null; email?: string | null }) {
    const availableSources = await session.authenticated(request => classroomAssessmentSources(request, classSummary.id));
    return draftFromApi(value, classSummary, current.id, current.display_name ?? current.email ?? 'Giáo viên', classSummary.teachingRole === 'PRIMARY', availableSources);
  }
  async function getAttempt(request: HttpRequest, attemptId: string, className: string, ownerId: string) {
    return decodeAttempt(await request('learningAttemptRead', { pathParams: { attemptId } }), className, ownerId);
  }
  async function assignments(request: HttpRequest, classId: string, signal?: AbortSignal) {
    const data = row(await request('learningAssignments', { pathParams: { classId }, signal }));
    if (!Array.isArray(data.items)) return invalid();
    return { items: data.items.map(row), serverNow: iso(data.server_now) };
  }
  async function attempts(request: HttpRequest, assignmentId: string, signal?: AbortSignal) {
    return row(await request('learningMineAttempts', { pathParams: { assignmentId }, signal }));
  }
  async function summaryFor(request: HttpRequest, assignment: Row, signal?: AbortSignal) {
    const own = await attempts(request, str(assignment.id), signal);
    return { summary: assignmentSummary(assignment, own, iso(own.server_now)), own };
  }
  async function loadStudentList(classId: string, signal?: AbortSignal, activityType: 'ASSESSMENT' | 'ASSIGNMENT' = 'ASSESSMENT'): Promise<AssessmentLoad> {
    const core = await classData(classId, 's', signal);
    if (core.kind !== 'ready' || !core.classSummary) return { kind: 'unavailable', message: core.kind === 'unavailable' ? core.message : 'Không thể xác minh lớp học.' };
    const classSummary = requiredClassSummary(core);
    const result = await session.authenticated(async request => {
      const page = await assignments(request, classId, signal);
      const allocated = page.items.filter(item => item.assessment_type === activityType);
      const summaries = await Promise.all(allocated.map(item => summaryFor(request, item, signal)));
      return { page, summaries };
    });
    return { kind: 'ready', classSummary, page: { type: 'list', classSummary, items: result.summaries.map(item => item.summary), serverNow: result.page.serverNow } };
  }
  async function loadStudentDetail(classId: string, assignmentId: string, signal?: AbortSignal): Promise<AssessmentLoad> {
    const core = await classData(classId, 's', signal);
    if (core.kind !== 'ready' || !core.classSummary) return { kind: 'unavailable', message: core.kind === 'unavailable' ? core.message : 'Không thể xác minh lớp học.' };
    const classSummary = requiredClassSummary(core);
    const value = await session.authenticated(async request => {
      const [assignment, own] = await Promise.all([
        request('learningAssignmentRead', { pathParams: { assignmentId }, signal }),
        attempts(request, assignmentId, signal),
      ]);
      const assignmentRow = row(assignment);
      if (assignmentRow.classroom_id !== classId || (assignmentRow.assessment_type !== 'ASSESSMENT' && assignmentRow.assessment_type !== 'ASSIGNMENT')) errorNotFound();
      return { summary: assignmentSummary(assignmentRow, own, iso(own.server_now)), serverNow: iso(own.server_now) };
    });
    return { kind: 'ready', classSummary, page: { type: 'detail', classSummary, assessment: value.summary, serverNow: value.serverNow } };
  }
  async function loadAttemptPage(classId: string, assignmentId: string, attemptId: string, signal?: AbortSignal): Promise<AssessmentAttempt> {
    const [core, current] = await Promise.all([classData(classId, 's', signal), actor()]);
    const classSummary = requiredClassSummary(core);
    return session.authenticated(async request => {
      const attempt = await getAttempt(request, attemptId, classSummary.name, current.id);
      if (attempt.classId !== classId || attempt.assessmentId !== assignmentId) errorNotFound();
      return attempt;
    });
  }
  async function loadGrading(attemptId: string, classId: string, signal?: AbortSignal): Promise<AssessmentGrading> {
    const [core, current] = await Promise.all([classData(classId, 't', signal), actor()]);
    const classSummary = requiredClassSummary(core);
    return session.authenticated(async request => {
      const source = row(await request('learningAttemptGrading', { pathParams: { attemptId }, signal }));
      if (source.classroom_id !== classId) errorNotFound();
      const questions = Array.isArray(source.items) ? source.items.map(row).map(item => {
        const q = questionFromRead(item.question, str(item.item_id));
        const answer = item.answer == null ? null : answerFromApi({ id: str(item.item_id), type: q.type, prompt: q.prompt, points: q.points, ...(q.type === 'single_choice' || q.type === 'multiple_choice' ? { options: q.options } : {}), ...(q.type === 'true_false' ? { statements: q.statements } : {}) } as PublicAssessmentQuestion, { answer: item.answer });
        const grade = item.grade == null ? null : row(item.grade);
        return { question: q, answer, score: grade == null ? null : num(grade.score), feedback: optStr(grade?.feedback) ?? '' };
      }) : invalid();
      const pending = source.pending_proposal == null ? null : row(source.pending_proposal);
      const effective = source.effective_grade == null ? null : row(source.effective_grade);
      return {
        classId, assessmentId: str(source.assignment_id), attemptId, studentName: 'Học sinh', title: str(source.assessment_title), versionNumber: integer(source.assessment_version_number, 1), questions,
        gradeVersion: integer(source.grade_version), effectiveGrade: effective ? { version: integer(effective.version), score: num(effective.score), feedback: optStr(effective.feedback) ?? '', reason: optStr(effective.reason) ?? '', at: iso(effective.at), approvedBy: optStr(effective.approved_by) } : null,
        pendingProposal: pending ? { id: str(pending.id), baseVersion: integer(pending.base_version), scores: row(pending.scores) as Record<string, number>, feedback: str(pending.feedback), reason: str(pending.reason), proposedBy: str(pending.proposed_by) } : null,
        canApprove: classSummary.teachingRole === 'PRIMARY',
      };
    });
  }

  const unavailable = async (): Promise<never> => { throw noData(); };
  return {
    async readOwnHistory(resultId) {
      const current = await actor();
      return session.authenticated(async request => {
        const attempt = await getAttempt(request, resultId, '', current.id);
        const value = await request('learningAttemptResult', { pathParams: { attemptId: resultId } });
        return resultFromApi(value, attempt);
      });
    },
    async load(routeId, params, _signal): Promise<AssessmentLoad> {
      const classId = params.classId, assessmentId = params.assessmentId, attemptId = params.attemptId;
      if (routeId === 's.assessments' && classId) return loadStudentList(classId, _signal);
      if (routeId === 's.assignments' && classId) return loadStudentList(classId, _signal, 'ASSIGNMENT');
      if (routeId === 's.assessment' && classId && assessmentId) return loadStudentDetail(classId, assessmentId, _signal);
      if (routeId === 's.examAttempt' && classId && assessmentId && attemptId) return { kind: 'ready', page: { type: 'attempt', attempt: await loadAttemptPage(classId, assessmentId, attemptId, _signal) } };
      if (routeId === 's.receipt' && classId && assessmentId && attemptId) {
        const attempt = await loadAttemptPage(classId, assessmentId, attemptId, _signal);
        if (!attempt.receipt) return { kind: 'unavailable', message: 'Chưa có biên nhận nộp bài được xác nhận.' };
        return { kind: 'ready', page: { type: 'receipt', receipt: attempt.receipt, title: attempt.title } };
      }
      if (routeId === 's.examResult' && classId && assessmentId && attemptId) {
        const attempt = await loadAttemptPage(classId, assessmentId, attemptId, _signal);
        return session.authenticated(async request => ({ kind: 'ready', page: { type: 'result', result: resultFromApi(await request('learningAttemptResult', { pathParams: { attemptId }, signal: _signal }), attempt) } }));
      }
      if ((routeId === 't.assessmentEditor' || routeId === 't.assessmentApproval') && classId && assessmentId) {
        const [core, current] = await Promise.all([classData(classId, 't', _signal), actor()]);
        if (core.kind !== 'ready' || !core.classSummary) return { kind: 'unavailable', message: core.kind === 'unavailable' ? core.message : 'Không thể xác minh lớp học.' };
        const classSummary = requiredClassSummary(core);
        const assessment = await session.authenticated(request => request('learningAssessmentRead', { pathParams: { assessmentId }, signal: _signal }));
        const draft = await toDraft(assessment, classSummary, current);
        return { kind: 'ready', page: { type: routeId === 't.assessmentApproval' ? 'approval' : 'editor', classSummary, draft } };
      }
      if (routeId === 't.examGrading' && classId && assessmentId && attemptId) return { kind: 'ready', page: { type: 'grading', grading: await loadGrading(attemptId, classId, _signal) } };
      return { kind: 'unavailable', message: 'Learning chưa có hợp đồng live cho luồng được yêu cầu.' };
    },
    async listQuestionBank(classId, signal) {
      return session.authenticated(async request => {
        const data = await request('learningQuestionList', { pathParams: { classId }, signal });
        return rows(data).map(item => questionFromRead(item));
      });
    },
    async readQuestionVersions(classId, questionId, signal) {
      return session.authenticated(async request => {
        const data = await request('learningQuestionVersions', { pathParams: { questionId }, signal });
        return rows(data).map(item => {
          if (item.classroom_id !== classId) errorNotFound();
          return questionFromRead(item);
        });
      });
    },
    async listCalendarEvents() { throw noData(); },
    async listTeacherActivities(classId) {
      return session.authenticated(async request => {
        const [assessmentData, assignmentData] = await Promise.all([
          request('learningAssessmentList', { pathParams: { classId } }), request('learningAssignments', { pathParams: { classId } }),
        ]);
        const result: TeacherActivityItem[] = [];
        for (const assessment of rows(assessmentData)) {
          const route = assessment.status === 'PENDING_APPROVAL' ? 't.assessmentApproval' : 't.assessmentEditor';
          result.push({ id: str(assessment.id), classId, resourceId: str(assessment.id), title: str(assessment.title), type: 'ASSESSMENT', topic: '', status: statusLabel(assessment.status), dueOrTimeLabel: optIso(row(assessment.policy ?? {}).closes_at) ?? 'Chưa đặt thời hạn', editHref: routeHref(route, { classId, assessmentId: str(assessment.id) }) ?? undefined });
        }
        for (const assignment of rows(assignmentData)) {
          let submissions: Row[] = [];
          try { submissions = rows(await request('learningAssignmentSubmissions', { pathParams: { assignmentId: str(assignment.id) } })); }
          catch (error) { if (!(error instanceof ApiError) || ![403, 404].includes(error.status)) throw error; }
          const pending = submissions.find(item => item.status !== 'PUBLISHED');
          result.push({ id: str(assignment.id), classId, resourceId: str(assignment.id), title: str(assignment.title), type: 'ASSIGNMENT', topic: '', status: statusLabel(assignment.status), dueOrTimeLabel: optIso(assignment.due_at) ?? 'Chưa đặt hạn nộp',
            ...(submissions.length ? { pendingGradingCount: submissions.filter(item => item.status === 'SUBMITTED' || item.status === 'GRADING').length } : {}),
            ...(pending ? { submissionsHref: routeHref('t.examGrading', { classId, assessmentId: str(assignment.id), attemptId: str(pending.id) }) ?? undefined } : {}) });
        }
        return result;
      });
    },
    async createDraft(classId, title) {
      const bodyTitle = title?.trim();
      if (!bodyTitle) throw new ApiError('VALIDATION_ERROR', 'Nhập tên bài kiểm tra trước khi tạo bản nháp.', 422);
      const created = row(await session.authenticated(request => request('learningAssessmentDraftCreate', { pathParams: { classId }, body: { title: bodyTitle } }), true));
      const id = str(created.id);
      return { assessmentId: id, href: routeHref('t.assessmentEditor', { classId, assessmentId: id }) ?? `/teacher/classes/${classId}/assessments/${id}/edit` };
    },
    async saveDraft(input) {
      const settings = input.settings;
      const questions = input.questions.map(encodeQuestion);
      const result = await session.authenticated(request => request('learningAssessmentDraftSave', { pathParams: { assessmentId: input.assessmentId }, body: { expected_revision: input.expectedRevision, settings: { title: settings.title, code: settings.code, opens_at: settings.opensAt || null, closes_at: settings.closesAt || null, results_at: settings.resultsAt || null, duration_minutes: settings.durationMinutes, max_attempts: settings.maxAttempts, grading_policy: settings.gradingPolicy, shuffle_questions: false, shuffle_options: false }, questions } }), true);
      const [core, current] = await Promise.all([classData(input.classId, 't'), actor()]);
      const classSummary = requiredClassSummary(core);
      return toDraft(result, classSummary, current);
    },
    async reviewQuestion(input) {
      const assessment = await session.authenticated(request => request('learningAssessmentQuestionReview', { pathParams: { assessmentId: input.assessmentId, questionId: input.questionId }, body: { expected_revision: input.expectedRevision } }), true);
      const [core, current] = await Promise.all([classData(input.classId, 't'), actor()]);
      const classSummary = requiredClassSummary(core);
      return toDraft(assessment, classSummary, current);
    },
    async propose(input) {
      const assessment = await session.authenticated(request => request('learningAssessmentSubmitReview', { pathParams: { assessmentId: input.assessmentId }, body: { expected_revision: input.expectedRevision } }), true);
      const [core, current] = await Promise.all([classData(input.classId, 't'), actor()]);
      const classSummary = requiredClassSummary(core);
      return toDraft(assessment, classSummary, current);
    },
    async decide(input) {
      const assessment = await session.authenticated(request => request('learningAssessmentReview', { pathParams: { assessmentId: input.assessmentId }, body: { expected_revision: input.expectedRevision, decision: input.decision, reason: input.reason } }), true);
      const [core, current] = await Promise.all([classData(input.classId, 't'), actor()]);
      const classSummary = requiredClassSummary(core);
      return toDraft(assessment, classSummary, current);
    },
    async newVersion(input) {
      const assessment = await session.authenticated(request => request('learningAssessmentNewVersion', { pathParams: { assessmentId: input.assessmentId } }), true);
      const [core, current] = await Promise.all([classData(input.classId, 't'), actor()]);
      const classSummary = requiredClassSummary(core);
      return toDraft(assessment, classSummary, current);
    },
    async generateQuestions(input) {
      if (input.type === 'short_essay' && !SHORT_ESSAY_GENERATION_ENABLED) {
        throw new ApiError('SHORT_ESSAY_GENERATION_DISABLED', 'Tạo câu tự luận bằng AI đang tạm tắt chờ phê duyệt hợp đồng.', 503);
      }
      if (!uuid(input.idempotencyKey) || !Number.isSafeInteger(input.count) || input.count < 1 || input.count > 50 || input.instructions.trim().length < 1 || input.instructions.length > 200) {
        throw new ApiError('VALIDATION_ERROR', 'Nhập chủ đề ngắn và thử lại.', 422);
      }
      if (!uuid(input.documentVersionId)) return invalid();
      const questionType = {
        single_choice: 'SINGLE_CHOICE',
        multiple_choice: 'MULTIPLE_CHOICE',
        true_false: 'TRUE_FALSE',
        short_essay: 'SHORT_ESSAY',
      }[input.type];
      const body = {
        question_count: input.count,
        question_types: [questionType],
        difficulty: input.difficulty,
        topic: input.instructions.trim(),
        document_version_ids: [input.documentVersionId],
      };
      return session.authenticated(async request => {
        const selectedSource = (await classroomAssessmentSources(request, input.classId)).find(source =>
          source.documentId === input.documentId && source.documentVersionId === input.documentVersionId && source.version === input.version
        );
        if (!selectedSource) throw new ApiError('DOCUMENT_SOURCE_UNAVAILABLE', 'Tài liệu hoặc phiên bản không còn sẵn sàng trong lớp.', 409);
        let accepted: Row | null = null;
        for (let sendAttempt = 0; sendAttempt < 2 && accepted === null; sendAttempt += 1) {
          try {
            accepted = row(await request('learningQuestionGenerationCreate', {
              pathParams: { classId: input.classId },
              body,
              headers: { 'Idempotency-Key': input.idempotencyKey },
              timeoutMs: 15_000,
            }));
          } catch (error) {
            if (error instanceof ApiError && ['AI_UNAVAILABLE', 'DOCUMENT_SOURCE_VALIDATION_UNAVAILABLE', 'SHORT_ESSAY_GENERATION_DISABLED'].includes(error.code)) {
              throw new ApiError(error.code, error.message, error.status, 'rejected', error.correlationId);
            }
            if (!(error instanceof ApiError) || error.outcome !== 'unknown' || sendAttempt === 1) throw error;
          }
        }
        if (!accepted) throw new ApiError('CONNECTION_ERROR', 'Chưa xác định được trạng thái gửi yêu cầu.', 0, 'unknown');
        const jobId = str(accepted.id);
        if (!uuid(jobId)) return invalid();
        for (let poll = 0; poll < 120; poll += 1) {
          try {
            const job = row(await request('learningAiJobRead', {
              pathParams: { jobId },
              timeoutMs: 10_000,
            }));
            if (job.status === 'FAILED') {
              throw new ApiError(str(job.error_code ?? 'AI_JOB_FAILED'), 'Chưa thể tạo câu hỏi từ nguồn đã chọn.', 422);
            }
            if (job.status === 'SUCCEEDED') {
              try {
                const result = row(job.result);
                if (result.review_required !== true || !Array.isArray(result.questions) || result.questions.length !== input.count) return invalid();
                return result.questions.map(value => generatedQuestion(value, input, selectedSource));
              } catch {
                throw new ApiError('GENERATION_RESULT_UNVERIFIED', 'Job đã hoàn tất nhưng kết quả chưa vượt qua kiểm tra hợp đồng; giữ nguyên khóa đối soát.', 0, 'unknown');
              }
            }
          } catch (error) {
            if (error instanceof ApiError && error.code === 'AI_JOB_FAILED') throw error;
            throw new ApiError('AI_JOB_STATUS_UNKNOWN', 'Yêu cầu có thể đang chạy. Hãy thử lại với cùng thao tác.', 0, 'unknown');
          }
          await new Promise(resolve => setTimeout(resolve, 1000));
        }
        throw new ApiError('AI_JOB_STATUS_UNKNOWN', 'Yêu cầu vẫn đang chạy; hãy thử kiểm tra lại bằng cùng thao tác.', 0, 'unknown');
      });
    },
    async start(input) {
      return session.authenticated(async request => {
        const own = row(await request('learningMineAttempts', { pathParams: { assignmentId: input.assessmentId } }));
        const attempts = Array.isArray(own.items) ? own.items.map(row) : invalid();
        const active = attempts.find(item => item.status === 'IN_PROGRESS');
        const attemptId = active ? str(active.id) : str(row(await request('learningOfficialAttemptStart', { pathParams: { assignmentId: input.assessmentId }, headers: { 'Idempotency-Key': crypto.randomUUID() } })).id);
        return { attemptId, href: assessmentAttemptHref({ classId: input.classId, assessmentId: input.assessmentId, attemptId }) };
      }, true);
    },
    async saveAnswers(input) {
      return session.authenticated(async request => {
        const attempt = row(await request('learningAttemptRead', { pathParams: { attemptId: input.attemptId } }));
        if (attempt.classroom_id !== input.classId || attempt.assignment_id !== input.assessmentId || attempt.status !== 'IN_PROGRESS') errorNotFound();
        const current = row(attempt.answers ?? {});
        const publicItems = Array.isArray(attempt.items) ? attempt.items.map(attemptQuestion) : invalid();
        const byId = new Map(publicItems.map(question => [question.id, question]));
        for (const [itemId, answer] of Object.entries(input.answers)) {
          const question = byId.get(itemId); if (!question) return invalid();
          const stored = current[itemId] == null ? {} : row(current[itemId]);
          const previous = stored.answer == null ? undefined : answerFromApi(question, stored);
          if (JSON.stringify(previous) === JSON.stringify(answer)) continue;
          await request('learningAnswerSave', { pathParams: { attemptId: input.attemptId, itemId }, body: { answer: answerToApi(question, answer), revision: integer(stored.revision) } });
        }
        const updated = await getAttempt(request, input.attemptId, '', (await actor()).id);
        return updated;
      }, true);
    },
    async submit(input) {
      try {
        const response = await session.authenticated(async request => {
          await request('learningAttemptSubmit', { pathParams: { attemptId: input.attemptId } });
          return row(await request('learningAttemptRead', { pathParams: { attemptId: input.attemptId } }));
        }, true);
        if (response.status === 'IN_PROGRESS') return { state: 'UNKNOWN', operationId: input.operationId };
        const attempt = await loadAttemptPage(input.classId, input.assessmentId, input.attemptId);
        return { state: 'CONFIRMED', receipt: makeReceipt(attempt, response.receipt) };
      } catch (error) {
        if (error instanceof ApiError && error.outcome === 'unknown') return { state: 'UNKNOWN', operationId: input.operationId };
        throw error;
      }
    },
    async reconcileSubmission(input) {
      const attempt = await loadAttemptPage(input.classId, input.assessmentId, input.attemptId);
      return attempt.status === 'IN_PROGRESS' ? { state: 'IN_PROGRESS', attempt } : { state: 'CONFIRMED', receipt: attempt.receipt ?? invalid() };
    },
    async appeal() { throw noData(); },
    async proposeGrade(input) {
      const before = await session.authenticated(request => request('learningAttemptGrading', { pathParams: { attemptId: input.attemptId } }));
      const source = row(before), items = Array.isArray(source.items) ? source.items.map(row) : invalid();
      const allowed = new Set(items.filter(item => item.type === 'SHORT_ESSAY').map(item => str(item.item_id)));
      const grades = Object.fromEntries(Object.entries(input.scores).filter(([itemId]) => allowed.has(itemId)).map(([itemId, value]) => [itemId, value]));
      if (!Object.keys(grades).length) throw new ApiError('VALIDATION_ERROR', 'Lượt này không có câu tự luận cần chấm thủ công.', 422);
      await session.authenticated(request => request('learningAttemptGrade', { pathParams: { attemptId: input.attemptId }, body: { grades, reason: input.reason, feedback: input.feedback, expected_grade_version: input.expectedGradeVersion } }), true);
      return loadGrading(input.attemptId, input.classId);
    },
    async approveGrade(input) {
      await session.authenticated(request => request('learningResultPublish', { pathParams: { attemptId: input.attemptId } }), true);
      return loadGrading(input.attemptId, input.classId);
    },
    async listSubmittedAttempts(classId) {
      return session.authenticated(async request => {
        const assignments = await thisAssignments(request, classId);
        const result = [];
        for (const assignment of assignments.filter(item => item.assessment_type === 'ASSESSMENT' || item.assessment_type === 'ASSIGNMENT')) {
          const submissions = rows(await request('learningAssignmentSubmissions', { pathParams: { assignmentId: str(assignment.id) } }));
          for (const submission of submissions) result.push({ classId, assessmentId: str(assignment.id), attemptId: str(submission.id), title: str(assignment.title), studentName: 'Học sinh', submittedAt: iso(submission.submitted_at), released: submission.published === true, effectiveScore: submission.score_10 == null ? null : number(submission.score_10), status: str(submission.status) as 'SUBMITTED'|'GRADING'|'GRADED'|'PUBLISHED', attemptNumber: integer(submission.attempt_number, 1), late: submission.late === true, activityType: assignment.assessment_type === 'ASSIGNMENT' ? 'ASSIGNMENT' as const : 'ASSESSMENT' as const, href: routeHref('t.examGrading', { classId, assessmentId: str(assignment.id), attemptId: str(submission.id) }) ?? `/teacher/classes/${classId}/assessments/${assignment.id}/attempts/${submission.id}/grade` });
        }
        return result;
      });
    },
    async listGrading(classId) { throw noData(); },
    async getCorrectionTarget() { throw noData(); },
    async applyGradeCorrection() { throw noData(); },
  };
}

async function awaitClassSummary(loadCore: (routeId: string, params: RouteParams, signal?: AbortSignal) => Promise<WorkspaceData>, classId: string, role: 's' | 't', signal?: AbortSignal) {
  const data = await loadCore(role === 's' ? 's.overview' : 't.overview', { classId }, signal);
  return data.kind === 'ready' && data.classSummary ? data.classSummary : null;
}
