import test from 'node:test';
import assert from 'node:assert/strict';
import { createLiveIdentitySession } from '../src/lib/data/live-identity';
import { createLiveIntelligencePort } from '../src/lib/data/live-intelligence';
import { ApiError } from '../src/lib/api/errors';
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

test('Teacher analytics uses the current assigned class and returns only Learning aggregate fields', async () => {
  const teacherId = '00000000-0000-4000-8000-000000000411';
  const paths: string[] = [];
  const fetcher = (async (input: RequestInfo | URL) => {
    const url = new URL(String(input), 'https://web.example'); paths.push(url.pathname);
    if (url.pathname === '/api/v1/auth/login') return Response.json({ token_type: 'bearer', access_token: 'access-test', expires_in: 900 });
    if (url.pathname === '/api/v1/users/me') return Response.json({ id: teacherId, email: 'teacher@example.com', username: null, school_id: classId, display_name: 'Giáo viên', roles: ['LECTURER'], status: 'ACTIVE' });
    if (url.pathname === `/api/v1/classrooms/${classId}/analytics`) return Response.json({
      attempts: 4,
      published_attempts: 2,
      average_score_10: '8.25',
      completion: null,
      completion_evidence: 'ASSIGNED_STUDENT_SNAPSHOT_UNAVAILABLE',
      evidence: 'AVAILABLE',
      student_ids: ['must-not-pass-through'],
      topics: [{ topic: 'must-not-pass-through' }],
      private_chat: 'must-not-pass-through',
    });
    return Response.json({ error: { code: 'NOT_FOUND', message: 'not found' } }, { status: 404 });
  }) as typeof fetch;
  const session = createLiveIdentitySession({ fetcher, onLost() {} });
  await session.identity.login({ email: 'teacher@example.com', password: 'password' });
  let coreRoute = '';
  const loadCore = async (routeId: string): Promise<WorkspaceData> => {
    coreRoute = routeId;
    return { kind: 'ready', classes: [{ id: classId, code: '10A', name: 'Lớp 10A', status: 'ACTIVE', metadata: '', teachingRole: 'ASSISTING', studentCount: 27 }] };
  };
  const port = createLiveIntelligencePort(session, loadCore);
  const page = await port.load('t.analytics', { classId });
  assert.equal(coreRoute, 't.classes');
  assert.equal(page.kind, 'class-summary');
  if (page.kind !== 'class-summary') return;
  assert.equal(page.classSummary.name, 'Lớp 10A');
  assert.equal(page.attempts, 4);
  assert.equal(page.publishedAttempts, 2);
  assert.equal(page.averageScore10, 8.25);
  assert.equal(page.completion, null);
  assert.equal(page.completionEvidence, 'ASSIGNED_STUDENT_SNAPSHOT_UNAVAILABLE');
  assert.ok(!('studentCount' in page.classSummary));
  assert.deepEqual(paths.filter(path => path.includes('/analytics')), [`/api/v1/classrooms/${classId}/analytics`]);
  assert.ok(!JSON.stringify(page).includes('student_ids'));
  assert.ok(!JSON.stringify(page).includes('must-not-pass-through'));
  assert.ok(!JSON.stringify(page).includes('private_chat'));
});

test('Teacher analytics fails closed when Core cannot confirm current class assignment', async () => {
  const teacherId = '00000000-0000-4000-8000-000000000412';
  const paths: string[] = [];
  const fetcher = (async (input: RequestInfo | URL) => {
    const url = new URL(String(input), 'https://web.example'); paths.push(url.pathname);
    if (url.pathname === '/api/v1/auth/login') return Response.json({ token_type: 'bearer', access_token: 'access-test', expires_in: 900 });
    if (url.pathname === '/api/v1/users/me') return Response.json({ id: teacherId, email: 'teacher@example.com', username: null, school_id: classId, display_name: 'Giáo viên', roles: ['LECTURER'], status: 'ACTIVE' });
    return Response.json({ error: { code: 'NOT_FOUND', message: 'not found' } }, { status: 404 });
  }) as typeof fetch;
  const session = createLiveIdentitySession({ fetcher, onLost() {} });
  await session.identity.login({ email: 'teacher@example.com', password: 'password' });
  const port = createLiveIntelligencePort(session, async (): Promise<WorkspaceData> => ({
    kind: 'ready', classes: [],
  }));
  await assert.rejects(
    port.load('t.analytics', { classId }),
    (error: unknown) => error instanceof ApiError && error.status === 403,
  );
  assert.ok(!paths.includes(`/api/v1/classrooms/${classId}/analytics`));
});

