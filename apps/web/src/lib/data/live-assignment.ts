import type { AssignmentPage, AssignmentPort, GradingQueueItem } from '../assignment';
import type { AssessmentPort } from '../assessment';
import type { RouteParams, WorkspaceData } from '../domain';
import { createUnavailableAssignmentPort } from './assignment-unavailable';
import { ApiError } from '../api/errors';
import type { LiveIdentitySession } from './live-identity';

export function createLiveAssignmentPort(session: LiveIdentitySession, assessment: AssessmentPort, loadCore: (routeId: string, params: RouteParams, signal?: AbortSignal) => Promise<WorkspaceData>): AssignmentPort {
  const unavailable = createUnavailableAssignmentPort();
  return {
    ...unavailable,
    async publishLearningAssignment(input) {
      const value = await session.authenticated(request => request('learningAssignmentPublishCreate', {
        pathParams: { classId: input.classId },
        body: { assessment_id: input.assessmentId, opens_at: input.opensAt, due_at: input.dueAt, time_limit_seconds: input.timeLimitSeconds, max_attempts: input.maxAttempts, allow_late_submission: input.allowLate },
        headers: { 'Idempotency-Key': input.operationId },
      }), true);
      const id = typeof value === 'object' && value !== null && 'id' in value ? (value as { id?: unknown }).id : undefined;
      if (typeof id !== 'string') throw new ApiError('CONTRACT_MISMATCH', 'Learning chưa trả lại mã bài tập.', 502);
      return { assignmentId: id };
    },
    async listTeacherActivities() { return []; },
    async load(routeId, params, signal): Promise<AssignmentPage> {
      const classId = params.classId;
      if (routeId === 's.assignments' && classId) {
        const result = await assessment.load('s.assignments', params, signal);
        if (result.kind !== 'ready' || result.page.type !== 'list' || result.page.items.some(item => item.activityType !== 'ASSIGNMENT')) throw new ApiError('CONTRACT_MISMATCH', 'Learning chưa trả danh sách bài tập đúng hợp đồng.', 502);
        return { kind: 'quiz-list', classSummary: result.page.classSummary, assignments: result.page.items };
      }
      if (routeId === 't.gradingQueue' && classId) {
        const [classData, submissions] = await Promise.all([loadCore('t.overview', { classId }, signal), assessment.listSubmittedAttempts(classId)]);
        if (classData.kind !== 'ready' || !classData.classSummary) throw new ApiError('UNAVAILABLE', classData.kind === 'unavailable' ? classData.message : 'Không thể xác minh lớp học.', 503);
        const items: GradingQueueItem[] = submissions.map(item => ({ id: item.attemptId, title: item.title, studentName: item.studentName, number: item.attemptNumber, submittedAt: item.submittedAt, late: item.late, graded: item.status === 'GRADED' || item.status === 'PUBLISHED', href: item.href, kind: item.activityType }));
        return { kind: 'queue', classSummary: classData.classSummary, items, appeals: [], proposals: [] };
      }
      return unavailable.load(routeId, params, signal);
    },
  };
}
