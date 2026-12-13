import { ApiError } from '../api/errors';
import type { ActivityAggregate, IntelligenceAuditRecord, IntelligencePort, IntelligencePage } from '../intelligence';
import type { LiveIdentitySession } from './live-identity';
import { createUnavailableIntelligencePort } from './intelligence-unavailable';
import { learningReader, type LearningCore, record as learningRecord } from './learning-wire';
import type { LearningEvidence } from '../learning-evidence';
import type { ClassSummary } from '../domain';

type Row = Record<string, unknown>;

function invalid(): never {
  throw new ApiError('CONTRACT_MISMATCH', 'Dữ liệu audit chưa đúng hợp đồng Core.', 502);
}

function record(value: unknown): Row {
  return typeof value === 'object' && value !== null && !Array.isArray(value) ? value as Row : invalid();
}

function text(value: unknown): string {
  return typeof value === 'string' ? value : invalid();
}

function nullableText(value: unknown): string | null {
  return value === null ? null : text(value);
}

function number(value: unknown): number {
  return typeof value === 'number' && Number.isFinite(value) ? value : invalid();
}

function decimalNumber(value: unknown): number {
  const parsed = typeof value === 'number' ? value : typeof value === 'string' && value.trim() ? Number(value) : NaN;
  return Number.isFinite(parsed) ? parsed : invalid();
}

function integer(value: unknown): number {
  const result = number(value);
  return Number.isSafeInteger(result) && result >= 0 ? result : invalid();
}

function timestamp(value: unknown): string {
  const result = text(value);
  return /(?:Z|[+-]\d\d:\d\d)$/i.test(result) && Number.isFinite(Date.parse(result)) ? result : invalid();
}

