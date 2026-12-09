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

function assignedTeacherCore(routeId: string, members: { id: string; displayName?: string }[] = []): WorkspaceData {
  if (routeId === 't.classes') return {
    kind: 'ready',
    classes: [{ id: classId, code: '10A', name: 'Lớp 10A', status: 'ACTIVE', metadata: '', teachingRole: 'PRIMARY' }],
  };
  if (routeId === 't.overview') return {
    kind: 'ready',
    classSummary: { id: classId, code: '10A', name: 'Lớp 10A', status: 'ACTIVE', metadata: '', teachingRole: 'PRIMARY' },
    classMembers: members,
  };
  return { kind: 'unavailable', message: 'not found' };
}

test('student progress consumes own Learning evidence and marks topics insufficient without inventing weak areas', async () => {
  let target = '';
  const fetcher = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), 'https://web.example');
    if (url.pathname.endsWith('/analytics/me')) target = `${url.pathname}${url.search}`;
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

test('student recommendations preserve Practice and official streams and validate 3-question score bands', async () => {
  const paths: string[] = [];
  const recommendations = [
    { topic: 'Số học', source_type: 'PRACTICE', distinct_question_count: 3, evidence_status: 'AVAILABLE', score_percent: '59.996', action: 'REVIEW' },
    { topic: 'Hình học', source_type: 'PRACTICE', distinct_question_count: 3, evidence_status: 'AVAILABLE', score_percent: '60', action: 'REINFORCE' },
    { topic: 'Đại số', source_type: 'OFFICIAL', distinct_question_count: 3, evidence_status: 'AVAILABLE', score_percent: '80', action: 'REINFORCE' },
    { topic: 'Tỉ lệ', source_type: 'OFFICIAL', distinct_question_count: 3, evidence_status: 'AVAILABLE', score_percent: '80.001', action: 'ADVANCED' },
    { topic: 'Đo lường', source_type: 'PRACTICE', distinct_question_count: 2, evidence_status: 'INSUFFICIENT_DATA', score_percent: null, action: null },
  ];
  const fetcher = (async (input: RequestInfo | URL) => {
    const url = new URL(String(input), 'https://web.example'); paths.push(url.pathname);
    if (url.pathname === '/api/v1/auth/login') return Response.json({ token_type: 'bearer', access_token: 'access-test', expires_in: 900 });
    if (url.pathname === '/api/v1/users/me') return Response.json({ id: userId, email: 'student@example.com', username: null, school_id: classId, display_name: 'Học sinh', roles: ['STUDENT'], status: 'ACTIVE' });
    if (url.pathname === `/api/v1/classrooms/${classId}/analytics/me`) return Response.json({ classroom_id: classId, user_id: userId, server_now: serverNow, from_at: '2026-11-01T00:00:00Z', as_of: serverNow, truncated: false, evidence_status: 'INSUFFICIENT_DATA', topics: [], recommendations: [], evidence: [] });
    if (url.pathname === `/api/v1/classrooms/${classId}/recommendations/me`) return Response.json({ as_of: serverNow, window_start: '2026-10-26T10:00:00Z', window_days: 30, evidence_status: 'AVAILABLE', items: recommendations, student_ids: ['must-not-pass-through'] });
    return Response.json({ error: { code: 'NOT_FOUND', message: 'not found' } }, { status: 404 });
  }) as typeof fetch;
  const session = createLiveIdentitySession({ fetcher, onLost() {} });
  await session.identity.login({ email: 'student@example.com', password: 'password' });
  const port = createLiveIntelligencePort(session, async (): Promise<WorkspaceData> => ({
    kind: 'ready', classSummary: { id: classId, code: '10A', name: 'Lớp 10A', status: 'ACTIVE', metadata: '' },
  }));
  const page = await port.load('s.progress', { classId });
  assert.equal(page.kind, 'student');
  if (page.kind !== 'student') return;
  assert.equal(page.recommendations.status, 'AVAILABLE');
  if (page.recommendations.status !== 'AVAILABLE') return;
  const practice = page.recommendations.items.filter(item => item.sourceType === 'PRACTICE');
  const official = page.recommendations.items.filter(item => item.sourceType === 'OFFICIAL');
  assert.deepEqual(practice.map(item => item.action), ['REVIEW', 'REINFORCE', null]);
  assert.equal(practice[0].scorePercent, '59.996');
  assert.deepEqual(official.map(item => item.action), ['REINFORCE', 'ADVANCED']);
  assert.equal(official[1].scorePercent, '80.001');
  assert.equal(practice[2].evidenceStatus, 'INSUFFICIENT_DATA');
  assert.equal(page.recommendations.windowDays, 30);
  assert.deepEqual(paths.filter(path => path.includes('/recommendations/')), [`/api/v1/classrooms/${classId}/recommendations/me`]);
  assert.ok(!JSON.stringify(page.recommendations).includes('must-not-pass-through'));
});

