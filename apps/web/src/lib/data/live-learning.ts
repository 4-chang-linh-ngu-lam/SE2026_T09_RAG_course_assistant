import { routeHref } from '@/config/routes';
import { ApiError } from '../api/errors';
import type { HttpRequest } from '../api/http';
import type { PracticeAnswer, PracticeHistoryItem, PracticeQuestion, PracticeQuestionFeedback, PracticeResultDetail, RouteParams, WorkspaceData } from '../domain';
import type { DataAdapter } from './port';
import type { LiveIdentitySession } from './live-identity';

type Row = Record<string, unknown>;
function invalid(): never { throw new ApiError('CONTRACT_MISMATCH', 'Dữ liệu luyện tập từ máy chủ chưa đúng hợp đồng.', 502); }
function record(value: unknown): Row { return typeof value === 'object' && value !== null && !Array.isArray(value) ? value as Row : invalid(); }
function string(value: unknown): string { return typeof value === 'string' ? value : invalid(); }
function optionalString(value: unknown): string | undefined { return value == null ? undefined : string(value); }
function date(value: unknown): string { const parsed = new Date(string(value)); return Number.isFinite(parsed.getTime()) ? parsed.toISOString() : invalid(); }
function items(value: unknown): Row[] { const page = record(value); return Array.isArray(page.items) ? page.items.map(record) : invalid(); }
function count(value: unknown): number { return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : invalid(); }
function options(value: unknown): { id: string; label: string; text: string }[] {
  if (!Array.isArray(value)) return invalid();
  return value.map((raw, index) => { const option = record(raw); return { id: string(option.id), label: optionalString(option.label) ?? String.fromCharCode(65 + index), text: string(option.text) }; });
}
function practiceQuestion(id: string, typeValue: unknown, contentValue: unknown, pointsValue?: unknown): PracticeQuestion {
  const content = record(contentValue), prompt = string(content.prompt), topic = optionalString(content.topic);
  const points = pointsValue == null ? undefined : Number(pointsValue);
  if (points !== undefined && !Number.isFinite(points)) return invalid();
  const base = { id, prompt, ...(points !== undefined ? { points } : {}), ...(topic ? { topic } : {}) };
  if (typeValue === 'SINGLE_CHOICE') return { ...base, type: 'single_choice', options: options(content.options) };
  if (typeValue === 'MULTIPLE_CHOICE') return { ...base, type: 'multiple_choice', options: options(content.options) };
  if (typeValue === 'TRUE_FALSE') {
    if (!Array.isArray(content.statements)) return invalid();
    return { ...base, type: 'true_false', statements: content.statements.map((raw, index) => { const statement = record(raw); return { id: string(statement.id), label: optionalString(statement.label) ?? String.fromCharCode(97 + index), text: string(statement.text) }; }) };
  }
  return invalid();
}
function apiAnswer(question: PracticeQuestion, answer: PracticeAnswer): Record<string, unknown> {
  if (question.type === 'single_choice' && answer.singleChoiceValue) return { value: answer.singleChoiceValue };
  if (question.type === 'multiple_choice' && answer.multipleChoiceValues) return { selected_options: answer.multipleChoiceValues };
  if (question.type === 'true_false' && answer.trueFalseValues) return { value: answer.trueFalseValues };
  return invalid();
}
function fromApiAnswer(question: PracticeQuestion, value: unknown): PracticeAnswer {
  const answer = record(value), raw = record(answer.answer);
  if (question.type === 'single_choice') return { questionId: question.id, singleChoiceValue: string(raw.value) };
  if (question.type === 'multiple_choice') return { questionId: question.id, multipleChoiceValues: Array.isArray(raw.selected_options) ? raw.selected_options.map(string) : invalid() };
  if (question.type === 'true_false') return { questionId: question.id, trueFalseValues: record(raw.value) as Record<string, boolean> };
  return invalid();
}
function feedback(questionId: string, value: unknown): PracticeQuestionFeedback | undefined {
  if (value == null) return undefined;
  const source = record(value);
  if (typeof source.correct !== 'boolean') return invalid();
  return { questionId, isCorrect: source.correct, feedbackTitle: source.correct ? 'Đúng rồi!' : 'Hãy xem lại lời giải', explanation: optionalString(source.explanation) ?? 'Chưa có giải thích cho câu hỏi này.' };
}
function answerText(question: PracticeQuestion, answer: Row | undefined): string {
  if (!answer) return '';
  const value = answer.selected_options ?? answer.value;
  if (question.type === 'single_choice') return question.options.find(option => option.id === value)?.text ?? '';
  if (question.type === 'multiple_choice') {
    if (!Array.isArray(value)) return '';
    return value.map(id => question.options.find(option => option.id === id)?.text ?? '').filter(Boolean).join(', ');
  }
  if (question.type === 'true_false' && typeof value === 'object' && value !== null && !Array.isArray(value)) {
    return question.statements.map(statement => `${statement.text}: ${(value as Record<string, unknown>)[statement.id] === true ? 'Đúng' : 'Sai'}`).join('; ');
  }
  return '';
}
function score(correct: number, total: number) { return { correct, total, percentage: total ? Math.round(correct * 100 / total) : 0 }; }
function resultHref(classId: string, practiceId: string, attemptId: string) {
  return routeHref('s.practiceResult', { classId, practiceId, attemptId }) ?? `/student/classes/${classId}/practice/${practiceId}/results/${attemptId}`;
}
function attemptHref(classId: string, practiceId: string, attemptId: string) {
  return routeHref('s.practiceAttempt', { classId, practiceId, attemptId }) ?? `/student/classes/${classId}/practice/${practiceId}/attempts/${attemptId}`;
}