function list<T>(value: unknown, decode: (value: unknown) => T): T[] {
  return Array.isArray(value) ? value.map(decode) : invalid();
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

export function createLiveIntelligencePort(session: LiveIdentitySession, core?: LearningCore): IntelligencePort {
  const unavailable = createUnavailableIntelligencePort();
  const readLearning = learningReader(session);
  return {
    ...unavailable,
    async load(routeId, params, filter, signal): Promise<IntelligencePage> {
      const actor = session.currentUser() ?? await session.identity.restore();
      if (!actor) throw new ApiError('UNAUTHENTICATED', 'Phiên đăng nhập đã hết hạn.', 401);
      if (routeId === 's.progress' || routeId === 't.analytics' || routeId === 't.studentAnalytics') {
        if (!core || !params.classId) throw new ApiError('UNAVAILABLE', 'Chưa thể xác minh lớp học hiện tại.', 503);
        const classSummary = await core.readClass(params.classId, signal);
        const from = filter?.from;
        const asOf = filter?.asOf;
        const query = { from_at: from, as_of: asOf };
        const classId = params.classId;
        if (routeId === 't.analytics') {
          if (!actor.roles.includes('LECTURER') || classSummary.teachingRole == null) throw new ApiError('FORBIDDEN', 'Lớp không thuộc phân công giảng dạy hiện hành.', 403);
          const [raw, members] = await Promise.all([
            readLearning('classAnalytics', { pathParams: { classId }, query, signal }, learningRecord),
            core.readClassMembers?.(classId, signal),
          ]);
          if (!members) throw new ApiError('UNAVAILABLE', 'Chưa thể xác minh danh sách học sinh hiện hành.', 503);
          if (raw.classroom_id !== classId || !Array.isArray(raw.activities) || !Array.isArray(raw.students) || !Array.isArray(raw.topics)) return invalid();
          const activities = raw.activities.map(value => {
            const row = record(value), kind = text(row.kind);
            if (kind !== 'PRACTICE' && kind !== 'ASSESSMENT' && kind !== 'ASSIGNMENT') return invalid();
            return {
              resourceId: text(row.resource_id), kind: kind as ActivityAggregate['kind'], title: text(row.title), count: integer(row.count),
              distinctStudents: integer(row.distinct_students), meanScore: row.mean_score === null ? null : decimalNumber(row.mean_score),
              maximum: number(row.maximum), distribution: list(row.distribution, value => {
                const bin = record(value); return { label: text(bin.label), count: integer(bin.count) };
              }),
            };
          });
          const students = raw.students.map(value => {
            const row = record(value); return { id: text(row.id), name: text(row.name), officialResults: integer(row.official_results), practiceAttempts: integer(row.practice_attempts) };
          });
          const topics = raw.topics.map(value => {
            const row = record(value); if (row.conclusion !== 'INSUFFICIENT_DATA') return invalid();
            return { topic: text(row.topic), count: integer(row.count), independentResourceCount: integer(row.independent_resource_count), conclusion: 'INSUFFICIENT_DATA' as const };
          });
          const tutorRow = record(raw.tutor);
          return {
            kind: 'class', classSummary, asOf: timestamp(raw.as_of), from: timestamp(raw.from_at), rosterCount: members.length,
            activities, availableActivities: activities.map(({ resourceId, kind, title }) => ({ resourceId, kind, title })),
            selectedResourceIds: filter?.resourceIds ?? [], resourceSelectionMode: filter?.resourceSelectionMode ?? 'ALL',
            topics, students,
            tutor: {
              available: tutorRow.available === true, minimumParticipants: integer(tutorRow.minimum_participants),
              totalParticipants: tutorRow.total_participants == null ? null : integer(tutorRow.total_participants),
              topics: [], message: text(tutorRow.message),
            },
          };
        }
        if (routeId === 't.studentAnalytics') {
          const studentId = params.studentId;
          if (!actor.roles.includes('LECTURER') || classSummary.teachingRole == null || !studentId) throw new ApiError('FORBIDDEN', 'Không có quyền xem hồ sơ học sinh trong lớp.', 403);
          const members = await core.readClassMembers?.(classId, signal);
          if (!members) throw new ApiError('UNAVAILABLE', 'Chưa thể xác minh danh sách học sinh hiện hành.', 503);
          const member = members.find(value => value.id === studentId);
          if (!member) throw new ApiError('FORBIDDEN', 'Học sinh không thuộc danh sách ACTIVE của lớp.', 403);
          const raw = await readLearning('studentAnalytics', { pathParams: { classId, studentId }, query, signal }, learningRecord);
          return decodeStudentAnalytics(raw, classSummary, classId, studentId, member.displayName ?? 'Học sinh', from, asOf, filter);
        }
        if (!actor.roles.includes('STUDENT') || actor.status !== 'ACTIVE') throw new ApiError('FORBIDDEN', 'Chỉ học sinh đang hoạt động mới xem được tiến độ cá nhân.', 403);
        const raw = await readLearning('myAnalytics', { pathParams: { classId }, query, signal }, learningRecord);
        return decodeStudentAnalytics(raw, classSummary, classId, actor.id, actor.display_name?.trim() || 'Học sinh', from, asOf, filter);
      }
      if (routeId !== 'a.audit') return unavailable.load(routeId, params, filter, signal);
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

function decodeStudentAnalytics(
  raw: Row, classSummary: ClassSummary, classId: string, studentId: string,
  studentName: string, from: string | undefined, asOf: string | undefined,
  filter: import('../intelligence').IntelligenceFilter | undefined,
): IntelligencePage {
  if (raw.classroom_id !== classId || raw.user_id !== studentId || !Array.isArray(raw.evidence) || !Array.isArray(raw.topics)) return invalid();
  const evidence: LearningEvidence[] = raw.evidence.map(value => {
    const row = record(value), kind = text(row.kind);
    if (kind !== 'PRACTICE' && kind !== 'ASSESSMENT' && kind !== 'ASSIGNMENT') return invalid();
    return {
      id: text(row.id), kind, classId, studentId, resourceId: text(row.resource_id), title: text(row.title),
      topic: text(row.topic), occurredAt: timestamp(row.occurred_at), gradeVersion: integer(row.grade_version),
      score: number(row.score), maxScore: number(row.max_score),
    };
  });
  const topics = raw.topics.map(value => {
    const row = record(value); if (row.conclusion !== 'INSUFFICIENT_DATA') return invalid();
    return { topic: text(row.topic), count: integer(row.count), independentResourceCount: integer(row.independent_resource_count), conclusion: 'INSUFFICIENT_DATA' as const };
  });
  const selectedResourceIds = filter?.resourceSelectionMode === 'EXPLICIT' ? filter.resourceIds ?? [] : [];
  const selected = selectedResourceIds.length ? evidence.filter(row => selectedResourceIds.includes(row.resourceId)) : evidence;
  return {
    kind: 'student', classSummary, studentId, studentName, asOf: timestamp(raw.as_of), from: timestamp(raw.from_at),
    limitedHistory: classSummary.status === 'ARCHIVED' || classSummary.membershipStatus === 'ENDED', evidence: selected, topics,
    availableActivities: [], selectedResourceIds, resourceSelectionMode: filter?.resourceSelectionMode ?? 'ALL',
  };
}
