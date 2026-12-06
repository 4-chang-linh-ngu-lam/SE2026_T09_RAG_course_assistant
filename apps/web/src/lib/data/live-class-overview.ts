import { routeHref } from '@/config/routes';
import type { AssessmentPort, AssessmentSummary } from '../assessment';
import type { ClassOverviewData, DocumentItem, PracticeActivity, RouteParams, TeacherActivityItem, WorkspaceData } from '../domain';

type WorkspaceLoader = {
  loadWorkspace(routeId: string, params: RouteParams, signal?: AbortSignal): Promise<WorkspaceData>;
};

type OverviewPorts = {
  document: WorkspaceLoader;
  learning: WorkspaceLoader;
  assessment: Pick<AssessmentPort, 'load' | 'listTeacherActivities'>;
};

type ClassOverviewActivity = ClassOverviewData['upcomingActivities'][number];

function dateLabel(value: string): string {
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? 'Chưa đặt thời hạn' : parsed.toLocaleString('vi-VN');
}

function assessmentActivity(classId: string, item: AssessmentSummary): ClassOverviewActivity {
  const assignment = item.activityType === 'ASSIGNMENT';
  const href = assignment
    ? routeHref('s.assignment', { classId, assignmentId: item.id })
    : routeHref('s.assessment', { classId, assessmentId: item.id });
  const timing = [
    item.opensAt ? `Mở ${dateLabel(item.opensAt)}` : null,
    item.closesAt ? `Hạn ${dateLabel(item.closesAt)}` : null,
  ].filter((value): value is string => value !== null).join(' · ');
  const labels = { UPCOMING: 'Sắp mở', OPEN: 'Đang mở', CLOSED: 'Đã đóng' } as const;
  return {
    id: item.id,
    type: assignment ? 'ASSIGNMENT' : 'EXAM',
    title: item.title,
    dueDetail: timing || 'Chưa đặt thời hạn',
    badgeLabel: labels[item.status],
    badgeStyle: item.status === 'OPEN' ? 'success' : item.status === 'UPCOMING' ? 'warning' : 'muted',
    href: href ?? `/student/classes/${encodeURIComponent(classId)}/${assignment ? 'assignments' : 'assessments'}/${encodeURIComponent(item.id)}`,
    actionLabel: item.canStart ? 'Bắt đầu' : 'Xem chi tiết',
    isOfficial: true,
    ...(item.durationMinutes ? { duration: `${item.durationMinutes} phút` } : {}),
  };
}

function practiceActivity(classId: string, item: PracticeActivity): ClassOverviewActivity {
  return {
    id: item.id,
    type: 'PRACTICE',
    title: item.title,
    dueDetail: item.questionCount ? `${item.questionCount} câu hỏi` : 'Luyện tập',
    badgeLabel: item.status === 'IN_PROGRESS' ? 'Đang làm' : 'Chưa làm',
    badgeStyle: item.status === 'IN_PROGRESS' ? 'info' : 'muted',
    href: routeHref('s.practice', { classId }) ?? `/student/classes/${encodeURIComponent(classId)}/practice`,
    actionLabel: item.status === 'IN_PROGRESS' ? 'Tiếp tục' : 'Luyện tập',
  };
}

function teacherActivity(classId: string, item: TeacherActivityItem): ClassOverviewActivity {
  const href = item.editHref ?? item.submissionsHref ?? routeHref('t.activities', { classId });
  return {
    id: item.id,
    type: item.type === 'PRACTICE' ? 'PRACTICE' : item.type === 'ASSIGNMENT' ? 'ASSIGNMENT' : 'EXAM',
    title: item.title,
    dueDetail: item.dueOrTimeLabel,
    badgeLabel: item.status === 'PENDING_APPROVAL' ? 'Chờ duyệt' : item.status === 'PUBLISHED' ? 'Đã công bố' : 'Bản nháp',
    badgeStyle: item.status === 'PUBLISHED' ? 'success' : item.status === 'PENDING_APPROVAL' ? 'warning' : 'muted',
    href: href ?? `/teacher/classes/${encodeURIComponent(classId)}/activities`,
    actionLabel: item.pendingGradingCount ? `Chấm bài (${item.pendingGradingCount})` : 'Quản lý',
  };
}

function classMaterial(classId: string, routeId: 's.overview' | 't.overview', item: DocumentItem): ClassOverviewData['recentMaterials'][number] {
  const route = routeId === 't.overview' ? 't.documents' : 's.documents';
  const href = routeHref(route, { classId });
  return {
    id: item.id,
    title: item.title,
    format: item.format,
    detail: item.locatorCountLabel ?? `Phiên bản ${item.currentVersion}`,
    href: href ?? `/${routeId === 't.overview' ? 'teacher' : 'student'}/classes/${encodeURIComponent(classId)}/documents`,
    sourceMeta: item.ownerName,
  };
}

async function loadStudentActivities(classId: string, signal: AbortSignal | undefined, ports: OverviewPorts): Promise<ClassOverviewActivity[]> {
  const [assignments, assessments, practice] = await Promise.all([
    ports.assessment.load('s.assignments', { classId }, signal),
    ports.assessment.load('s.assessments', { classId }, signal),
    ports.learning.loadWorkspace('s.practice', { classId }, signal),
  ]);
  if (assignments.kind !== 'ready' || assignments.page.type !== 'list' || assessments.kind !== 'ready' || assessments.page.type !== 'list') {
    throw new Error('Learning assignment lists are unavailable');
  }
  if (practice.kind !== 'ready' || !practice.practiceList) throw new Error('Learning practice list is unavailable');
  return [
    ...assignments.page.items.map(item => assessmentActivity(classId, item)),
    ...assessments.page.items.map(item => assessmentActivity(classId, item)),
    ...practice.practiceList.activities.filter(item => item.status !== 'COMPLETED').map(item => practiceActivity(classId, item)),
  ];
}

export async function enrichLiveClassOverview(
  base: WorkspaceData,
  routeId: 's.overview' | 't.overview',
  params: RouteParams,
  signal: AbortSignal | undefined,
  ports: OverviewPorts,
): Promise<WorkspaceData> {
  const classId = params.classId;
  if (base.kind !== 'ready' || !base.classSummary || !base.classOverview || !classId) return base;

  const pending = new Set(base.pendingCapabilities ?? []);
  const [documentResult, activityResult] = await Promise.allSettled([
    ports.document.loadWorkspace(routeId === 't.overview' ? 't.documents' : 's.documents', { classId }, signal),
    routeId === 't.overview'
      ? ports.assessment.listTeacherActivities(classId)
      : loadStudentActivities(classId, signal, ports),
  ]);
  let recentMaterials = base.classOverview.recentMaterials;
  let upcomingActivities = base.classOverview.upcomingActivities;

  if (documentResult.status === 'fulfilled' && documentResult.value.kind === 'ready' && Array.isArray(documentResult.value.classDocuments)) {
    recentMaterials = documentResult.value.classDocuments.slice(0, 4).map(item => classMaterial(classId, routeId, item));
    pending.delete('Document');
  } else {
    pending.add('Document');
  }

  if (activityResult.status === 'fulfilled') {
    const activities = routeId === 't.overview'
      ? (activityResult.value as TeacherActivityItem[]).map(item => teacherActivity(classId, item))
      : activityResult.value as ClassOverviewActivity[];
    upcomingActivities = activities;
    pending.delete('Learning');
  } else {
    pending.add('Learning');
  }

  return {
    ...base,
    pendingCapabilities: [...pending],
    classOverview: { ...base.classOverview, recentMaterials, upcomingActivities },
  };
}