test('insufficient or unavailable recommendations never produce a conclusion', async () => {
  let recommendationResponse: Response | null = Response.json({
    as_of: serverNow,
    window_start: '2026-10-26T10:00:00Z',
    window_days: 30,
    evidence_status: 'INSUFFICIENT_DATA',
    items: [{ topic: 'Số học', source_type: 'OFFICIAL', distinct_question_count: 2, evidence_status: 'INSUFFICIENT_DATA', score_percent: null, action: null }],
  });
  const fetcher = (async (input: RequestInfo | URL) => {
    const url = new URL(String(input), 'https://web.example');
    if (url.pathname === '/api/v1/auth/login') return Response.json({ token_type: 'bearer', access_token: 'access-test', expires_in: 900 });
    if (url.pathname === '/api/v1/users/me') return Response.json({ id: userId, email: 'student@example.com', username: null, school_id: classId, display_name: 'Học sinh', roles: ['STUDENT'], status: 'ACTIVE' });
    if (url.pathname === `/api/v1/classrooms/${classId}/analytics/me`) return Response.json({ classroom_id: classId, user_id: userId, server_now: serverNow, from_at: '2026-11-01T00:00:00Z', as_of: serverNow, truncated: false, evidence_status: 'INSUFFICIENT_DATA', topics: [], recommendations: [], evidence: [] });
    if (url.pathname === `/api/v1/classrooms/${classId}/recommendations/me`) return recommendationResponse ?? Response.json({ error: { code: 'SERVICE_UNAVAILABLE', message: 'unavailable' } }, { status: 503 });
    return Response.json({ error: { code: 'NOT_FOUND', message: 'not found' } }, { status: 404 });
  }) as typeof fetch;
  const session = createLiveIdentitySession({ fetcher, onLost() {} });
  await session.identity.login({ email: 'student@example.com', password: 'password' });
  const port = createLiveIntelligencePort(session, async (): Promise<WorkspaceData> => ({
    kind: 'ready', classSummary: { id: classId, code: '10A', name: 'Lớp 10A', status: 'ACTIVE', metadata: '' },
  }));
  const page = await port.load('s.progress', { classId });
  assert.equal(page.kind, 'student');
  if (page.kind !== 'student') return;
  assert.equal(page.recommendations.status, 'INSUFFICIENT_DATA');
  if (page.recommendations.status !== 'INSUFFICIENT_DATA') return;
  assert.equal(page.recommendations.items[0].action, null);
  recommendationResponse = null;
  const unavailable = await port.load('s.progress', { classId });
  assert.equal(unavailable.kind, 'student');
  if (unavailable.kind === 'student') assert.equal(unavailable.recommendations.status, 'UNAVAILABLE');
});

