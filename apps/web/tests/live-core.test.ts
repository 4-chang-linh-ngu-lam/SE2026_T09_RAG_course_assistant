import test from 'node:test';
import assert from 'node:assert/strict';
import { createLiveCore } from '../src/lib/data/live-core';
import { createLiveIdentitySession } from '../src/lib/data/live-identity';

const actorId = '00000000-0000-4000-8000-000000000001';
const classId = '00000000-0000-4000-8000-000000000002';
const postId = '00000000-0000-4000-8000-000000000003';

function harness(role: 'STUDENT' | 'LECTURER' = 'STUDENT', notifications: unknown[] = []) {
  const calls: { path: string; method: string; authorization: string | null }[] = [];
  const fetcher = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), 'https://web.example');
    const method = String(init?.method ?? 'GET');
    const headers = new Headers(init?.headers);
    calls.push({ path: `${url.pathname}${url.search}`, method, authorization: headers.get('Authorization') });
    if (url.pathname === '/api/v1/auth/login') return Response.json({ token_type: 'bearer', access_token: 'access-test', expires_in: 900 });
    if (url.pathname === '/api/v1/users/me') return Response.json({ id: actorId, email: 'student@example.com', username: null, school_id: '00000000-0000-4000-8000-000000000004', display_name: 'Học sinh', roles: [role], status: 'ACTIVE' });
    if (url.pathname === '/api/v1/classes') return Response.json({ items: [{ id: classId, school_id: '00000000-0000-4000-8000-000000000004', academic_year_id: '00000000-0000-4000-8000-000000000005', semester_id: '00000000-0000-4000-8000-000000000006', course_id: '00000000-0000-4000-8000-000000000007', homeroom_class_id: null, name: 'Toán 9A', grade_level: 9, enrollment_mode: 'AUTO', status: 'ACTIVE', version: 1, teaching_role: role === 'LECTURER' ? 'PRIMARY' : null }], next_cursor: null });
    if (url.pathname === `/api/v1/classes/${classId}`) return Response.json({ id: classId, school_id: '00000000-0000-4000-8000-000000000004', academic_year_id: '00000000-0000-4000-8000-000000000005', semester_id: '00000000-0000-4000-8000-000000000006', course_id: '00000000-0000-4000-8000-000000000007', homeroom_class_id: null, name: 'Toán 9A', grade_level: 9, enrollment_mode: 'AUTO', status: 'ACTIVE', version: 1, teaching_role: role === 'LECTURER' ? 'PRIMARY' : null, student_count: 20, primary_teacher_name: 'Teacher A' });
    if (url.pathname.endsWith('/members')) return Response.json([{student_id: actorId, student_display_name: 'Student A'}]);
    if (url.pathname.endsWith('/calendar')) return Response.json({items: [], next_cursor: null});
    if (url.pathname === `/api/v1/classes/${classId}/posts`) return Response.json({ items: [{ id: postId, class_id: classId, author: { id: actorId, display_name: 'Học sinh' }, body: 'Bài viết thật từ Core', created_at: '2026-10-28T10:00:00Z', updated_at: '2026-10-28T10:00:00Z', comment_count: 1 }], next_cursor: null });
    if (url.pathname === `/api/v1/classes/${classId}/posts/${postId}/comments`) return Response.json({ items: [{ id: '00000000-0000-4000-8000-000000000008', post_id: postId, author: { id: actorId, display_name: 'Học sinh' }, body: 'Bình luận Core', created_at: '2026-10-28T10:01:00Z', updated_at: '2026-10-28T10:01:00Z' }], next_cursor: null });
    if (url.pathname === '/api/v1/notifications') return Response.json({ items: notifications, unread_count: 7, next_cursor: null });
    if (url.pathname === '/api/v1/notifications/read-all' && method === 'POST') return new Response(null, { status: 204 });
    return Response.json({ error: { code: 'NOT_FOUND', message: 'not found' } }, { status: 404 });
  }) as typeof fetch;
  const session = createLiveIdentitySession({ fetcher, onLost() {} });
  return { session, core: createLiveCore(session), calls };
}

