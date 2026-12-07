import { ApiError } from '../api/errors';
import type { IntelligenceAuditRecord, IntelligenceFilter, IntelligencePort, IntelligencePage } from '../intelligence';
import type { ResourceSelectionMode } from '../activity-selection';
import type { ClassSummary, RouteParams, WorkspaceData } from '../domain';
import type { LearningEvidence } from '../learning-evidence';
import type { LiveIdentitySession } from './live-identity';
import { createUnavailableIntelligencePort } from './intelligence-unavailable';
import { assessmentAttemptHref } from '../assessment';
import { routeHref } from '@/config/routes';

type Row = Record<string, unknown>;

function invalid(): never {
  throw new ApiError('CONTRACT_MISMATCH', 'Dữ liệu audit chưa đúng hợp đồng Core.', 502);
}

function invalidAnalytics(): never {
  throw new ApiError('CONTRACT_MISMATCH', 'Dữ liệu thống kê lớp chưa đúng hợp đồng Learning.', 502);
}

function record(value: unknown): Row {
  return typeof value === 'object' && value !== null && !Array.isArray(value) ? value as Row : invalid();
}

function text(value: unknown): string {
  return typeof value === 'string' ? value : invalid();
}

function number(value: unknown): number {
  const parsed = typeof value === 'number' ? value : typeof value === 'string' ? Number(value) : NaN;
  return Number.isFinite(parsed) ? parsed : invalid();
}

function nonnegativeInteger(value: unknown): number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : invalid();
}

function analyticsCount(value: unknown): number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : invalidAnalytics();
}

function analyticsAverage(value: unknown): number | null {
  if (value === null) return null;
  const parsed = typeof value === 'number' ? value : typeof value === 'string' ? Number(value) : NaN;
  return Number.isFinite(parsed) && parsed >= 0 && parsed <= 10 ? parsed : invalidAnalytics();
}

function nullableText(value: unknown): string | null {
  return value === null ? null : text(value);
}

function decodeAudit(value: unknown): IntelligenceAuditRecord {
  const source = record(value), metadata = record(source.metadata_json);
  const actorId = nullableText(source.actor_id);
  if (actorId !== null && !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(actorId)) return invalid();
  const targetId = text(source.target_id), timestamp = text(source.occurred_at);
  if (!/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(targetId)
    || !Number.isFinite(Date.parse(timestamp))) return invalid();
  const reason = metadata.reason_code;
  return {
    id: text(source.id),
    actorId: actorId ?? '',
    actorName: typeof source.actor_name === 'string' && source.actor_name.trim()
      ? source.actor_name
      : actorId === null ? 'Hệ thống' : 'Người dùng trong trường',
    action: text(source.action),
    resourceType: text(source.target_type),
    resourceId: targetId,
    reason: typeof reason === 'string' ? reason : 'Không có mã lý do trong bản ghi',
    at: timestamp,
  };
}

