import test from 'node:test';
import assert from 'node:assert/strict';
import { createLiveIdentitySession } from '../src/lib/data/live-identity';
import { createLiveAssessmentPort } from '../src/lib/data/live-assessment';
import { createLiveAssignmentPort } from '../src/lib/data/live-assignment';
import type { WorkspaceData } from '../src/lib/domain';
import type { AssessmentQuestion, AssessmentSettings } from '../src/lib/assessment';

const userId = '00000000-0000-4000-8000-000000000301';
const classId = '00000000-0000-4000-8000-000000000302';
const assignmentId = '00000000-0000-4000-8000-000000000303';
const assessmentId = '00000000-0000-4000-8000-000000000304';
const attemptId = '00000000-0000-4000-8000-000000000305';
const versionId = '00000000-0000-4000-8000-000000000306';
const itemId = '00000000-0000-4000-8000-000000000307';
const questionId = '00000000-0000-4000-8000-000000000308';
const documentId = '00000000-0000-4000-8000-000000000313';
const documentVersionId = '00000000-0000-4000-8000-000000000314';
const generationJobId = '00000000-0000-4000-8000-000000000315';
const now = '2026-11-20T09:00:00Z';
const due = '2026-11-20T10:00:00Z';
type Row = Record<string, unknown>;
const assignment = { id: assignmentId, classroom_id: classId, assessment_id: assessmentId, title: 'Kiểm tra chương 1', assessment_type: 'ASSESSMENT', assessment_code: 'KT1', assessment_version_id: versionId, assessment_version_number: 1, question_count: 1, total_points: '1', policy: { attempt_scoring: 'BEST' }, opens_at: null, due_at: due, time_limit_seconds: 1800, max_attempts: 2, allow_late_submission: false, status: 'PUBLISHED' };
  const assignedTask = { ...assignment, id: '00000000-0000-4000-8000-000000000311', assessment_type: 'ASSIGNMENT', title: 'Bài tập chương 1' };
