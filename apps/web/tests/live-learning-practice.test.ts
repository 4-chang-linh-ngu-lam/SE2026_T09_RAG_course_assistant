import test from 'node:test';
import assert from 'node:assert/strict';
import { createLiveIdentitySession } from '../src/lib/data/live-identity';
import { createLiveLearning } from '../src/lib/data/live-learning';
import type { WorkspaceData } from '../src/lib/domain';

const userId = '00000000-0000-4000-8000-000000000201';
const classId = '00000000-0000-4000-8000-000000000202';
const questionId = '00000000-0000-4000-8000-000000000203';
const itemId = '00000000-0000-4000-8000-000000000204';
const attemptId = '00000000-0000-4000-8000-000000000205';
const practiceSessionId = '00000000-0000-4000-8000-000000000206';
const versionId = '00000000-0000-4000-8000-000000000207';
const startedAt = '2026-11-15T09:00:00Z';
const finishedAt = '2026-11-15T09:05:00Z';

function coreLoader(routeId: string): Promise<WorkspaceData> {
  return Promise.resolve({ kind: 'ready', classSummary: { id: classId, code: '10A', name: 'Lớp 10A', status: 'ACTIVE', metadata: '', teacherName: 'Cô An' } });
}

function harness() {
  let started = false, saved = false, submitted = false, startCount = 0;
  const question = { id: questionId, type: 'SINGLE_CHOICE', content: { prompt: '2 + 2 bằng mấy?', topic: 'Số học', options: [{ id: 'a', text: '4' }, { id: 'b', text: '5' }] }, max_score: '1', version_id: versionId, version: 1 };
  const historyItem = () => ({ attempt_id: attemptId, practice_id: practiceSessionId, question_ids: [questionId], title: '2 + 2 bằng mấy?', status: submitted ? 'GRADED' : 'IN_PROGRESS', started_at: startedAt, completed_at: submitted ? finishedAt : null, attempt_version_id: versionId, attempt_version_number: 1, answered_count: saved ? 1 : 0, question_count: 1, scored_count: saved ? 1 : 0, correct_count: saved ? 1 : 0, attempt_number: 1 });
  const fetcher = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), 'https://web.example');
    const method = String(init?.method ?? 'GET');
    if (url.pathname === '/api/v1/auth/login') return Response.json({ token_type: 'bearer', access_token: 'access-test', expires_in: 900 });
    if (url.pathname === '/api/v1/users/me') return Response.json({ id: userId, email: 'student@example.com', username: null, school_id: classId, display_name: 'Học sinh', roles: ['STUDENT'], status: 'ACTIVE' });
    if (url.pathname === `/api/v1/classrooms/${classId}/practice-questions`) return Response.json({ items: [question] });
    if (url.pathname === `/api/v1/classrooms/${classId}/practice-sessions/history`) return Response.json({ items: started ? [historyItem()] : [] });
    if (url.pathname === `/api/v1/classrooms/${classId}/practice-sessions` && method === 'POST') {
      startCount++; started = true;
      assert.ok(new Headers(init?.headers).get('Idempotency-Key'));
      const body = JSON.parse(String(init?.body)); assert.deepEqual(body.item_ids, [questionId]); assert.equal(body.type, 'PRACTICE');
      return Response.json({ session_id: practiceSessionId, attempt_id: attemptId, status: 'IN_PROGRESS', server_now: startedAt }, { status: 201 });
    }
    if (url.pathname === `/api/v1/attempts/${attemptId}` && method === 'GET') return Response.json({
      id: attemptId, status: submitted ? 'GRADED' : 'IN_PROGRESS', classroom_id: classId, assignment_id: null, assessment_id: practiceSessionId, assessment_title: '2 + 2 bằng mấy?', assessment_version_id: versionId, assessment_version_number: 1, server_now: startedAt, started_at: startedAt, submitted_at: submitted ? finishedAt : null,
      answers: saved ? { [itemId]: { answer: { value: 'a' }, revision: 1, saved_at: startedAt } } : {},
      items: [{ item_id: itemId, type: 'SINGLE_CHOICE', content: question.content, max_score: '1' }],
    });
    if (url.pathname === `/api/v1/attempts/${attemptId}/practice-feedback`) return Response.json({ items: [{ item_id: itemId, question_id: questionId, type: 'SINGLE_CHOICE', content: question.content, answer: saved ? { value: 'a' } : null, revision: saved ? 1 : null, max_score: '1', feedback: saved ? { correct: true, score: '1', explanation: 'Cộng hai với hai được bốn.' } : null, correct_answer: saved ? { value: 'a' } : null }] });
    if (url.pathname === `/api/v1/attempts/${attemptId}/answers/${itemId}` && method === 'PUT') { saved = true; return Response.json({ item_id: itemId, revision: 1, saved_at: startedAt, feedback: { correct: true, score: '1', explanation: 'Cộng hai với hai được bốn.' } }); }
    if (url.pathname === `/api/v1/attempts/${attemptId}/submit` && method === 'POST') { submitted = true; return Response.json({ id: attemptId, status: 'GRADED', submitted_at: finishedAt, saved_answer_count: 1, total_question_count: 1, saved_revision: 1, result_released: false, reason: 'MANUAL' }); }
    return Response.json({ error: { code: 'NOT_FOUND', message: 'not found' } }, { status: 404 });
  }) as typeof fetch;
  const session = createLiveIdentitySession({ fetcher, onLost() {} });
  const learning = createLiveLearning(session, routeId => coreLoader(routeId));
  return { session, learning, get startCount() { return startCount; } };
}

