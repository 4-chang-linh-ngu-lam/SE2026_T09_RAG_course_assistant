import test from 'node:test';
import assert from 'node:assert/strict';
import { createLiveIdentitySession } from '../src/lib/data/live-identity';
import { createLiveIntelligencePort } from '../src/lib/data/live-intelligence';
import type { WorkspaceData } from '../src/lib/domain';

const userId = '00000000-0000-4000-8000-000000000401';
const classId = '00000000-0000-4000-8000-000000000402';
const attemptId = '00000000-0000-4000-8000-000000000403';
const assignmentId = '00000000-0000-4000-8000-000000000404';
const questionId = '00000000-0000-4000-8000-000000000405';
const serverNow = '2026-11-25T10:00:00Z';

test('student progress consumes own Learning evidence and marks topics insufficient without inventing weak areas', async () => {
  let target = '';
  const fetcher = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), 'https://web.example'); target = `${url.pathname}${url.search}`;
    if (url.pathname === '/api/v1/auth/login') return Response.json({ token_type: 'bearer', access_token: 'access-test', expires_in: 900 });
    if (url.pathname === '/api/v1/users/me') return Response.json({ id: userId, email: 'student@example.com', username: null, school_id: classId, display_name: 'Học sinh', roles: ['STUDENT'], status: 'ACTIVE' });
    if (url.pathname === `/api/v1/classrooms/${classId}/analytics/me`) return Response.json({ classroom_id: classId, user_id: userId, server_now: serverNow, from_at: '2026-11-01T00:00:00Z', as_of: serverNow, truncated: false, evidence_status: 'AVAILABLE', topics: [{ topic: 'Số học', count: 1, independent_resource_count: 1, conclusion: 'INSUFFICIENT_DATA' }], recommendations: [], evidence: [
      { id: attemptId, attempt_id: attemptId, assignment_id: assignmentId, kind: 'ASSESSMENT', resource_id: assignmentId, title: 'Kiểm tra', topic: 'Số học', occurred_at: '2026-11-20T00:00:00Z', grade_version: 1, score: '8.50', max_score: '10' },
      { id: '00000000-0000-4000-8000-000000000406', attempt_id: '00000000-0000-4000-8000-000000000406', assignment_id: null, kind: 'PRACTICE', resource_id: questionId, title: 'Cộng số', topic: 'Số học', occurred_at: '2026-11-21T00:00:00Z', grade_version: 0, score: '10', max_score: '10' },
    ] });
    return Response.json({ error: { code: 'NOT_FOUND', message: 'not found' } }, { status: 404 });
  }) as typeof fetch;
  const session = createLiveIdentitySession({ fetcher, onLost() {} });
  await session.identity.login({ email: 'student@example.com', password: 'password' });
  const loadCore = async (): Promise<WorkspaceData> => ({ kind: 'ready', classSummary: { id: classId, code: '10A', name: 'Lớp 10A', status: 'ACTIVE', metadata: '' } });
  const intelligence = createLiveIntelligencePort(session, loadCore);
  const page = await intelligence.load('s.progress', { classId }, { from: '2026-11-01T00:00:00Z', asOf: serverNow, resourceIds: [assignmentId], resourceSelectionMode: 'EXPLICIT' });
  assert.equal(page.kind, 'student');
  if (page.kind !== 'student') return;
  assert.equal(page.evidence.length, 1);
  assert.equal(page.evidence[0].score, 8.5);
  assert.equal(page.evidence[0].studentId, userId);
  assert.equal(page.topics[0].conclusion, 'INSUFFICIENT_DATA');
  assert.equal(target, `/api/v1/classrooms/${classId}/analytics/me?from_at=2026-11-01T00%3A00%3A00Z&as_of=${encodeURIComponent(serverNow)}`);
});