function coreLoader(): (routeId: string, params: Record<string, string>) => Promise<WorkspaceData> {
  return async () => ({ kind: 'ready', classSummary: { id: classId, code: '10A', name: 'Lớp 10A', status: 'ACTIVE', metadata: '', teachingRole: 'PRIMARY' } });
}
function harness(attemptQuestionType = 'SINGLE_CHOICE', userRole = 'STUDENT', loseFirstGenerationResponse = false) {
  let started = false, saved: Row | null = null, submitted = false;
  const generationRequests: { body: Row; idempotencyKey: string | null }[] = [];
  const fetcher = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), 'https://web.example'), method = String(init?.method ?? 'GET');
    if (url.pathname === '/api/v1/auth/login') return Response.json({ token_type: 'bearer', access_token: 'access-test', expires_in: 900 });
    if (url.pathname === '/api/v1/users/me') return Response.json({ id: userId, email: userRole === 'LECTURER' ? 'teacher@example.com' : 'student@example.com', username: null, school_id: classId, display_name: userRole === 'LECTURER' ? 'Cô An' : 'Học sinh', roles: [userRole], status: 'ACTIVE' });
    if (url.pathname === `/api/v1/classes/${classId}`) return Response.json({ id: classId, school_id: classId, name: 'Lớp 10A', grade_level: 10, enrollment_mode: 'AUTO', status: 'ACTIVE', version: 1, teaching_role: null, student_count: null, primary_teacher_name: 'Cô An' });
    if (url.pathname === `/api/v1/classrooms/${classId}/documents`) return Response.json({ items: [{ id: documentId, title: 'Hàm số bậc hai', status: 'ACTIVE', rag_ready: true, active_rag_version: { id: documentVersionId, version_number: 3 } }] });
    if (url.pathname === `/api/v1/classrooms/${classId}/question-generation-jobs` && method === 'POST') { generationRequests.push({ body: JSON.parse(String(init?.body)) as Row, idempotencyKey: new Headers(init?.headers).get('Idempotency-Key') }); if (loseFirstGenerationResponse && generationRequests.length === 1) throw new TypeError('simulated lost response after durable acceptance'); return Response.json({ id: '00000000-0000-4000-8000-000000000316', status: 'PENDING' }, { status: 202 }); }
    if (url.pathname === `/api/v1/ai-jobs/${generationJobId}` || url.pathname === '/api/v1/ai-jobs/00000000-0000-4000-8000-000000000316') return Response.json({ id: generationJobId, status: 'SUCCEEDED', result: { review_required: true, questions: [{ type: 'SINGLE_CHOICE', content: { prompt: 'Đỉnh parabol nằm ở đâu?', explanation: 'Dựa vào dạng chuẩn.', options: [{ id: 'a', text: 'I(1; -1)' }, { id: 'b', text: 'I(-1; 1)' }] }, answer_key: { value: 'a' }, rubric: null, source_refs: [{ document_id: documentId, version_id: documentVersionId, index_ref: 'idx-v3' }], difficulty: 'hieu' }] }, error_code: null });
    if (url.pathname === `/api/v1/classrooms/${classId}/assignments`) return Response.json({ server_now: now, items: [assignment, assignedTask] });
    if (url.pathname.endsWith('/attempts/mine')) return Response.json({ assignment_id: url.pathname.split('/')[4], server_now: now, attempts_remaining: started ? 1 : 2, active_attempt_ids: started && !submitted ? [attemptId] : [], items: started ? [{ id: attemptId, status: submitted ? 'SUBMITTED' : 'IN_PROGRESS', started_at: now, expires_at: due, effective_deadline: due, submitted_at: submitted ? now : null }] : [] });
    if (url.pathname === `/api/v1/assignments/${assignmentId}`) return Response.json(assignment);
    if (url.pathname === `/api/v1/assignments/${assignmentId}/attempts` && method === 'POST') {
      started = true; assert.ok(new Headers(init?.headers).get('Idempotency-Key'));
      return Response.json({ id: attemptId, status: 'IN_PROGRESS', classroom_id: classId, assignment_id: assignmentId, assessment_id: assessmentId, assessment_title: assignment.title, assessment_code: 'KT1', assessment_version_id: versionId, assessment_version_number: 1, attempt_number: 1, server_now: now, effective_deadline: due, expires_at: due, items: [{ item_id: itemId, type: 'SINGLE_CHOICE', content: { prompt: '2+2?', options: [{ id: 'a', text: '4' }, { id: 'b', text: '5' }] }, max_score: '1' }], answers: {} }, { status: 201 });
    }
    if (url.pathname === `/api/v1/attempts/${attemptId}` && method === 'GET') return Response.json({ id: attemptId, status: submitted ? 'SUBMITTED' : 'IN_PROGRESS', classroom_id: classId, assignment_id: assignmentId, assessment_id: assessmentId, assessment_title: assignment.title, assessment_code: 'KT1', assessment_version_id: versionId, assessment_version_number: 1, attempt_number: 1, server_now: now, effective_deadline: due, started_at: now, expires_at: due, submitted_at: submitted ? now : null, receipt: submitted ? { id: attemptId, status: 'SUBMITTED', submitted_at: now, saved_answer_count: 1, total_question_count: 1, saved_revision: 1, result_released: false, reason: 'MANUAL' } : null, items: [{ item_id: itemId, type: attemptQuestionType, difficulty: 'hieu', content: { prompt: '2+2?', options: [{ id: 'a', text: '4' }, { id: 'b', text: '5' }, { id: 'secret', text: 'hidden', is_correct: true }] }, max_score: '1' }], answers: saved ? { [itemId]: saved } : {} });
    if (url.pathname === `/api/v1/attempts/${attemptId}/answers/${itemId}` && method === 'PUT') { saved = { answer: JSON.parse(String(init?.body)).answer, revision: 1, saved_at: now }; return Response.json({ item_id: itemId, revision: 1, saved_at: now }); }
    if (url.pathname === `/api/v1/attempts/${attemptId}/submit` && method === 'POST') { submitted = true; return Response.json({ id: attemptId, status: 'SUBMITTED', submitted_at: now, saved_answer_count: 1, total_question_count: 1, saved_revision: 1, result_released: false, reason: 'MANUAL' }); }
    return Response.json({ error: { code: 'NOT_FOUND', message: 'not found' } }, { status: 404 });
  }) as typeof fetch;
  const session = createLiveIdentitySession({ fetcher, onLost() {} });
  const port = createLiveAssessmentPort(session, coreLoader());
  return { session, port, assignments: createLiveAssignmentPort(session, port, coreLoader()), generationRequests };
}

