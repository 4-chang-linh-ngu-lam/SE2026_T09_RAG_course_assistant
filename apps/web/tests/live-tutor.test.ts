import test from 'node:test';
import assert from 'node:assert/strict';
import { createLiveIdentitySession } from '../src/lib/data/live-identity';
import { createLiveTutorPort } from '../src/lib/data/live-tutor';
import type { WorkspaceData } from '../src/lib/domain';

const userId = '00000000-0000-4000-8000-000000000101';
const classId = '00000000-0000-4000-8000-000000000102';
const conversationId = '00000000-0000-4000-8000-000000000103';
const assignmentId = '00000000-0000-4000-8000-000000000109';
const messageId = '00000000-0000-4000-8000-000000000104';
const documentId = '00000000-0000-4000-8000-000000000105';
const versionId = '00000000-0000-4000-8000-000000000107';
const version2Id = '00000000-0000-4000-8000-000000000108';
const attemptId = '00000000-0000-4000-8000-000000000106';
const timestamp = '2026-11-30T10:00:00Z';

const classData: WorkspaceData = {
  kind: 'ready',
  classSummary: { id: classId, code: '10A', name: 'Lớp 10A', status: 'ACTIVE', metadata: '', teacherName: 'Cô An' },
};

function harness(options: { outage?: boolean; activeAssessment?: boolean; citationSourceId?: string; omitCitationVersion?: boolean } = {}) {
  let messageSent = false;
  const citation = () => ({
    ...(options.omitCitationVersion ? {} : { source_id: options.citationSourceId ?? versionId }),
    document_id: documentId,
    quote: 'Trích dẫn lớp.',
    source_spans: [{ start: 0, end: 14 }],
    location: { document_name: 'Sinh học', page: 3 },
  });
  const fetcher = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), 'https://web.example');
    const method = String(init?.method ?? 'GET');
    if (url.pathname === '/api/v1/auth/login') return Response.json({ token_type: 'bearer', access_token: 'user-token', expires_in: 900 });
    if (url.pathname === '/api/v1/users/me') return Response.json({ id: userId, email: 'student@example.com', username: null, school_id: classId, display_name: 'Học sinh', roles: ['STUDENT'], status: 'ACTIVE' });
    if (url.pathname === `/api/v1/classes/${classId}/tutor/conversations` && method === 'GET') {
      if (options.outage) return Response.json({ error: { code: 'UPSTREAM_UNAVAILABLE', message: 'AI chưa sẵn sàng.' } }, { status: 503 });
      return Response.json([{ id: conversationId, class_id: classId, title: 'Sinh học', default_mode: 'QUICK_QA', updated_at: timestamp }]);
    }
    if (url.pathname === `/api/v1/classes/${classId}/tutor/conversations` && method === 'POST') return Response.json({ id: conversationId }, { status: 201 });
    if (url.pathname === `/api/v1/tutor/conversations/${conversationId}/messages` && method === 'GET') return Response.json(messageSent ? [{
      id: messageId, role: 'ASSISTANT', mode: 'QUICK_QA', status: 'COMPLETED', content: null,
      rendered: { status: 'answered', claims: [{ text: 'Câu trả lời grounded.', basis: 'source', citations: [citation()] }] }, created_at: timestamp,
    }] : []);
    if (url.pathname === `/api/v1/tutor/conversations/${conversationId}/messages` && method === 'POST') {
      messageSent = true;
      const body = JSON.parse(String(init?.body));
      assert.equal(body.operation, 'ASK');
      assert.equal(body.text, 'Giải thích giúp em.');
      assert.equal(new Headers(init?.headers).get('Authorization'), 'Bearer user-token');
      const event = {
        id: messageId, role: 'ASSISTANT', mode: 'QUICK_QA', status: 'COMPLETED', content: null,
        rendered: { status: 'answered', claims: [{ text: 'Câu trả lời grounded.', basis: 'source', citations: [citation()] }] }, created_at: timestamp,
      };
      return new Response(`event: start\ndata: {"message_id":"${messageId}"}\n\nevent: message\ndata: ${JSON.stringify(event)}\n\n`, { headers: { 'Content-Type': 'text/event-stream' } });
    }
    if (url.pathname === `/api/v1/classrooms/${classId}/active-assessment-attempts/mine`) return Response.json({ classroom_id: classId, user_id: userId, items: options.activeAssessment ? [{ attempt_id: attemptId, assignment_id: assignmentId, assessment_id: conversationId, assessment_title: 'Bài kiểm tra', expires_at: '2026-11-30T11:00:00Z' }] : [], server_now: timestamp });
    return Response.json({ error: { code: 'NOT_FOUND', message: 'not found' } }, { status: 404 });
  }) as typeof fetch;
  const session = createLiveIdentitySession({ fetcher, onLost() {} });
  const tutor = createLiveTutorPort(session, async () => classData, async routeId => routeId === 's.documents' ? ({
    kind: 'ready',
    classSummary: classData.kind === 'ready' ? classData.classSummary : undefined,
    classDocuments: [{ id: documentId, title: 'Sinh học', format: 'PDF', currentVersion: 1, processingStatus: 'READY', ownerId: userId, ownerName: 'Giáo viên', createdAt: timestamp, updatedAt: timestamp }],
  }) : ({ kind: 'unavailable', message: 'Notes unavailable' }));
  return { session, tutor };
}