test('live workspace decodes class feed and comments from documented Core operations', async () => {
  const { session, core, calls } = harness();
  await session.identity.login({ email: 'student@example.com', password: 'test-password' });
  const result = await core.workspace.load('s.feed', { classId });
  assert.equal(result.kind, 'ready');
  if (result.kind !== 'ready') return;
  assert.equal(result.classSummary?.name, 'Toán 9A');
  assert.equal(result.feedPosts?.[0].content, 'Bài viết thật từ Core');
  assert.equal(result.feedPosts?.[0].authorRole, undefined);
  assert.equal(result.feedPosts?.[0].canEdit, true);
  assert.equal(result.feedPosts?.[0].commentCount, 1);
  assert.equal(result.feedPosts?.[0].commentsLoaded, false);
  assert.equal(result.feedPosts?.[0].comments.length, 0);
  assert.equal(calls.some(call => call.path.includes('/comments')), false);
  const commentsPage = await core.social.listComments(classId, postId);
  assert.equal(commentsPage.items[0].content, 'Bình luận Core');
  assert.ok(calls.every(call => call.method === 'POST' || call.authorization === 'Bearer access-test'));
});

test('teacher workspaces limit mixed Admin/Lecturer accounts to currently assigned classes', async () => {
  const assignedClassId = classId;
  const unassignedClassId = '00000000-0000-4000-8000-000000000009';
  const socialClassIds: string[] = [];
  const actor = { id: actorId, email: 'admin@example.com', username: null, school_id: '00000000-0000-4000-8000-000000000004', display_name: 'Admin & teacher', roles: ['ADMIN', 'LECTURER'], status: 'ACTIVE' };
  const classRow = (id: string, name: string, teachingRole: 'PRIMARY' | 'ASSISTING' | null) => ({
    id, school_id: actor.school_id, academic_year_id: '00000000-0000-4000-8000-000000000005', semester_id: '00000000-0000-4000-8000-000000000006', course_id: '00000000-0000-4000-8000-000000000007', homeroom_class_id: null, name, grade_level: 9, enrollment_mode: 'AUTO', status: 'ACTIVE', version: 1, teaching_role: teachingRole,
  });
  const fetcher = (async (input: RequestInfo | URL) => {
    const url = new URL(String(input), 'https://web.example');
    if (url.pathname === '/api/v1/auth/login') return Response.json({ token_type: 'bearer', access_token: 'access-test', expires_in: 900 });
    if (url.pathname === '/api/v1/users/me') return Response.json(actor);
    if (url.pathname === '/api/v1/classes') return Response.json({ items: [classRow(assignedClassId, 'Toán 9A', 'PRIMARY'), classRow(unassignedClassId, 'Văn 9B', null)], next_cursor: null });
    if (url.pathname.endsWith('/members')) return Response.json([]);
    if (url.pathname.endsWith('/calendar') || url.pathname.endsWith('/posts')) {
      const pathClassId = url.pathname.split('/')[4];
      socialClassIds.push(pathClassId);
      if (pathClassId === unassignedClassId) return Response.json({ error: { code: 'NOT_FOUND', message: 'not found' } }, { status: 404 });
      return Response.json({ items: [], next_cursor: null });
    }
    return Response.json({ error: { code: 'NOT_FOUND', message: 'not found' } }, { status: 404 });
  }) as typeof fetch;
  const session = createLiveIdentitySession({ fetcher, onLost() {} });
  await session.identity.login({ email: 'admin@example.com', password: 'test-password' });
  const core = createLiveCore(session);

  const home = await core.workspace.load('t.home', {});
  assert.equal(home.kind, 'ready');
  if (home.kind !== 'ready') return;
  assert.deepEqual(home.classes?.map(klass => klass.id), [assignedClassId]);
  assert.deepEqual(home.teacherHome?.assignedClasses.map(klass => klass.id), [assignedClassId]);
  assert.deepEqual(socialClassIds, [assignedClassId, assignedClassId]);

  const list = await core.workspace.load('t.classes', {});
  assert.equal(list.kind, 'ready');
  if (list.kind === 'ready') assert.deepEqual(list.classes?.map(klass => klass.id), [assignedClassId]);
});