export function createLiveLearning(session: LiveIdentitySession, loadCore: (routeId: string, params: RouteParams, signal?: AbortSignal) => Promise<WorkspaceData>): DataAdapter['learning'] & { loadWorkspace(routeId: string, params: RouteParams, signal?: AbortSignal): Promise<WorkspaceData> } {
  async function actor() {
    const user = session.currentUser() ?? await session.identity.restore();
    if (!user) throw new ApiError('UNAUTHENTICATED', 'Phiên đăng nhập đã hết hạn.', 401);
    return user;
  }
  async function history(request: HttpRequest, classId: string, signal?: AbortSignal): Promise<Row[]> {
    return items(await request('learningPracticeHistory', { pathParams: { classId }, signal }));
  }
  async function attemptData(request: HttpRequest, attemptId: string, signal?: AbortSignal) {
    const [attemptValue, feedbackValue] = await Promise.all([
      request('learningAttemptRead', { pathParams: { attemptId }, signal }),
      request('learningPracticeFeedback', { pathParams: { attemptId }, signal }),
    ]);
    const attempt = record(attemptValue), feedbackPage = record(feedbackValue);
    if (!Array.isArray(attempt.items) || !Array.isArray(feedbackPage.items)) return invalid();
    const questions = attempt.items.map((raw: unknown) => { const item = record(raw); return practiceQuestion(string(item.item_id), item.type, item.content, item.max_score); });
    const answerRows = record(attempt.answers);
    const savedAnswers: Record<string, PracticeAnswer> = {};
    const checkedFeedbacks: Record<string, PracticeQuestionFeedback> = {};
    let lastSavedAt = date(attempt.started_at);
    for (const question of questions) {
      const saved = answerRows[question.id];
      if (saved) {
        savedAnswers[question.id] = fromApiAnswer(question, saved);
        const savedAt = date(record(saved).saved_at);
        if (savedAt > lastSavedAt) lastSavedAt = savedAt;
      }
    }
    for (const raw of feedbackPage.items) {
      const row = record(raw), questionId = string(row.item_id), decoded = feedback(questionId, row.feedback);
      if (decoded) checkedFeedbacks[questionId] = decoded;
    }
    return { attempt, feedbackPage, questions, savedAnswers, checkedFeedbacks, lastSavedAt };
  }
  async function findQuestion(request: HttpRequest, classId: string, questionId: string) {
    const questionRows = items(await request('learningPracticeQuestions', { pathParams: { classId } }));
    const selected = questionRows.find(row => row.id === questionId);
    if (!selected) throw new ApiError('NOT_FOUND', 'Câu hỏi luyện tập không còn khả dụng.', 404);
    return { row: selected, question: practiceQuestion(string(selected.id), selected.type, selected.content, selected.max_score) };
  }
  async function ownHistory(request: HttpRequest, classId: string) {
    return history(request, classId);
  }

  const startPracticeAttempt: DataAdapter['learning']['startPracticeAttempt'] = async input => session.authenticated(async request => {
    const rows = await history(request, input.classId);
    if (input.intent !== 'retry') {
      const current = rows.find(row => Array.isArray(row.question_ids) && row.question_ids.includes(input.practiceId) && row.status === 'IN_PROGRESS');
      if (current) return { attemptId: string(current.attempt_id), href: attemptHref(input.classId, input.practiceId, string(current.attempt_id)) };
      if (input.intent === 'resume') throw new ApiError('NOT_FOUND', 'Không còn lượt luyện tập đang làm để tiếp tục.', 404);
    }
    const { question } = await findQuestion(request, input.classId, input.practiceId);
    const created = record(await request('learningPracticeStart', {
      pathParams: { classId: input.classId },
      body: { title: question.prompt.slice(0, 300) || 'Luyện tập', type: 'PRACTICE', policy: { answer_visibility: 'AFTER_ANSWER', ai_policy: 'DISABLED' }, item_ids: [input.practiceId] },
      headers: { 'Idempotency-Key': crypto.randomUUID() },
    }));
    const attemptId = string(created.attempt_id);
    return { attemptId, href: attemptHref(input.classId, input.practiceId, attemptId) };
  }, true);

  const checkPracticeAnswer: DataAdapter['learning']['checkPracticeAnswer'] = async input => session.authenticated(async request => {
    const state = await attemptData(request, input.attemptId);
    const question = state.questions.find(item => item.id === input.questionId);
    if (!question) throw new ApiError('NOT_FOUND', 'Không tìm thấy câu hỏi trong lượt này.', 404);
    const current = record(record(state.attempt.answers)[input.questionId] ?? {});
    const saved = record(await request('learningAnswerSave', { pathParams: { attemptId: input.attemptId, itemId: input.questionId }, body: { answer: apiAnswer(question, input.answer), revision: current.revision == null ? 0 : count(current.revision) } }));
    const decoded = feedback(input.questionId, saved.feedback);
    if (!decoded) throw new ApiError('CONTRACT_MISMATCH', 'Máy chủ chưa trả phản hồi luyện tập.', 502);
    return decoded;
  }, true);

  const savePracticeDraft: DataAdapter['learning']['savePracticeDraft'] = async input => session.authenticated(async request => {
    const state = await attemptData(request, input.attemptId);
    let savedAt = state.lastSavedAt;
    for (const [questionId, answer] of Object.entries(input.answers)) {
      const question = state.questions.find(item => item.id === questionId);
      if (!question) throw new ApiError('NOT_FOUND', 'Bài làm có câu hỏi không thuộc lượt luyện tập.', 404);
      const previous = state.savedAnswers[questionId];
      if (JSON.stringify(previous) === JSON.stringify(answer)) continue;
      const current = record(record(state.attempt.answers)[questionId] ?? {});
      const ack = record(await request('learningAnswerSave', { pathParams: { attemptId: input.attemptId, itemId: questionId }, body: { answer: apiAnswer(question, answer), revision: current.revision == null ? 0 : count(current.revision) } }));
      savedAt = date(ack.saved_at);
    }
    return { savedAt };
  }, true);

  const finishPracticeAttempt: DataAdapter['learning']['finishPracticeAttempt'] = async input => session.authenticated(async request => {
    await request('learningAttemptSubmit', { pathParams: { attemptId: input.attemptId } });
    return { resultHref: resultHref(input.classId, input.practiceId, input.attemptId), attemptId: input.attemptId };
  }, true);

  const unavailable = async (): Promise<never> => { throw new ApiError('UNAVAILABLE', 'API tạo và duyệt nội dung luyện tập của giảng viên chưa được triển khai.', 503); };
  const learning: DataAdapter['learning'] = {
    startPracticeAttempt, checkPracticeAnswer, savePracticeDraft, finishPracticeAttempt,
    createPracticeDraft: unavailable, savePracticeEditorDraft: unavailable, publishPractice: unavailable, reviewEditorQuestion: unavailable,
  };

  return {
    ...learning,
    async loadWorkspace(routeId: string, params: RouteParams, signal?: AbortSignal): Promise<WorkspaceData> {
      if (routeId === 's.practice') {
        const classId = params.classId;
        if (!classId) return { kind: 'unavailable', message: 'Thiếu mã lớp trong đường dẫn.' };
        const [classData, questionRows, attempts] = await Promise.all([
          loadCore('s.overview', { classId }, signal),
          session.authenticated(async request => items(await request('learningPracticeQuestions', { pathParams: { classId }, signal }))),
          session.authenticated(request => ownHistory(request, classId)),
        ]);
        if (classData.kind !== 'ready' || !classData.classSummary) return classData;
        const user = await actor();
        const histories = new Map<string, Row[]>();
        for (const attempt of attempts) for (const questionId of Array.isArray(attempt.question_ids) ? attempt.question_ids.map(string) : []) histories.set(questionId, [...(histories.get(questionId) ?? []), attempt]);
        const activities = questionRows.map(raw => {
          const source = record(raw), question = practiceQuestion(string(source.id), source.type, source.content, source.max_score);
          const rows = histories.get(question.id) ?? [];
          const active = rows.find(item => item.status === 'IN_PROGRESS');
          const completed = rows.filter(item => item.status !== 'IN_PROGRESS');
          const latest = completed[0];
          const correct = latest ? count(latest.correct_count) : 0;
          const total = latest ? count(latest.question_count) : 0;
          return { id: question.id, classId, title: question.prompt, topic: question.topic ?? 'Chưa gắn chuyên đề', questionCount: 1, status: active ? 'IN_PROGRESS' as const : latest ? 'COMPLETED' as const : 'NOT_STARTED' as const,
            publishedVersionId: string(source.version_id), publishedVersionNumber: count(source.version), ...(latest ? { lastCompletedAt: date(latest.completed_at), lastScore: { correct, total, percentage: total ? Math.round(correct * 100 / total) : 0 }, latestResultAttemptId: string(latest.attempt_id) } : {}),
            ...(active ? { activeAttemptId: string(active.attempt_id) } : {}), totalAttempts: rows.length, history: completed.map(item => ({ attemptId: string(item.attempt_id), practiceId: question.id, practiceTitle: question.prompt, attemptNumber: count(item.attempt_number), completedAt: date(item.completed_at), score: score(count(item.correct_count), count(item.question_count)), durationMinutes: Math.max(0, Math.round((Date.parse(date(item.completed_at)) - Date.parse(date(item.started_at))) / 60_000)), resultHref: resultHref(classId, question.id, string(item.attempt_id)) } as PracticeHistoryItem)) };
        });
        const historyItems = activities.flatMap(activity => activity.history ?? []);
        return { kind: 'ready', classSummary: classData.classSummary, practiceList: { classId, className: classData.classSummary.name, classSummary: classData.classSummary, activities, history: historyItems, completedHistoryCount: historyItems.length }, pendingCapabilities: user.roles.includes('STUDENT') ? [] : ['Practice authoring'] };
      }
      if (routeId === 's.practiceAttempt') {
        const attemptId = params.attemptId, classId = params.classId, practiceId = params.practiceId;
        if (!attemptId || !classId || !practiceId) return { kind: 'unavailable', message: 'Thiếu mã lượt luyện tập trong đường dẫn.' };
        const [classData, state] = await Promise.all([
          loadCore('s.overview', { classId }, signal),
          session.authenticated(request => attemptData(request, attemptId, signal)),
        ]);
        if (classData.kind !== 'ready' || !classData.classSummary) return classData;
        const feedbackPage = record(state.feedbackPage);
        const attempt = state.attempt;
        return { kind: 'ready', classSummary: classData.classSummary, practiceAttempt: {
          attemptId, practiceId, classId, ownerUserId: (await actor()).id,
          publishedVersionId: string(attempt.assessment_version_id), publishedVersionNumber: count(attempt.assessment_version_number),
          className: classData.classSummary.name, title: string(attempt.assessment_title), topic: state.questions[0]?.topic ?? 'Chưa gắn chuyên đề',
          primaryTeacherName: classData.classSummary.teacherName ?? 'Giáo viên lớp', questions: state.questions,
          savedAnswers: state.savedAnswers, checkedFeedbacks: state.checkedFeedbacks, lastSavedAt: state.lastSavedAt,
          startedAt: date(attempt.started_at), currentQuestionIndex: 0, isCompleted: attempt.status !== 'IN_PROGRESS',
          ...(attempt.submitted_at ? { completedAt: date(attempt.submitted_at) } : {}),
        }, pendingCapabilities: [] };
      }
      if (routeId === 's.practiceResult') {
        const attemptId = params.attemptId, classId = params.classId, practiceId = params.practiceId;
        if (!attemptId || !classId || !practiceId) return { kind: 'unavailable', message: 'Thiếu mã kết quả luyện tập trong đường dẫn.' };
        const [classData, feedbackData, historyRows] = await Promise.all([
          loadCore('s.overview', { classId }, signal),
          session.authenticated(request => request('learningPracticeFeedback', { pathParams: { attemptId }, signal })),
          session.authenticated(request => history(request, classId, signal)),
        ]);
        if (classData.kind !== 'ready' || !classData.classSummary) return classData;
        const feedback = record(feedbackData), values = Array.isArray(feedback.items) ? feedback.items.map(record) : invalid();
        const ownAttempt = historyRows.find(item => item.attempt_id === attemptId);
        if (!ownAttempt || ownAttempt.status === 'IN_PROGRESS') return { kind: 'unavailable', message: 'Kết quả sẽ hiển thị sau khi nộp lượt luyện tập.' };
        const resultQuestions = values.map((item, index) => {
          const question = practiceQuestion(string(item.item_id), item.type, item.content, item.max_score);
          const answer = item.answer == null ? undefined : fromApiAnswer(question, { answer: item.answer });
          const check = item.feedback == null ? undefined : record(item.feedback);
          const correctAnswer = item.correct_answer == null ? undefined : record(item.correct_answer);
          const studentText = answer ? answerText(question, apiAnswer(question, answer)) : '';
          const correctText = answerText(question, correctAnswer);
          return { id: question.id, questionNumber: index + 1, prompt: question.prompt, type: question.type, studentAnswerText: studentText, correctAnswerText: correctText, isCorrect: check?.correct === true, explanation: check?.explanation == null ? '' : string(check.explanation) };
        });
        const total = count(ownAttempt.question_count), correct = count(ownAttempt.correct_count), completedAt = date(ownAttempt.completed_at);
        const startedAt = date(ownAttempt.started_at);
        return { kind: 'ready', classSummary: classData.classSummary, practiceResult: {
          attemptId, practiceId, classId, ownerUserId: (await actor()).id, publishedVersionId: string(ownAttempt.attempt_version_id), publishedVersionNumber: count(ownAttempt.attempt_version_number),
          className: classData.classSummary.name, title: string(ownAttempt.title), attemptNumber: count(ownAttempt.attempt_number), completedAt, startedAt,
          durationMinutes: Math.max(0, Math.round((Date.parse(completedAt) - Date.parse(startedAt)) / 60_000)), score: score(correct, total), correctCount: correct, incorrectCount: Math.max(0, count(ownAttempt.scored_count) - correct), unansweredCount: Math.max(0, total - count(ownAttempt.answered_count)), questions: resultQuestions,
        } satisfies PracticeResultDetail, pendingCapabilities: [] };
      }
      throw new ApiError('NOT_FOUND', 'Không tìm thấy luồng luyện tập.', 404);
    },
  };
}
