import test from 'node:test';
import assert from 'node:assert/strict';
import { withTeacherActivitiesWorkspace } from '../src/lib/data/live-teacher-activities';
import type { ClassSummary, WorkspaceData } from '../src/lib/domain';

const classSummary = { id: 'class-1', name: 'Toán 6A-P6-DEMO' } as ClassSummary;
const base = { kind: 'ready', classSummary, pendingCapabilities: ['Learning'] } as WorkspaceData;

test('Teacher activities workspace is composed from a Core-authorized class and roster', () => {
  const result = withTeacherActivitiesWorkspace(base, classSummary.id, [
    classSummary,
    { id: 'class-2', name: 'Toán 6B' } as ClassSummary,
  ]);

  assert.equal(result.kind, 'ready');
  if (result.kind !== 'ready') return;
  assert.deepEqual(result.teacherActivities, {
    classId: classSummary.id,
    className: classSummary.name,
    classSummary,
    activities: [],
    teacherRoleLabel: 'Giáo viên được phân công',
    assignedClasses: [
      { id: 'class-1', name: 'Toán 6A-P6-DEMO', isCurrent: true },
      { id: 'class-2', name: 'Toán 6B', isCurrent: false },
    ],
  });
});

test('Teacher activities workspace does not attach data to a different or unavailable class', () => {
  const mismatched = withTeacherActivitiesWorkspace(base, 'other-class', []);
  assert.equal(mismatched.kind, 'ready');
  if (mismatched.kind === 'ready') assert.equal(mismatched.teacherActivities, undefined);
  const unavailable = { kind: 'unavailable', message: 'denied' } as WorkspaceData;
  assert.deepEqual(withTeacherActivitiesWorkspace(unavailable, classSummary.id, []), unavailable);
});