test('student practice list uses persisted Learning questions and own history only', async () => {
  const { session, learning } = harness();
  await session.identity.login({ email: 'student@example.com', password: 'password' });
  const workspace = await learning.loadWorkspace('s.practice', { classId });
  assert.equal(workspace.kind, 'ready');
  if (workspace.kind === 'ready') {
    assert.equal(workspace.practiceList?.activities.length, 1);
    assert.equal(workspace.practiceList?.activities[0].title, '2 + 2 bằng mấy?');
    assert.equal(workspace.practiceList?.activities[0].topic, 'Số học');
  }
});

test('practice vertical slice starts idempotently, resumes, autosaves, returns feedback, submits and loads result', async () => {
  const h = harness(); const { session, learning } = h;
  await session.identity.login({ email: 'student@example.com', password: 'password' });
  const started = await learning.startPracticeAttempt({ classId, practiceId: questionId, intent: 'start' });
  assert.equal(started.attemptId, attemptId);
  const resumed = await learning.startPracticeAttempt({ classId, practiceId: questionId, intent: 'resume' });
  assert.equal(resumed.attemptId, attemptId);
  assert.equal(h.startCount, 1);
  const attempt = await learning.loadWorkspace('s.practiceAttempt', { classId, practiceId: questionId, attemptId });
  assert.equal(attempt.kind, 'ready');
  if (attempt.kind !== 'ready') return;
  const question = attempt.practiceAttempt!.questions[0];
  assert.equal(question.type, 'single_choice');
  assert.equal('correctOptionId' in question, false);
  const answer = { questionId: itemId, singleChoiceValue: 'a' };
  const checked = await learning.checkPracticeAnswer({ classId, practiceId: questionId, attemptId, questionId: itemId, answer });
  assert.equal(checked.isCorrect, true);
  await learning.savePracticeDraft({ classId, practiceId: questionId, attemptId, answers: { [itemId]: answer } });
  const finished = await learning.finishPracticeAttempt({ classId, practiceId: questionId, attemptId });
  assert.equal(finished.attemptId, attemptId);
  const result = await learning.loadWorkspace('s.practiceResult', { classId, practiceId: questionId, attemptId });
  assert.equal(result.kind, 'ready');
  if (result.kind === 'ready') {
    assert.equal(result.practiceResult?.score.correct, 1);
    assert.equal(result.practiceResult?.questions[0].correctAnswerText, '4');
  }
});