test('student assessment list and detail use server policy and authoritative server time', async () => {
  const { session, port } = harness(); await session.identity.login({ email: 'student@example.com', password: 'password' });
  const listed = await port.load('s.assessments', { classId });
  assert.equal(listed.kind, 'ready'); if (listed.kind !== 'ready') return;
  assert.equal(listed.page.type, 'list'); if (listed.page.type !== 'list') return;
  assert.equal(listed.page.serverNow, new Date(now).toISOString()); assert.equal(listed.page.items[0].status, 'OPEN'); assert.equal(listed.page.items[0].canStart, true);
  const detail = await port.load('s.assessment', { classId, assessmentId: assignmentId });
  assert.equal(detail.kind, 'ready'); if (detail.kind !== 'ready') return;
  assert.equal(detail.page.type, 'detail'); if (detail.page.type === 'detail') assert.equal(detail.page.assessment.maxAttempts, 2);
});

test('student assignment list is backed by Learning assignment records and links into the real attempt flow', async () => {
  const { session, assignments } = harness(); await session.identity.login({ email: 'student@example.com', password: 'password' });
  const page = await assignments.load('s.assignments', { classId });
  assert.equal(page.kind, 'quiz-list');
  if (page.kind === 'quiz-list') {
    assert.equal(page.assignments.length, 1);
    assert.equal(page.assignments[0].activityType, 'ASSIGNMENT');
    assert.equal(page.assignments[0].title, 'Bài tập chương 1');
  }
});

test('official attempt start/resume/autosave/submit read only public questions and preserve server receipt', async () => {
  const { session, port } = harness(); await session.identity.login({ email: 'student@example.com', password: 'password' });
  const first = await port.start({ classId, assessmentId: assignmentId }); assert.equal(first.attemptId, attemptId);
  const resumed = await port.load('s.examAttempt', { classId, assessmentId: assignmentId, attemptId });
  assert.equal(resumed.kind, 'ready'); if (resumed.kind !== 'ready' || resumed.page.type !== 'attempt') return;
  const attempt = resumed.page.attempt; assert.equal(attempt.endsAt, new Date(due).toISOString()); assert.equal(attempt.questions[0].id, itemId);
  if (attempt.questions[0].type === 'single_choice') { assert.deepEqual(attempt.questions[0].options.map(x => x.id), ['a', 'b', 'secret']); assert.equal('correctOptionId' in attempt.questions[0], false); }
  assert.equal(await port.start({ classId, assessmentId: assignmentId }).then(x => x.attemptId), attemptId);
  const answers = { [itemId]: { questionId: itemId, value: 'a' } };
  const saved = await port.saveAnswers({ classId, assessmentId: assignmentId, attemptId, answers, expectedRevision: 0 }); assert.equal(saved.savedRevision, 1);
  const submission = await port.submit({ classId, assessmentId: assignmentId, attemptId, operationId: 'operation-1', expectedRevision: 1 });
  assert.equal(submission.state, 'CONFIRMED'); if (submission.state === 'CONFIRMED') { assert.equal(submission.receipt.reason, 'MANUAL'); assert.equal(submission.receipt.resultReleased, false); }
});

test('Learning SHORT_ESSAY keeps its exact type and accepted difficulty in the frontend model', async () => {
  const { session, port } = harness('SHORT_ESSAY');
  await session.identity.login({ email: 'student@example.com', password: 'password' });
  await port.start({ classId, assessmentId: assignmentId });
  const read = await port.load('s.examAttempt', { classId, assessmentId: assignmentId, attemptId });
  assert.equal(read.kind, 'ready');
  if (read.kind !== 'ready' || read.page.type !== 'attempt') return;
  assert.equal(read.page.attempt.questions[0].type, 'short_essay');
  assert.equal(read.page.attempt.questions[0].difficulty, 'hieu');
});