export function createLiveIntelligencePort(session: LiveIdentitySession, loadCore?: (routeId: string, params: RouteParams, signal?: AbortSignal) => Promise<WorkspaceData>): IntelligencePort {
  const unavailable = createUnavailableIntelligencePort();
  return {
    ...unavailable,
    async load(routeId, params, filter, signal): Promise<IntelligencePage> {
      if (routeId === 't.analytics') {
        const actor = session.currentUser() ?? await session.identity.restore();
        if (!actor) throw new ApiError('UNAUTHENTICATED', 'Phiên đăng nhập đã hết hạn.', 401);
        if (!actor.roles.includes('LECTURER') || actor.status !== 'ACTIVE') throw new ApiError('FORBIDDEN', 'Chỉ giáo viên đang hoạt động mới xem được thống kê lớp.', 403);
        const classId = params.classId;
        if (!classId || !loadCore) throw new ApiError('UNAVAILABLE', 'Chưa thể xác minh lớp học hiện tại.', 503);
        const classData = await loadCore('t.classes', {}, signal);
        if (classData.kind !== 'ready' || !Array.isArray(classData.classes)) throw new ApiError('UNAVAILABLE', classData.kind === 'unavailable' ? classData.message : 'Chưa thể xác minh lớp học hiện tại.', 503);
        const classSummary = classData.classes.find(item => item.id === classId);
        if (!classSummary) throw new ApiError('FORBIDDEN', 'Lớp không thuộc phân công giảng dạy hiện hành.', 403);
        const safeClassSummary: ClassSummary = {
          id: classSummary.id,
          code: classSummary.code,
          name: classSummary.name,
          status: classSummary.status,
          metadata: '',
        };
        const response = await session.authenticated(request => request('learningClassAnalytics', {
          pathParams: { classId }, signal,
        }));
        if (typeof response !== 'object' || response === null || Array.isArray(response)) return invalidAnalytics();
        const summary = response as Row;
        const attempts = analyticsCount(summary.attempts);
        const publishedAttempts = analyticsCount(summary.published_attempts);
        if (publishedAttempts > attempts) return invalidAnalytics();
        if (
          summary.completion !== null
          || summary.completion_evidence !== 'ASSIGNED_STUDENT_SNAPSHOT_UNAVAILABLE'
          || (summary.evidence !== 'AVAILABLE' && summary.evidence !== 'INSUFFICIENT_DATA')
        ) return invalidAnalytics();
        return {
          kind: 'class-summary',
          classSummary: safeClassSummary,
          attempts,
          publishedAttempts,
          averageScore10: analyticsAverage(summary.average_score_10),
          evidence: summary.evidence,
          completion: null,
          completionEvidence: 'ASSIGNED_STUDENT_SNAPSHOT_UNAVAILABLE',
        };
      }
      if (routeId === 's.progress') {
        const actor = session.currentUser() ?? await session.identity.restore();
        if (!actor) throw new ApiError('UNAUTHENTICATED', 'Phiên đăng nhập đã hết hạn.', 401);
        if (!actor.roles.includes('STUDENT') || actor.status !== 'ACTIVE') throw new ApiError('FORBIDDEN', 'Chỉ học sinh đang hoạt động mới xem được tiến độ cá nhân.', 403);
        const classId = params.classId;
        if (!classId || !loadCore) throw new ApiError('UNAVAILABLE', 'Chưa thể xác minh lớp học hiện tại.', 503);
        const classData = await loadCore('s.overview', { classId }, signal);
        if (classData.kind !== 'ready' || !classData.classSummary) throw new ApiError('UNAVAILABLE', classData.kind === 'unavailable' ? classData.message : 'Chưa thể xác minh lớp học hiện tại.', 503);
        const response = record(await session.authenticated(request => request('learningStudentAnalytics', {
          pathParams: { classId }, query: { from_at: filter?.from, as_of: filter?.asOf }, signal,
        })));
        if (response.user_id !== actor.id || response.classroom_id !== classId || !Array.isArray(response.evidence) || !Array.isArray(response.topics)) return invalid();
        const allEvidence: LearningEvidence[] = response.evidence.map(value => {
          const item = record(value), kind = text(item.kind);
          if (kind !== 'PRACTICE' && kind !== 'ASSESSMENT' && kind !== 'ASSIGNMENT') return invalid();
          const resourceId = text(item.resource_id), attemptId = text(item.attempt_id);
          let studentHref: string | undefined;
          if (kind === 'PRACTICE') studentHref = routeHref('s.practiceResult', { classId, practiceId: resourceId, attemptId }) ?? undefined;
          else if (kind === 'ASSESSMENT') studentHref = assessmentAttemptHref({ classId, assessmentId: text(item.assignment_id), attemptId }, '/result');
          return { id: text(item.id), kind, classId, studentId: actor.id, resourceId, title: text(item.title), topic: typeof item.topic === 'string' ? item.topic : '', occurredAt: text(item.occurred_at), gradeVersion: nonnegativeInteger(item.grade_version), score: number(item.score), maxScore: number(item.max_score), ...(studentHref ? { studentHref } : {}) };
        });
        const resourceIds = filter?.resourceSelectionMode === 'EXPLICIT' ? new Set(filter.resourceIds ?? []) : null;
        const evidence = resourceIds ? allEvidence.filter(item => resourceIds.has(item.resourceId)) : allEvidence;
        const topics = response.topics.map(value => { const item = record(value); return { topic: text(item.topic), count: nonnegativeInteger(item.count), independentResourceCount: nonnegativeInteger(item.independent_resource_count), conclusion: 'INSUFFICIENT_DATA' as const }; });
        const serverNow = text(response.server_now), earliest = evidence.reduce<string | null>((value, item) => !value || item.occurredAt < value ? item.occurredAt : value, null);
        const from = typeof response.from_at === 'string' ? response.from_at : earliest ?? serverNow;
        const asOf = typeof response.as_of === 'string' ? response.as_of : serverNow;
        const activities = new Map<string, { resourceId: string; kind: LearningEvidence['kind']; title: string }>();
        for (const item of allEvidence) activities.set(`${item.kind}:${item.resourceId}`, { resourceId: item.resourceId, kind: item.kind, title: item.title });
        return { kind: 'student', classSummary: classData.classSummary, studentId: actor.id, studentName: actor.display_name ?? actor.email ?? 'Học sinh', from, asOf, limitedHistory: response.truncated === true, evidence, topics, availableActivities: [...activities.values()], selectedResourceIds: [...(filter?.resourceIds ?? [])], resourceSelectionMode: filter?.resourceSelectionMode ?? 'ALL' };
      }
      if (routeId !== 'a.audit') return unavailable.load(routeId, params, filter, signal);
      const actor = session.currentUser() ?? await session.identity.restore();
      if (!actor) throw new ApiError('UNAUTHENTICATED', 'Phiên đăng nhập đã hết hạn.', 401);
      if (!actor.roles.includes('ADMIN') || actor.status !== 'ACTIVE') throw new ApiError('FORBIDDEN', 'Chỉ quản trị viên đang hoạt động mới được xem nhật ký.', 403);
      const response = record(await session.authenticated(request => request('adminAuditEvents', {
        query: { limit: 100, cursor: filter?.cursor }, signal,
      })));
      if (!Array.isArray(response.items)) return invalid();
      return {
        kind: 'audit',
        items: response.items.map(decodeAudit),
        nextCursor: response.next_cursor === null || response.next_cursor === undefined ? null : text(response.next_cursor),
      };
    },
  };
}