test('Admin school reports display only Learning aggregate fields and require Admin role', async () => {
  const adminId = '00000000-0000-4000-8000-000000000418';
  const paths: string[] = [];
  const fetcher = (async (input: RequestInfo | URL) => {
    const url = new URL(String(input), 'https://web.example'); paths.push(url.pathname);
    if (url.pathname === '/api/v1/auth/login') return Response.json({ token_type: 'bearer', access_token: 'access-test', expires_in: 900 });
    if (url.pathname === '/api/v1/users/me') return Response.json({ id: adminId, email: 'admin@example.com', username: null, school_id: classId, display_name: 'Admin', roles: ['ADMIN'], status: 'ACTIVE' });
    if (url.pathname === '/api/v1/analytics/school') return Response.json({ as_of: serverNow, class_count: 8, attempts: 120, published_attempts: 90, average_score_10: '8.25', evidence_status: 'AVAILABLE', student_ids: ['must-not-pass-through'], student_names: ['Private'] });
    return Response.json({ error: { code: 'NOT_FOUND', message: 'not found' } }, { status: 404 });
  }) as typeof fetch;
  const session = createLiveIdentitySession({ fetcher, onLost() {} });
  await session.identity.login({ email: 'admin@example.com', password: 'password' });
  const port = createLiveIntelligencePort(session);
  const page = await port.load('a.reports', {});
  assert.equal(page.kind, 'reports');
  if (page.kind !== 'reports') return;
  assert.equal(page.schoolSummary?.classCount, 8);
  assert.equal(page.schoolSummary?.attempts, 120);
  assert.equal(page.schoolSummary?.averageScore10, 8.25);
  assert.deepEqual(page.classes, []);
  assert.deepEqual(paths.filter(path => path.includes('/analytics')), ['/api/v1/analytics/school']);
  assert.ok(!JSON.stringify(page.schoolSummary).includes('must-not-pass-through'));

  const nonAdmin = createLiveIdentitySession({ fetcher: (async (input: RequestInfo | URL) => {
    const url = new URL(String(input), 'https://web.example');
    if (url.pathname === '/api/v1/auth/login') return Response.json({ token_type: 'bearer', access_token: 'access-test', expires_in: 900 });
    if (url.pathname === '/api/v1/users/me') return Response.json({ id: userId, email: 'student@example.com', username: null, school_id: classId, display_name: 'Student', roles: ['STUDENT'], status: 'ACTIVE' });
    return Response.json({ error: { code: 'NOT_FOUND', message: 'not found' } }, { status: 404 });
  }) as typeof fetch, onLost() {} });
  await nonAdmin.identity.login({ email: 'student@example.com', password: 'password' });
  const denied = createLiveIntelligencePort(nonAdmin);
  await assert.rejects(denied.load('a.reports', {}), (error: unknown) => error instanceof ApiError && error.status === 403);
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
  const coreRoutes: string[] = [];
  const loadCore = async (routeId: string): Promise<WorkspaceData> => {
    coreRoutes.push(routeId);
    return assignedTeacherCore(routeId, [{ id: userId, displayName: 'Học sinh' }]);
  };
  const port = createLiveIntelligencePort(session, loadCore);
  const page = await port.load('t.analytics', { classId });
  assert.deepEqual(coreRoutes, ['t.classes', 't.overview']);
  assert.equal(page.kind, 'class-summary');
  if (page.kind !== 'class-summary') return;
  assert.equal(page.classSummary.name, 'Lớp 10A');
  assert.equal(page.attempts, 4);
  assert.equal(page.publishedAttempts, 2);
  assert.equal(page.averageScore10, 8.25);
  assert.equal(page.completion, null);
  assert.equal(page.completionEvidence, 'ASSIGNED_STUDENT_SNAPSHOT_UNAVAILABLE');
  assert.deepEqual(page.students, [{ id: userId, name: 'Học sinh' }]);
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
  const port = createLiveIntelligencePort(session, async (routeId): Promise<WorkspaceData> => assignedTeacherCore(routeId));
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
  const port = createLiveIntelligencePort(session, async (routeId): Promise<WorkspaceData> => assignedTeacherCore(routeId));
  const page = await port.load('t.analytics', { classId });
  assert.equal(page.kind, 'class-summary');
  if (page.kind !== 'class-summary') return;
  assert.equal(page.evidence, 'INSUFFICIENT_DATA');
  assert.equal(page.averageScore10, null);
  assert.equal(page.completion, null);
  assert.equal(page.attempts, 0);
  assert.equal(page.publishedAttempts, 0);
});