test('question generation retries an unknown submission with the same durable idempotency key', async () => {
  const { session, port, generationRequests } = harness('SINGLE_CHOICE', 'LECTURER', true);
  await session.identity.login({ email: 'teacher@example.com', password: 'password' });
  const suggestions = await port.generateQuestions({
    classId,
    assessmentId,
    documentId,
    documentVersionId,
    version: 3,
    instructions: 'Hàm số bậc hai',
    type: 'single_choice',
    difficulty: 'hieu',
    count: 1,
    idempotencyKey: '00000000-0000-4000-8000-000000000317',
  });

  assert.equal(generationRequests.length, 2);
  assert.equal(generationRequests[0].idempotencyKey, generationRequests[1].idempotencyKey);
  assert.deepEqual(generationRequests[0].body, generationRequests[1].body);
  assert.deepEqual(generationRequests[0].body.question_types, ['SINGLE_CHOICE']);
  assert.equal(generationRequests[0].body.difficulty, 'hieu');
  assert.deepEqual(generationRequests[0].body.document_version_ids, [documentVersionId]);
  assert.equal(generationRequests[0].idempotencyKey, '00000000-0000-4000-8000-000000000317');
  assert.equal(suggestions.length, 1);
  assert.equal(suggestions[0].aiProposed, true);
  assert.equal(suggestions[0].reviewed, false);
  assert.equal(suggestions[0].sourceRefs?.[0].indexRef, 'idx-v3');
  assert.equal(suggestions[0].source?.documentVersionId, documentVersionId);
});

test('SHORT_ESSAY AI generation stays disabled in the frontend when owner activation flag is off', async () => {
  const { session, port, generationRequests } = harness('SINGLE_CHOICE', 'LECTURER');
  await session.identity.login({ email: 'teacher@example.com', password: 'password' });
  await assert.rejects(
    port.generateQuestions({
      classId,
      assessmentId,
      documentId,
      documentVersionId,
      version: 3,
      instructions: 'Hàm số bậc hai',
      type: 'short_essay',
      difficulty: 'hieu',
      count: 1,
      idempotencyKey: '00000000-0000-4000-8000-000000000318',
    }),
    error => error instanceof Error && 'code' in error && error.code === 'SHORT_ESSAY_GENERATION_DISABLED',
  );
  assert.equal(generationRequests.length, 0);
});