test('teacher dashboard includes own posts instead of claiming there are no recent posts', async () => {
  const { session, core } = harness('LECTURER');
  await session.identity.login({ email: 'teacher@example.com', password: 'test-password' });
  const result = await core.workspace.load('t.home', {});
  assert.equal(result.kind, 'ready');
  if (result.kind === 'ready') assert.equal(result.teacherHome?.recentDiscussions[0]?.id, postId);
});

test('class overview reads the same latest post as feed and exposes teacher roster', async () => {
  const { session, core } = harness('LECTURER');
  await session.identity.login({ email: 'teacher@example.com', password: 'test-password' });
  const result = await core.workspace.load('t.overview', { classId });
  assert.equal(result.kind, 'ready');
  if (result.kind !== 'ready') return;
  assert.equal(result.classOverview?.announcement?.id, postId);
  assert.equal(result.classSummary?.studentCount, 20);
  assert.equal(result.classSummary?.teacherName, 'Teacher A');
  assert.deepEqual(result.classMembers, [{ id: actorId, displayName: 'Student A' }]);
});

test('live notification workspace preserves Core unread count and read-all uses the real endpoint', async () => {
  const { session, core, calls } = harness();
  await session.identity.login({ email: 'student@example.com', password: 'test-password' });
  const result = await core.workspace.load('account.notifications', {});
  assert.equal(result.kind, 'ready');
  if (result.kind !== 'ready') return;
  assert.equal(result.notificationUnreadCount, 7);
  await core.notifications.markAllAsRead();
  assert.ok(calls.some(call => call.path.startsWith('/api/v1/notifications/read-all') && call.method === 'POST'));
});

test('live notification workspace consumes all Core pages and retains the total unread count', async () => {
  const pages: string[] = [];
  const fetcher = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), 'https://web.example');
    const method = String(init?.method ?? 'GET');
    const headers = new Headers(init?.headers);
    if (url.pathname === '/api/v1/auth/login') return Response.json({ token_type: 'bearer', access_token: 'access-test', expires_in: 900 });
    if (url.pathname === '/api/v1/users/me') return Response.json({ id: actorId, email: 'student@example.com', username: null, school_id: '00000000-0000-4000-8000-000000000004', display_name: 'Học sinh', roles: ['STUDENT'], status: 'ACTIVE' });
    if (url.pathname === '/api/v1/classes') return Response.json({ items: [], next_cursor: null });
    if (url.pathname === '/api/v1/notifications') {
      const cursor = url.searchParams.get('cursor') ?? '';
      pages.push(cursor);
      const item = (id: string) => ({ id, type: 'UNKNOWN_EVENT', payload_json: {}, read: false, created_at: '2026-10-29T10:00:00Z' });
      return cursor
        ? Response.json({ items: [item('00000000-0000-4000-8000-000000000013')], unread_count: 3, next_cursor: null })
        : Response.json({ items: [item('00000000-0000-4000-8000-000000000014')], unread_count: 3, next_cursor: 'cursor-2' });
    }
    if (method === 'POST') return new Response(null, { status: 204 });
    return Response.json({ error: { code: 'NOT_FOUND', message: 'not found' } }, { status: 404 });
  }) as typeof fetch;
  const session = createLiveIdentitySession({ fetcher, onLost() {} });
  await session.identity.login({ email: 'student@example.com', password: 'test-password' });
  const core = createLiveCore(session);
  const result = await core.workspace.load('account.notifications', {});
  assert.equal(result.kind, 'ready');
  if (result.kind !== 'ready') return;
  assert.equal(result.notifications?.length, 2);
  assert.equal(result.notificationUnreadCount, 3);
  assert.deepEqual(pages, ['', 'cursor-2']);
});