test('Teacher individual analytics requires the active Core roster and only maps the requested student', async () => {
  const teacherId = '00000000-0000-4000-8000-000000000415';
  const studentId = '00000000-0000-4000-8000-000000000416';
  const otherStudentId = '00000000-0000-4000-8000-000000000417';
  const paths: string[] = [];
  const fetcher = (async (input: RequestInfo | URL) => {
    const url = new URL(String(input), 'https://web.example'); paths.push(`${url.pathname}${url.search}`);
    if (url.pathname === '/api/v1/auth/login') return Response.json({ token_type: 'bearer', access_token: 'access-test', expires_in: 900 });
    if (url.pathname === '/api/v1/users/me') return Response.json({ id: teacherId, email: 'teacher@example.com', username: null, school_id: classId, display_name: 'Giáo viên', roles: ['LECTURER'], status: 'ACTIVE' });
    if (url.pathname === `/api/v1/classrooms/${classId}/analytics/students/${studentId}`) return Response.json({
      classroom_id: classId,
      user_id: studentId,
      server_now: serverNow,
      from_at: '2026-11-01T00:00:00Z',
      as_of: serverNow,
      truncated: false,
      evidence_status: 'AVAILABLE',
      topics: [{ topic: 'Số học', count: 1, independent_resource_count: 1, conclusion: 'INSUFFICIENT_DATA' }],
      recommendations: [],
      evidence: [{ id: attemptId, attempt_id: attemptId, assignment_id: assignmentId, kind: 'ASSESSMENT', resource_id: assignmentId, title: 'Kiểm tra', topic: 'Số học', occurred_at: '2026-11-20T00:00:00Z', grade_version: 1, score: '8.50', max_score: '10' }],
      student_ids: ['must-not-pass-through'],
      private_chat: 'must-not-pass-through',
    });
    return Response.json({ error: { code: 'NOT_FOUND', message: 'not found' } }, { status: 404 });
  }) as typeof fetch;
  const session = createLiveIdentitySession({ fetcher, onLost() {} });
  await session.identity.login({ email: 'teacher@example.com', password: 'password' });
  const coreRoutes: string[] = [];
  let activeMembers = [{ id: studentId, displayName: 'Học sinh A' }];
  const port = createLiveIntelligencePort(session, async (routeId): Promise<WorkspaceData> => {
    coreRoutes.push(routeId);
    return assignedTeacherCore(routeId, activeMembers);
  });
  const page = await port.load('t.studentAnalytics', { classId, studentId }, { from: '2026-11-01T00:00:00Z', asOf: serverNow });
  assert.deepEqual(coreRoutes, ['t.classes', 't.overview']);
  assert.equal(paths.at(-1), `/api/v1/classrooms/${classId}/analytics/students/${studentId}?from_at=2026-11-01T00%3A00%3A00Z&as_of=${encodeURIComponent(serverNow)}`);
  assert.equal(page.kind, 'student');
  if (page.kind !== 'student') return;
  assert.equal(page.studentId, studentId);
  assert.equal(page.studentName, 'Học sinh A');
  assert.equal(page.evidence.length, 1);
  assert.equal(page.evidence[0].studentId, studentId);
  assert.equal(page.evidence[0].score, 8.5);
  assert.equal(page.topics[0].conclusion, 'INSUFFICIENT_DATA');
  assert.ok(!JSON.stringify(page).includes('must-not-pass-through'));

  activeMembers = [{ id: otherStudentId, displayName: 'Học sinh khác' }];
  await assert.rejects(
    port.load('t.studentAnalytics', { classId, studentId }),
    (error: unknown) => error instanceof ApiError && error.status === 403,
  );
  assert.equal(paths.filter(path => path.includes('/analytics/students/')).length, 1);
});