test('lecturer assessment draft persists question version, explicit review, submission and primary publication', async () => {
  const draftId = '00000000-0000-4000-8000-000000000309';
  const qid = '00000000-0000-4000-8000-000000000310';
  let status = 'DRAFT', revision = 1, reviewed = false;
  const saveState: { body: Row | null } = { body: null };
  const detail = () => ({ id: draftId, creator_id: userId, classroom_id: classId, type: 'ASSESSMENT', title: 'Kiểm tra mới', status, current_version_id: versionId, versions: [], current: { version_id: versionId, version: 1, revision, policy: { attempt_scoring: 'BEST', assessment_code: 'KT1' }, rejection_reason: null, items: saveState.body ? [{ id: itemId, position: 0, max_score: '1', reviewed, question: { id: qid, classroom_id: classId, type: 'SINGLE_CHOICE', status: 'ACTIVE', version_id: questionId, version: 1, content: { prompt: '2+2?', options: [{ id: 'a', text: '4' }, { id: 'b', text: '5' }] }, answer_key: { value: 'a' }, rubric: null, max_score: '1', reviewed } }] : [] } });
  const fetcher = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), 'https://web.example'), method = String(init?.method ?? 'GET');
    if (url.pathname === '/api/v1/auth/login') return Response.json({ token_type: 'bearer', access_token: 'access-test', expires_in: 900 });
    if (url.pathname === '/api/v1/users/me') return Response.json({ id: userId, email: 'teacher@example.com', username: null, school_id: classId, display_name: 'Cô An', roles: ['LECTURER'], status: 'ACTIVE' });
    if (url.pathname === `/api/v1/classrooms/${classId}/assessments/drafts` && method === 'POST') { assert.equal(JSON.parse(String(init?.body)).title, 'Kiểm tra mới'); return Response.json({ id: draftId }, { status: 201 }); }
    if (url.pathname === `/api/v1/assessments/${draftId}` && method === 'GET') return Response.json(detail());
    if (url.pathname === `/api/v1/assessments/${draftId}/draft` && method === 'PUT') { saveState.body = JSON.parse(String(init?.body)) as Row; revision++; return Response.json(detail()); }
    if (url.pathname === `/api/v1/assessments/${draftId}/questions/${qid}/review` && method === 'POST') { reviewed = true; revision++; return Response.json(detail()); }
    if (url.pathname === `/api/v1/assessments/${draftId}/submit-for-approval` && method === 'POST') { status = 'PENDING_APPROVAL'; revision++; return Response.json(detail()); }
    if (url.pathname === `/api/v1/assessments/${draftId}/review` && method === 'POST') { assert.equal(JSON.parse(String(init?.body)).decision, 'APPROVE'); status = 'PUBLISHED'; revision++; return Response.json(detail()); }
    return Response.json({ error: { code: 'NOT_FOUND', message: 'not found' } }, { status: 404 });
  }) as typeof fetch;
  const session = createLiveIdentitySession({ fetcher, onLost() {} });
  await session.identity.login({ email: 'teacher@example.com', password: 'password' });
  const port = createLiveAssessmentPort(session, async () => ({ kind: 'ready', classSummary: { id: classId, code: '10A', name: 'Lớp 10A', status: 'ACTIVE', metadata: '', teachingRole: 'PRIMARY' } }));
  const created = await port.createDraft(classId, 'Kiểm tra mới');
  const question: AssessmentQuestion = { id: qid, type: 'single_choice', prompt: '2+2?', points: 1, options: [{ id: 'a', text: '4' }, { id: 'b', text: '5' }], key: 'a', explanation: '', rubric: '', reviewed: false, aiProposed: false };
  const essay: AssessmentQuestion = { id: '00000000-0000-4000-8000-000000000312', type: 'short_essay', prompt: 'Giải thích vì sao 2+2=4.', points: 2, difficulty: 'van_dung', key: '', explanation: '', rubric: 'Nêu tính chất phép cộng.', reviewed: false, aiProposed: true };
  const settings: AssessmentSettings = { title: 'Kiểm tra mới', code: 'KT1', opensAt: '', closesAt: '', durationMinutes: null, maxAttempts: 2, gradingPolicy: 'BEST', resultsAt: '' };
  let draft = await port.saveDraft({ classId, assessmentId: created.assessmentId, expectedRevision: 1, settings, questions: [question] });
  assert.equal((saveState.body?.questions as Row[])[0].type, 'SINGLE_CHOICE');
  assert.equal(draft.revision, 2); assert.equal(draft.questions[0].reviewed, false);
  draft = await port.reviewQuestion({ classId, assessmentId: draft.assessmentId, expectedRevision: draft.revision, questionId: qid });
  assert.equal(draft.questions[0].reviewed, true);
  draft = await port.propose({ classId, assessmentId: draft.assessmentId, expectedRevision: draft.revision });
  assert.equal(draft.status, 'PENDING_APPROVAL');
  draft = await port.decide({ classId, assessmentId: draft.assessmentId, expectedRevision: draft.revision, decision: 'APPROVE', reason: 'Đã rà soát.' });
  assert.equal(draft.status, 'PUBLISHED');
  await port.saveDraft({ classId, assessmentId: draft.assessmentId, expectedRevision: draft.revision, settings, questions: [essay] });
  const encodedEssay = (saveState.body?.questions as Row[])[0];
  assert.equal(encodedEssay.type, 'SHORT_ESSAY');
  assert.equal(encodedEssay.answer_key, null);
  assert.equal(encodedEssay.difficulty, 'van_dung');
  assert.deepEqual(encodedEssay.rubric, { text: 'Nêu tính chất phép cộng.' });
});
