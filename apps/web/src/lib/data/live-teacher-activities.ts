import type { ClassSummary, WorkspaceData } from '../domain';

export function withTeacherActivitiesWorkspace(
  base: WorkspaceData,
  classId: string,
  assignedClasses: ClassSummary[],
): WorkspaceData {
  if (base.kind !== 'ready' || !base.classSummary || base.classSummary.id !== classId) return base;

  const current = base.classSummary;
  return {
    ...base,
    teacherActivities: {
      classId,
      className: current.name,
      classSummary: current,
      activities: [],
      teacherRoleLabel: 'Giáo viên được phân công',
      assignedClasses: assignedClasses.map(item => ({
        id: item.id,
        name: item.name,
        isCurrent: item.id === classId,
      })),
    },
  };
}
