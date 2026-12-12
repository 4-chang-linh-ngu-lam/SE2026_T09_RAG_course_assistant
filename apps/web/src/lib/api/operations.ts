import { findServiceRoute } from './service-routes';

// Core and service operation identities. BFF service ownership is resolved by its exact route table.
export const operations = {
  login: ['POST', '/auth/login'], refresh: ['POST', '/auth/refresh'], logout: ['POST', '/auth/logout'], logoutAll: ['POST', '/auth/logout-all'],
  activate: ['POST', '/auth/activate'], verifyEmail: ['POST', '/auth/verify-email'], forgot: ['POST', '/auth/password/forgot'], reset: ['POST', '/auth/password/reset'],
  me: ['GET', '/users/me'], updateProfile: ['PATCH', '/users/me'], dataRequests: ['GET', '/users/me/data-requests'], createDataRequest: ['POST', '/users/me/data-requests'],
  createStudent: ['POST', '/admin/students'], issueStudentCode: ['POST', '/admin/students/:userId/activation-codes'],
  classes: ['GET', '/classes'], classDetail: ['GET', '/classes/:classId'], classMembers: ['GET', '/classes/:classId/members'],
  posts: ['GET', '/classes/:classId/posts'], createPost: ['POST', '/classes/:classId/posts'], updatePost: ['PATCH', '/classes/:classId/posts/:postId'], deletePost: ['DELETE', '/classes/:classId/posts/:postId'],
  comments: ['GET', '/classes/:classId/posts/:postId/comments'], createComment: ['POST', '/classes/:classId/posts/:postId/comments'], updateComment: ['PATCH', '/classes/:classId/posts/:postId/comments/:commentId'], deleteComment: ['DELETE', '/classes/:classId/posts/:postId/comments/:commentId'],
  calendarEvents: ['GET', '/classes/:classId/calendar'], createCalendarEvent: ['POST', '/classes/:classId/calendar'], updateCalendarEvent: ['PATCH', '/classes/:classId/calendar/:eventId'], deleteCalendarEvent: ['DELETE', '/classes/:classId/calendar/:eventId'],
  notifications: ['GET', '/notifications'], markNotificationRead: ['PATCH', '/notifications/:notificationId/read'], markAllNotificationsRead: ['POST', '/notifications/read-all'], deleteNotification: ['DELETE', '/notifications/:notificationId'],
  adminUsers: ['GET', '/admin/users'], adminCreateUser: ['POST', '/admin/users'], adminUpdateUser: ['PATCH', '/admin/users/:userId'], adminReissueInvitation: ['POST', '/admin/users/:userId/invitation/reissue'],
  adminSetUserStatus: ['PATCH', '/admin/users/:userId/status'], adminSetUserRoles: ['PUT', '/admin/users/:userId/roles'],
  adminAuditEvents: ['GET', '/admin/audit-events'], adminDataRequests: ['GET', '/admin/data-requests'],
  adminDataRequest: ['GET', '/admin/data-requests/:requestId'], adminResolveDataRequest: ['PATCH', '/admin/data-requests/:requestId'],
  adminStudentImportPreview: ['POST', '/admin/students/imports/preview'], adminStudentImportConfirm: ['POST', '/admin/students/imports/confirm'],
  adminStudentImportStatus: ['GET', '/admin/students/imports/:previewId'],
  adminCreateCourse: ['POST', '/admin/courses'], adminCreateHomeroom: ['POST', '/admin/homeroom-classes'],
  adminCatalog: ['GET', '/admin/catalog'], adminHomeroomRoster: ['GET', '/admin/homeroom-classes/:homeroomId/roster'],
  adminClassManagement: ['GET', '/admin/classes/:classId/management'],
  adminSetHomeroomRoster: ['PUT', '/admin/homeroom-classes/:homeroomId/roster'],
  adminTransferHomeroomStudent: ['POST', '/admin/homeroom-classes/:homeroomId/students/:studentId/transfer'],
  adminCreateClass: ['POST', '/admin/classes'], adminSetTeachingAssignments: ['PUT', '/admin/classes/:classId/teaching-assignments'],
  adminPreviewEnrollment: ['POST', '/admin/classes/:classId/enrollment/preview'], adminSetEnrollmentMode: ['PATCH', '/admin/classes/:classId/enrollment-mode'],
  adminSyncEnrollment: ['POST', '/admin/classes/:classId/enrollment/sync'], adminAddClassMember: ['POST', '/admin/classes/:classId/members'],
  adminSetManualRoster: ['PUT', '/admin/classes/:classId/members'],
  adminEndClassMember: ['DELETE', '/admin/classes/:classId/members/:studentId'],
  adminTransferClassMember: ['POST', '/admin/classes/:classId/members/:studentId/transfer'],
  adminArchiveClass: ['POST', '/admin/classes/:classId/archive'], adminRestoreClass: ['POST', '/admin/classes/:classId/restore'],
  documentList: ['GET', '/documents'], documentCreate: ['POST', '/documents'], documentRead: ['GET', '/documents/:documentId'], documentUpdate: ['PATCH', '/documents/:documentId'], documentDelete: ['DELETE', '/documents/:documentId'],
  documentVersions: ['GET', '/documents/:documentId/versions'], documentVersionCreate: ['POST', '/documents/:documentId/versions'], documentVersionRead: ['GET', '/documents/:documentId/versions/:versionId'], documentVersionDownload: ['GET', '/documents/:documentId/versions/:versionId/download'], documentClassVersionPreview: ['GET', '/classrooms/:classId/documents/:documentId/versions/:versionId/preview'],
  documentGrants: ['GET', '/documents/:documentId/grants'], documentGrantCreate: ['POST', '/documents/:documentId/grants'], documentGrantRevoke: ['DELETE', '/documents/:documentId/grants/:grantId'], classroomDocuments: ['GET', '/classrooms/:classId/documents'], documentJobs: ['GET', '/documents/:documentId/versions/:versionId/jobs'], documentJobRetry: ['POST', '/documents/:documentId/versions/:versionId/jobs'], documentJobRead: ['GET', '/documents/:documentId/versions/:versionId/jobs/:jobId'],
  learningPracticeQuestions: ['GET', '/classrooms/:classId/practice-questions'], learningPracticeHistory: ['GET', '/classrooms/:classId/practice-sessions/history'], learningPracticeStart: ['POST', '/classrooms/:classId/practice-sessions'], learningAttemptRead: ['GET', '/attempts/:attemptId'], learningPracticeFeedback: ['GET', '/attempts/:attemptId/practice-feedback'], learningAnswerSave: ['PUT', '/attempts/:attemptId/answers/:itemId'], learningAttemptSubmit: ['POST', '/attempts/:attemptId/submit'],
  learningClassAnalytics: ['GET', '/classrooms/:classId/analytics'], learningStudentAnalytics: ['GET', '/classrooms/:classId/analytics/me'],
  learningClassStudentAnalytics: ['GET', '/classrooms/:classId/analytics/students/:studentId'],
  learningStudentRecommendations: ['GET', '/classrooms/:classId/recommendations/me'],
  learningSchoolAnalytics: ['GET', '/analytics/school'],
  learningAssignments: ['GET', '/classrooms/:classId/assignments'], learningAssignmentRead: ['GET', '/assignments/:assignmentId'], learningMineAttempts: ['GET', '/assignments/:assignmentId/attempts/mine'], learningAssessmentList: ['GET', '/classrooms/:classId/assessments'], learningAssessmentRead: ['GET', '/assessments/:assessmentId'], learningAssignmentSubmissions: ['GET', '/assignments/:assignmentId/submissions'], learningAttemptGrading: ['GET', '/attempts/:attemptId/grading'], learningAttemptGradeHistory: ['GET', '/attempts/:attemptId/grade-history'],
  learningOwnActiveAssessmentAttempts: ['GET', '/classrooms/:classId/active-assessment-attempts/mine'],
  learningQuestionList: ['GET', '/classrooms/:classId/questions'], learningQuestionCreate: ['POST', '/classrooms/:classId/questions'], learningQuestionRead: ['GET', '/questions/:questionId'], learningQuestionVersions: ['GET', '/questions/:questionId/versions'], learningQuestionVersionCreate: ['POST', '/questions/:questionId/versions'],
  learningQuestionGenerationCreate: ['POST', '/classrooms/:classId/question-generation-jobs'], learningAiJobRead: ['GET', '/ai-jobs/:jobId'],
  learningAssignmentCreate: ['POST', '/classrooms/:classId/assignments'], learningAssignmentPublish: ['POST', '/assignments/:assignmentId/publish'],
  learningAssessmentDraftCreate: ['POST', '/classrooms/:classId/assessments/drafts'], learningAssessmentDraftSave: ['PUT', '/assessments/:assessmentId/draft'], learningAssessmentQuestionReview: ['POST', '/assessments/:assessmentId/questions/:questionId/review'], learningAssessmentSubmitReview: ['POST', '/assessments/:assessmentId/submit-for-approval'], learningAssessmentReview: ['POST', '/assessments/:assessmentId/review'], learningAssessmentNewVersion: ['POST', '/assessments/:assessmentId/versions'],
  learningAttemptGrade: ['POST', '/attempts/:attemptId/grade'], learningResultPublish: ['POST', '/attempts/:attemptId/publish-result'], learningAttemptResult: ['GET', '/attempts/:attemptId/result'], learningGradeAmend: ['PATCH', '/grades/:gradeId'],
  learningOfficialAttemptStart: ['POST', '/assignments/:assignmentId/attempts'],
  learningAssignmentPublishCreate: ['POST', '/classrooms/:classId/assignments/publish'],
  aiTutorConversationList: ['GET', '/classes/:classId/tutor/conversations'],
  aiTutorConversationCreate: ['POST', '/classes/:classId/tutor/conversations'],
  aiTutorMessages: ['GET', '/tutor/conversations/:conversationId/messages'],
  aiTutorMessageStream: ['POST', '/tutor/conversations/:conversationId/messages'],
  aiTutorStop: ['POST', '/tutor/conversations/:conversationId/messages/:messageId/stop'],
  aiTutorConfigRead: ['GET', '/classes/:classId/tutor/config'],
} as const;

