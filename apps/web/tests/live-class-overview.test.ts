import test from 'node:test';
import assert from 'node:assert/strict';
import { enrichLiveClassOverview } from '../src/lib/data/live-class-overview';
import type { AssessmentLoad, AssessmentSummary } from '../src/lib/assessment';
import type { ClassSummary, DocumentItem, PracticeActivity, WorkspaceData } from '../src/lib/domain';

const classId = '00000000-0000-4000-8000-000000000002';
const classSummary = { id: classId, name: 'Toán 6A-P6-DEMO' } as ClassSummary;
const base = {
  kind: 'ready',
  classSummary,
  pendingCapabilities: ['Class history', 'Document', 'Learning', 'AI Tutor'],
  classOverview: { summary: classSummary, recentMaterials: [], upcomingActivities: [] },
} as WorkspaceData;

function summary(id: string, activityType: 'ASSIGNMENT' | 'ASSESSMENT'): AssessmentSummary {
  return {
    id, activityType, title: `Hoạt động ${id}`, code: id, versionNumber: 1, questionCount: 2,
    totalPoints: 10, opensAt: null, closesAt: '2026-12-20T10:00:00Z', durationMinutes: 30,
    resultsAt: null, maxAttempts: 1, gradingPolicy: 'LATEST', status: 'OPEN', usedAttempts: 0,
    activeAttemptId: null, completedAttemptId: null, canStart: true, unavailableReason: null,
  };
}

function list(items: AssessmentSummary[]): AssessmentLoad {
  return { kind: 'ready', page: { type: 'list', classSummary, items, serverNow: '2026-12-06T00:00:00Z' } };
}

test('Student class overview reads live documents, assignments, assessments, and practice', async () => {
  const doc = {
    id: 'doc-1', title: 'Toán 6', format: 'PDF', currentVersion: 2, processingStatus: 'READY',
    ownerId: 'teacher-1', ownerName: 'Teacher', createdAt: '2026-12-01T00:00:00Z', updatedAt: '2026-12-02T00:00:00Z',
  } as DocumentItem;
  const practice = {
    id: 'practice-1', classId, title: 'Phân số', topic: 'Số học', questionCount: 4,
    status: 'NOT_STARTED', publishedVersionId: 'version-1', publishedVersionNumber: 1,
  } as PracticeActivity;
  const result = await enrichLiveClassOverview(base, 's.overview', { classId }, undefined, {
    document: { async loadWorkspace() { return { kind: 'ready', classSummary, classDocuments: [doc] } as WorkspaceData; } },
    learning: { async loadWorkspace() { return { kind: 'ready', classSummary, practiceList: { classId, activities: [practice], completedHistoryCount: 0 } } as WorkspaceData; } },
    assessment: {
      async load(routeId) { return list([summary(routeId === 's.assignments' ? 'assignment-1' : 'assessment-1', routeId === 's.assignments' ? 'ASSIGNMENT' : 'ASSESSMENT')]); },
      async listTeacherActivities() { return []; },
    },
  });

  assert.equal(result.kind, 'ready');
  if (result.kind !== 'ready') return;
  assert.deepEqual(result.pendingCapabilities, ['Class history', 'AI Tutor']);
  assert.equal(result.classOverview?.recentMaterials[0]?.title, 'Toán 6');
  assert.deepEqual(result.classOverview?.upcomingActivities.map(item => item.type), ['ASSIGNMENT', 'EXAM', 'PRACTICE']);
  assert.match(result.classOverview?.upcomingActivities[0]?.href ?? '', /assignments/);
});

test('Teacher class overview lists current teacher activities and keeps failed services pending', async () => {
  const result = await enrichLiveClassOverview(base, 't.overview', { classId }, undefined, {
    document: { async loadWorkspace() { throw new Error('Document unavailable'); } },
    learning: { async loadWorkspace() { throw new Error('Learning unavailable'); } },
    assessment: {
      async load() { throw new Error('not used for Teacher'); },
      async listTeacherActivities() { return [{ id: 'assignment-1', classId, resourceId: 'assignment-1', title: 'Bài tập 1', type: 'ASSIGNMENT', topic: '', status: 'PUBLISHED', dueOrTimeLabel: 'Hạn nộp', editHref: '/teacher/classes/demo/activities' }]; },
    },
  });

  assert.equal(result.kind, 'ready');
  if (result.kind !== 'ready') return;
  assert.deepEqual(result.pendingCapabilities, ['Class history', 'Document', 'AI Tutor']);
  assert.equal(result.classOverview?.upcomingActivities[0]?.title, 'Bài tập 1');
  assert.equal(result.classOverview?.upcomingActivities[0]?.type, 'ASSIGNMENT');
});