test('live notification workspace decodes Learning events with role-specific links', async () => {
  const cases = [
    ['STUDENT', 'ASSESSMENT_RESULT_RELEASED', 'assessment_attempt', 'Đã công bố kết quả kiểm tra', `/student/classes/${classId}/assessments`],
    ['LECTURER', 'GRADE_PROPOSAL_PENDING', 'grade_revision', 'Đề xuất điều chỉnh điểm đang chờ duyệt', `/teacher/classes/${classId}/grading`],
    ['STUDENT', 'APPEAL_RESOLVED', 'appeal', 'Yêu cầu phúc khảo đã được giải quyết', `/student/classes/${classId}/assessments`],
    ['STUDENT', 'ASSIGNMENT_GRADED', 'assignment_submission', 'Bài tập đã được chấm điểm', `/student/classes/${classId}/assignments`],
    ['LECTURER', 'APPEAL_CREATED', 'appeal', 'Có yêu cầu phúc khảo mới từ học sinh', `/teacher/classes/${classId}/appeals/${postId}`],
    ['STUDENT', 'GRADE_REVISION_APPROVED', 'grade_revision', 'Điểm số của bạn đã được cập nhật', `/student/classes/${classId}/progress`],
    ['LECTURER', 'ASSESSMENT_APPROVAL_PENDING', 'assessment', 'Có đề kiểm tra đang chờ duyệt công bố', `/teacher/classes/${classId}/assessments/${postId}/review`],
    ['LECTURER', 'ASSESSMENT_APPROVAL_REJECTED', 'assessment', 'Đề kiểm tra cần chỉnh sửa lại', `/teacher/classes/${classId}/assessments/${postId}/edit`],
    ['STUDENT', 'PRACTICE_PUBLISHED', 'activity', 'Có bài luyện tập mới trong lớp', `/student/classes/${classId}/practice`],
    ['STUDENT', 'ASSIGNMENT_DEADLINE_EXTENDED', 'activity', 'Hạn nộp bài tập của bạn đã được gia hạn', `/student/classes/${classId}/assignments/${postId}`],
  ] as const;
  for (const [role, type, resourceType, title, targetHref] of cases) {
    const item = {
      id: '00000000-0000-4000-8000-000000000013', type, read: false,
      payload_json: { class_id: classId, resource_type: resourceType, resource_id: postId, event_id: postId, schema_version: 2 },
      created_at: '2026-10-29T10:00:00Z',
    };
    const { session, core } = harness(role, [item]);
    await session.identity.login({ email: 'actor@example.com', password: 'test-password' });
    const result = await core.workspace.load('account.notifications', {});
    assert.equal(result.kind, 'ready');
    if (result.kind !== 'ready') return;
    assert.equal(result.notifications?.[0].title, title);
    assert.equal(result.notifications?.[0].targetHref, targetHref);
  }
});

test('live notifications.listPage forwards filters and decodes Core calendar/class events', async () => {
  const { session, core, calls } = harness('STUDENT', [
    {
      id: '00000000-0000-4000-8000-000000000021',
      type: 'CALENDAR_EVENT_CHANGED',
      read: false,
      payload_json: { class_id: classId, calendar_event_id: postId, author_id: actorId, action: 'CREATED', event_id: postId, schema_version: 2 },
      created_at: '2026-10-29T10:00:00Z',
    },
    {
      id: '00000000-0000-4000-8000-000000000022',
      type: 'CLASS_STATUS_CHANGED',
      read: true,
      payload_json: { class_id: classId, version: 2, status: 'ARCHIVED', event_id: postId, schema_version: 2 },
      created_at: '2026-10-29T09:00:00Z',
    },
  ]);
  await session.identity.login({ email: 'student@example.com', password: 'test-password' });
  const page = await core.notifications.listPage({ limit: 8, unreadOnly: true, classId, type: 'CALENDAR_EVENT_CHANGED' });
  assert.equal(page.unreadCount, 7);
  assert.equal(page.items[0].title, 'Lịch lớp có sự kiện mới');
  assert.equal(page.items[0].targetHref, `/student/classes/${classId}/calendar`);
  assert.equal(page.items[1].title, 'Lớp học đã được lưu trữ');
  assert.equal(page.items[1].targetHref, `/student/history/classes/${classId}`);
  const notifCall = calls.find(call => call.path.startsWith('/api/v1/notifications?'));
  assert.ok(notifCall?.path.includes('unread_only=true'));
  assert.ok(notifCall?.path.includes(`class_id=${classId}`));
  assert.ok(notifCall?.path.includes('type=CALENDAR_EVENT_CHANGED'));
});