test('live Tutor loads owner history, preserves citations and streams through authenticated BFF', async () => {
  const { session, tutor } = harness();
  await session.identity.login({ email: 'student@example.com', password: 'password' });
  const workspace = await tutor.loadWorkspace('s.tutor', { classId });
  assert.equal(workspace.kind, 'ready');
  if (workspace.kind !== 'ready') return;
  assert.equal(workspace.tutorWorkspace?.classHasSources, true);
  const created = await tutor.createConversation(classId, 'Câu hỏi mới');
  assert.equal(created.id, conversationId);
  let rendered = '';
  const answer = await tutor.sendMessage({ classId, conversationId, content: 'Giải thích giúp em.', mode: 'QUICK_QA', onChunk: value => { rendered = value; } });
  assert.equal(answer.id, messageId);
  assert.equal(answer.content, 'Câu trả lời grounded.');
  assert.equal(answer.citations?.[0].documentId, documentId);
  assert.equal(answer.citations?.[0].sourceVersionId, versionId);
  assert.equal(answer.citations?.[0].isAccessible, true);
  assert.equal(answer.citations?.[0].pageNumber, 3);
  assert.equal(rendered, 'Câu trả lời grounded.');
  const history = await tutor.listMessages!(classId, conversationId);
  assert.equal(history[0].citations?.[0].sourceVersionId, versionId);
});

test('citation V1 keeps its immutable identity and never falls back to V2', async () => {
  const { session, tutor } = harness();
  await session.identity.login({ email: 'student@example.com', password: 'password' });
  const answer = await tutor.sendMessage({ classId, conversationId, content: 'Giải thích giúp em.', mode: 'QUICK_QA' });
  assert.equal(answer.citations?.[0].sourceVersionId, versionId);
  const history = await tutor.listMessages!(classId, conversationId);
  assert.equal(history[0].citations?.[0].sourceVersionId, versionId);
  assert.notEqual(history[0].citations?.[0].sourceVersionId, version2Id);
});

test('citations with missing or malformed source version identity are unavailable', async () => {
  for (const options of [{ omitCitationVersion: true }, { citationSourceId: 'source-v1' }]) {
    const { session, tutor } = harness(options);
    await session.identity.login({ email: 'student@example.com', password: 'password' });
    const answer = await tutor.sendMessage({ classId, conversationId, content: 'Giải thích giúp em.', mode: 'QUICK_QA' });
    const citation = answer.citations?.[0];
    assert.equal(citation?.sourceVersionId, undefined);
    assert.equal(citation?.isAccessible, false);
    assert.equal(citation?.readerHref, '#');
  }
});

test('live Tutor does not fall back to mock data when AI upstream is unavailable', async () => {
  const { session, tutor } = harness({ outage: true });
  await session.identity.login({ email: 'student@example.com', password: 'password' });
  await assert.rejects(() => tutor.loadWorkspace('s.tutor', { classId }), error => {
    assert.equal((error as { status?: number }).status, 503);
    return true;
  });
});

test('live Tutor view follows current Learning D6 evidence for an active official assessment', async () => {
  const { session, tutor } = harness({ activeAssessment: true });
  await session.identity.login({ email: 'student@example.com', password: 'password' });
  const workspace = await tutor.loadWorkspace('s.tutor', { classId });
  assert.equal(workspace.kind, 'ready');
  if (workspace.kind === 'ready') {
    assert.equal(workspace.tutorWorkspace?.isOfficialAssessmentActive, true);
    assert.equal(workspace.tutorWorkspace?.assessmentHref, `/student/classes/${classId}/assessments/${assignmentId}/attempts/${attemptId}`);
  }
});