export type OperationId = keyof typeof operations;
export const successStatus: Record<OperationId, number> = {
  login: 200, refresh: 200, logout: 204, logoutAll: 204, activate: 204, verifyEmail: 200, forgot: 200, reset: 204,
  me: 200, updateProfile: 200, dataRequests: 200, createDataRequest: 201, createStudent: 201, issueStudentCode: 200,
  classes: 200, classDetail: 200, classMembers: 200,
  posts: 200, createPost: 201, updatePost: 200, deletePost: 204,
  comments: 200, createComment: 201, updateComment: 200, deleteComment: 204,
  calendarEvents: 200, createCalendarEvent: 201, updateCalendarEvent: 200, deleteCalendarEvent: 204,
  notifications: 200, markNotificationRead: 200, markAllNotificationsRead: 204, deleteNotification: 204,
  adminCreateUser: 201, adminUpdateUser: 200, adminReissueInvitation: 200, adminSetUserStatus: 204, adminSetUserRoles: 200,
  adminUsers: 200,
  adminAuditEvents: 200, adminDataRequests: 200, adminDataRequest: 200, adminResolveDataRequest: 200,
  adminStudentImportPreview: 200, adminStudentImportConfirm: 200, adminStudentImportStatus: 200,
  adminCreateCourse: 201, adminCreateHomeroom: 201, adminSetHomeroomRoster: 200, adminTransferHomeroomStudent: 200,
  adminCatalog: 200, adminHomeroomRoster: 200, adminClassManagement: 200,
  adminCreateClass: 201, adminSetTeachingAssignments: 200, adminPreviewEnrollment: 200, adminSetEnrollmentMode: 200,
  adminSyncEnrollment: 200, adminAddClassMember: 201, adminEndClassMember: 204, adminTransferClassMember: 200,
  adminSetManualRoster: 200,
  adminArchiveClass: 200, adminRestoreClass: 200,
  documentList: 200, documentCreate: 201, documentRead: 200, documentUpdate: 200, documentDelete: 202,
  documentVersions: 200, documentVersionCreate: 201, documentVersionRead: 200, documentVersionDownload: 200, documentClassVersionPreview: 200,
  documentGrants: 200, documentGrantCreate: 201, documentGrantRevoke: 204, classroomDocuments: 200, documentJobs: 200, documentJobRetry: 202, documentJobRead: 200,
  learningPracticeQuestions: 200, learningPracticeHistory: 200, learningPracticeStart: 201, learningAttemptRead: 200, learningPracticeFeedback: 200, learningAnswerSave: 200, learningAttemptSubmit: 200,
  learningClassAnalytics: 200, learningStudentAnalytics: 200, learningClassStudentAnalytics: 200,
  learningStudentRecommendations: 200, learningSchoolAnalytics: 200,
  learningAssignments: 200, learningAssignmentRead: 200, learningMineAttempts: 200, learningAssessmentList: 200, learningAssessmentRead: 200, learningAssignmentSubmissions: 200, learningAttemptGrading: 200, learningAttemptGradeHistory: 200,
  learningOwnActiveAssessmentAttempts: 200,
  learningQuestionList: 200, learningQuestionCreate: 201, learningQuestionRead: 200, learningQuestionVersions: 200, learningQuestionVersionCreate: 201, learningAssignmentCreate: 201, learningAssignmentPublish: 200,
  learningQuestionGenerationCreate: 202, learningAiJobRead: 200,
  learningAssessmentDraftCreate: 201, learningAssessmentDraftSave: 200, learningAssessmentQuestionReview: 200, learningAssessmentSubmitReview: 200, learningAssessmentReview: 200, learningAssessmentNewVersion: 200,
  learningAttemptGrade: 200, learningResultPublish: 200, learningAttemptResult: 200, learningGradeAmend: 200,
  learningOfficialAttemptStart: 201,
  learningAssignmentPublishCreate: 201,
  aiTutorConversationList: 200, aiTutorConversationCreate: 201, aiTutorMessages: 200,
  aiTutorMessageStream: 200, aiTutorStop: 200, aiTutorConfigRead: 200,
};

