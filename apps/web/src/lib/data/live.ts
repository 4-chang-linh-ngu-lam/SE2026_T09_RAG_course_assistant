import { createLiveIntelligencePort } from './live-intelligence';
import { createLiveIdentitySession } from './live-identity';
import { createLiveCore } from './live-core';
import { createLiveAccounts } from './live-accounts';
import { createLiveClassroomAdminPort } from './live-classroom-admin';
import { createLiveDocument } from './live-document';
import { createLiveLearning } from './live-learning';
import { createLiveAssessmentPort } from './live-assessment';
import { createUnavailablePracticeAuthoringPort } from './practice-authoring-unavailable';
import { createLiveAssignmentPort } from './live-assignment';
import { createLiveTutorPort } from './live-tutor';
import { enrichLiveClassOverview } from './live-class-overview';
import { withTeacherActivitiesWorkspace } from './live-teacher-activities';
import type { DataAdapter } from './port';
import { ApiError } from '../api/errors';

const session = createLiveIdentitySession();
const core = createLiveCore(session);
const accounts = createLiveAccounts(session);
const document = createLiveDocument(session, core.workspace.load);
const learning = createLiveLearning(session, core.workspace.load);
const assessment = createLiveAssessmentPort(session, core.workspace.load);
const assignment = createLiveAssignmentPort(session, assessment, core.workspace.load);
const tutor = createLiveTutorPort(session, core.workspace.load, document.loadWorkspace);

export const adapter: DataAdapter = {
  source: 'live',
  personalData: { async download() { throw new ApiError('UNAVAILABLE', 'Vui lòng xem hướng dẫn bàn giao trong ghi chú xử lý hoặc liên hệ nhà trường để nhận bản sao.', 503); } },
  intelligence: createLiveIntelligencePort(session, core.workspace.load),
  classroom: createLiveClassroomAdminPort(session),
  practiceAuthoring: createUnavailablePracticeAuthoringPort(),
  accounts,
  assignment,
  assessment,
  identity: core.identity,
  social: core.social,
  calendar: core.calendar,
  notifications: core.notifications,
  document,
  tutor,
  learning,
  workspace: {
    async load(routeId, params, signal) {
      if (routeId === 's.overview' || routeId === 't.overview') {
        const base = await core.workspace.load(routeId, params, signal);
        return enrichLiveClassOverview(base, routeId, params, signal, { document, learning, assessment });
      }
      if (routeId === 't.activities') {
        const classId = params.classId;
        if (!classId) return { kind: 'unavailable', message: 'Thiếu mã lớp trong đường dẫn.' };
        const [base, assigned] = await Promise.all([
          core.workspace.load('t.overview', { classId }, signal),
          core.workspace.load('t.classes', {}, signal),
        ]);
        const assignedClasses = assigned.kind === 'ready' ? assigned.classes ?? [] : [];
        return withTeacherActivitiesWorkspace(base, classId, assignedClasses);
      }
      if (['t.library', 't.libraryDocument', 't.documents', 's.documents', 's.reader', 's.notes'].includes(routeId)) return document.loadWorkspace(routeId, params, signal);
      if (routeId === 's.tutor' || routeId === 't.tutor') return tutor.loadWorkspace(routeId, params, signal);
      if (['s.practice', 's.practiceAttempt', 's.practiceResult'].includes(routeId)) return learning.loadWorkspace(routeId, params, signal);
      if (routeId === 's.assignments' || routeId === 't.gradingQueue') {
        const classId = params.classId;
        if (!classId) return { kind: 'unavailable', message: 'Thiếu mã lớp trong đường dẫn.' };
        return core.workspace.load(routeId.startsWith('s.') ? 's.overview' : 't.overview', { classId }, signal);
      }
      if (['s.assessments', 's.assessment', 's.examAttempt', 's.receipt', 's.examResult', 't.assessmentEditor', 't.assessmentApproval', 't.examGrading'].includes(routeId)) {
        const classId = params.classId;
        if (!classId) return { kind: 'unavailable', message: 'Thiếu mã lớp trong đường dẫn.' };
        return core.workspace.load(routeId.startsWith('s.') ? 's.overview' : 't.overview', { classId }, signal);
      }
      return core.workspace.load(routeId, params, signal);
    },
  },
};