test('Teacher aggregate propagates Learning authorization denial', async () => {
  const teacherId = '00000000-0000-4000-8000-000000000414';
  const fetcher = (async (input: RequestInfo | URL) => {
    const url = new URL(String(input), 'https://web.example');
    if (url.pathname === '/api/v1/auth/login') return Response.json({ token_type: 'bearer', access_token: 'access-test', expires_in: 900 });
    if (url.pathname === '/api/v1/users/me') return Response.json({ id: teacherId, email: 'teacher@example.com', username: null, school_id: classId, display_name: 'Giáo viên', roles: ['LECTURER'], status: 'ACTIVE' });
    if (url.pathname === `/api/v1/classrooms/${classId}/analytics`) return Response.json({ error: { code: 'FORBIDDEN', message: 'Forbidden' } }, { status: 403 });
    return Response.json({ error: { code: 'NOT_FOUND', message: 'not found' } }, { status: 404 });
  }) as typeof fetch;
  const session = createLiveIdentitySession({ fetcher, onLost() {} });
  await session.identity.login({ email: 'teacher@example.com', password: 'password' });
  const port = createLiveIntelligencePort(session, async (): Promise<WorkspaceData> => ({
    kind: 'ready', classes: [{ id: classId, code: '10A', name: 'Lớp 10A', status: 'ACTIVE', metadata: '', teachingRole: 'PRIMARY' }],
  }));
  await assert.rejects(
    port.load('t.analytics', { classId }),
    (error: unknown) => error instanceof ApiError && error.status === 403,
  );
});

test('Teacher aggregate preserves the no-evidence and unavailable-completion states', async () => {
  const teacherId = '00000000-0000-4000-8000-000000000413';
  const fetcher = (async (input: RequestInfo | URL) => {
    const url = new URL(String(input), 'https://web.example');
    if (url.pathname === '/api/v1/auth/login') return Response.json({ token_type: 'bearer', access_token: 'access-test', expires_in: 900 });
    if (url.pathname === '/api/v1/users/me') return Response.json({ id: teacherId, email: 'teacher@example.com', username: null, school_id: classId, display_name: 'Giáo viên', roles: ['LECTURER'], status: 'ACTIVE' });
    if (url.pathname === `/api/v1/classrooms/${classId}/analytics`) return Response.json({
      attempts: 0,
      published_attempts: 0,
      average_score_10: null,
      completion: null,
      completion_evidence: 'ASSIGNED_STUDENT_SNAPSHOT_UNAVAILABLE',
      evidence: 'INSUFFICIENT_DATA',
    });
    return Response.json({ error: { code: 'NOT_FOUND', message: 'not found' } }, { status: 404 });
  }) as typeof fetch;
  const session = createLiveIdentitySession({ fetcher, onLost() {} });
  await session.identity.login({ email: 'teacher@example.com', password: 'password' });
  const port = createLiveIntelligencePort(session, async (): Promise<WorkspaceData> => ({
    kind: 'ready', classes: [{ id: classId, code: '10A', name: 'Lớp 10A', status: 'ACTIVE', metadata: '', teachingRole: 'PRIMARY' }],
  }));
  const page = await port.load('t.analytics', { classId });
  assert.equal(page.kind, 'class-summary');
  if (page.kind !== 'class-summary') return;
  assert.equal(page.evidence, 'INSUFFICIENT_DATA');
  assert.equal(page.averageScore10, null);
  assert.equal(page.completion, null);
  assert.equal(page.attempts, 0);
  assert.equal(page.publishedAttempts, 0);
});