export const additionalSuccessStatuses: Partial<Record<OperationId, readonly number[]>> = {
  documentGrantCreate: [200, 201],
};

export const operationQueryParameters: Partial<Record<OperationId, readonly string[]>> = {
  dataRequests: ['cursor', 'limit'], classes: ['cursor', 'limit'], classMembers: ['cursor', 'limit'],
  posts: ['cursor', 'limit'], comments: ['cursor', 'limit'],
  calendarEvents: ['cursor', 'limit', 'from', 'to'], notifications: ['cursor', 'limit'],
  adminAuditEvents: ['cursor', 'limit', 'actor_id', 'action', 'since', 'until'],
  adminDataRequests: ['cursor', 'limit'], adminUsers: ['cursor', 'limit', 'user_id', 'account_type', 'role', 'status', 'search', 'username_missing'],
  documentList: ['cursor', 'limit'], documentVersions: ['cursor', 'limit'], documentGrants: ['cursor', 'limit'], classroomDocuments: ['cursor', 'limit'], documentJobs: ['cursor', 'limit'],
  learningStudentAnalytics: ['from_at', 'as_of'], learningClassStudentAnalytics: ['from_at', 'as_of'],
  aiTutorConversationList: ['limit'], aiTutorMessages: ['limit'],
};

const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
type PathParams = string | Record<string, string> | undefined;

