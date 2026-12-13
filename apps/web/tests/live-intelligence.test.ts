import test from 'node:test';
import assert from 'node:assert/strict';
import { createLiveIdentitySession } from '../src/lib/data/live-identity';
import { createLiveCore } from '../src/lib/data/live-core';
import { createLiveIntelligencePort } from '../src/lib/data/live-intelligence';

const classId = '00000000-0000-4000-8000-000000000009';
const teacherId = '00000000-0000-4000-8000-000000000002';
const studentId = '00000000-0000-4000-8000-000000000003';

function harness() {
  const calls: string[] = [];
  const actor = {
    id: teacherId, email: 'teacher@example.edu', username: null, school_id: '00000000-0000-4000-8000-000000000010',
    display_name: 'Giáo viên', roles: ['LECTURER'], status: 'ACTIVE', revision: 1,
    created_at: '2026-10-01T00:00:00Z', email_verified: true, activation_required: false,
    last_admin: false, invitation_expires_at: null, invitation_delivery_status: null,
  };
  const fetcher = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), 'https://web.example');
    calls.push(`${init?.method ?? 'GET'} ${url.pathname}`);
    if (url.pathname === '/api/v1/auth/login') return Response.json({ token_type: 'bearer', access_token: 'test-access', expires_in: 900 });
    if (url.pathname === '/api/v1/auth/logout') return new Response(null, { status: 204 });
    if (url.pathname === '/api/v1/users/me') return Response.json(actor);
    if (url.pathname === `/api/v1/classes/${classId}`) return Response.json({
      id: classId, school_id: actor.school_id, academic_year_id: '00000000-0000-4000-8000-000000000011',
      semester_id: '00000000-0000-4000-8000-000000000012', course_id: '00000000-0000-4000-8000-000000000013',
      homeroom_class_id: null, name: 'Toán 9A', grade_level: 9, enrollment_mode: 'AUTO', status: 'ACTIVE',
      version: 1, teaching_role: 'PRIMARY', primary_teacher_name: 'Giáo viên',
    });
    if (url.pathname === `/api/v1/classes/${classId}/members`) return Response.json([{
      student_id: studentId, student_display_name: 'Học sinh', id: '00000000-0000-4000-8000-000000000014',
      class_id: classId, source: 'AUTO', status: 'ACTIVE', joined_at: '2026-10-01T00:00:00Z', ended_at: null,
    }]);
    if (url.pathname === `/api/learning/v1/classes/${classId}/analytics`) return Response.json({
      classroom_id: classId, from_at: '2026-11-01T00:00:00Z', as_of: '2026-12-01T00:00:00Z',
      attempts: 1, published_attempts: 1, average_score_10: '8.5', evidence_status: 'AVAILABLE',
      completion: null, completion_evidence: 'ASSIGNED_STUDENT_SNAPSHOT_UNAVAILABLE',
      activities: [{ resource_id: '00000000-0000-4000-8000-000000000020', kind: 'ASSESSMENT', title: 'Bài 1', count: 1, distinct_students: 1, mean_score: '8.5', maximum: 10, distribution: [{ label: '8–10', count: 1 }] }],
      students: [{ id: studentId, name: 'Học sinh', official_results: 1, practice_attempts: 0 }],
      topics: [{ topic: 'Đại số', count: 1, independent_resource_count: 1, conclusion: 'INSUFFICIENT_DATA' }],
      tutor: { available: false, minimum_participants: 5, total_participants: null, topics: [], message: 'Chưa đủ dữ liệu.' },
      truncated: false,
    });
    return Response.json({ error: { code: 'NOT_FOUND', message: 'not found' } }, { status: 404 });
  }) as typeof fetch;
  const session = createLiveIdentitySession({ fetcher, onLost() {} });
  return { session, calls };
}

test('live teacher analytics uses the authenticated Learning route and current Core roster', async () => {
  const h = harness();
  await h.session.identity.login({ email: 'teacher@example.edu', password: 'test-password' });
  const page = await createLiveIntelligencePort(h.session, createLiveCore(h.session)).load('t.analytics', { classId });

  assert.equal(page.kind, 'class');
  if (page.kind !== 'class') return;
  assert.equal(page.rosterCount, 1);
  assert.equal(page.students[0]?.id, studentId);
  assert.equal(page.activities[0]?.meanScore, 8.5);
  assert.ok(h.calls.includes(`GET /api/learning/v1/classes/${classId}/analytics`));
});

test('live teacher analytics denies a target student outside the current roster before Learning read', async () => {
  const h = harness();
  await h.session.identity.login({ email: 'teacher@example.edu', password: 'test-password' });
  await assert.rejects(
    () => createLiveIntelligencePort(h.session, createLiveCore(h.session)).load('t.studentAnalytics', { classId, studentId: teacherId }),
    error => error instanceof Error && 'status' in error && error.status === 403,
  );
  assert.equal(h.calls.some(path => path.includes('/api/learning/v1/classes/')), false);
});