export function operationPath(id: OperationId, parameters?: PathParams) {
  const template = operations[id][1];
  const values = typeof parameters === 'string' ? { userId: parameters } : parameters ?? {};
  return template.replace(/:([A-Za-z][A-Za-z0-9]*)/g, (_match, name: string) => {
    const value = values[name];
    if (!value || !uuid.test(value)) throw new Error(`A valid UUID for ${name} is required`);
    return value;
  });
}

function matchTemplate(template: string, path: string): boolean {
  const names: string[] = [];
  let pattern = '^';
  let offset = 0;
  const parameter = /:([A-Za-z][A-Za-z0-9]*)/g;
  for (let match = parameter.exec(template); match; match = parameter.exec(template)) {
    pattern += template.slice(offset, match.index).replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '([^/]+)';
    names.push(match[1]);
    offset = match.index + match[0].length;
  }
  pattern += template.slice(offset).replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '$';
  const values = path.match(new RegExp(pattern));
  return values !== null && names.every((_name, index) => uuid.test(values[index + 1]));
}

export function isImplementedOperation(method: string, path: string) {
  return findOperation(method, path) !== undefined || findServiceRoute(method, path) !== undefined;
}

export function findOperation(method: string, path: string): OperationId | undefined {
  return (Object.keys(operations) as OperationId[]).find(id => {
    const [verb, template] = operations[id];
    return method === verb && matchTemplate(template, path);
  });
}

