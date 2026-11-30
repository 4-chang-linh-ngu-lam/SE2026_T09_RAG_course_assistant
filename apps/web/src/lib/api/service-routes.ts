type ServiceRoute = { service: 'document' | 'learning' | 'notification'; methods: readonly string[]; pattern: RegExp; query?: readonly string[]; timeoutSeconds?: number };

const id = '[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}';
const routes: ServiceRoute[] = [
  { service: 'document', methods: ['GET'], pattern: new RegExp(`^/documents$`), query: ['cursor', 'limit'] },
  { service: 'document', methods: ['POST'], pattern: new RegExp(`^/documents$`), timeoutSeconds: 120 },
  { service: 'document', methods: ['GET', 'PATCH', 'DELETE'], pattern: new RegExp(`^/documents/${id}$`) },
  { service: 'document', methods: ['POST'], pattern: new RegExp(`^/documents/${id}/versions$`), timeoutSeconds: 120 },
  { service: 'document', methods: ['GET'], pattern: new RegExp(`^/documents/${id}/versions$`), query: ['cursor', 'limit'] },
  { service: 'document', methods: ['GET'], pattern: new RegExp(`^/documents/${id}/versions/${id}$`) },
  { service: 'document', methods: ['GET'], pattern: new RegExp(`^/documents/${id}/versions/${id}/download$`), timeoutSeconds: 120 },
  { service: 'document', methods: ['GET'], pattern: new RegExp(`^/documents/${id}/versions/${id}/jobs$`), query: ['cursor', 'limit'] },
  { service: 'document', methods: ['POST'], pattern: new RegExp(`^/documents/${id}/versions/${id}/jobs$`) },
  { service: 'document', methods: ['GET'], pattern: new RegExp(`^/documents/${id}/versions/${id}/jobs/${id}$`) },
  { service: 'document', methods: ['GET'], pattern: new RegExp(`^/documents/${id}/grants$`), query: ['cursor', 'limit'] },
  { service: 'document', methods: ['POST'], pattern: new RegExp(`^/documents/${id}/grants$`) },
  { service: 'document', methods: ['DELETE'], pattern: new RegExp(`^/documents/${id}/grants/${id}$`) },
  { service: 'document', methods: ['GET'], pattern: new RegExp(`^/classrooms/${id}/documents$`), query: ['cursor', 'limit'] },
  { service: 'learning', methods: ['POST', 'GET'], pattern: new RegExp(`^/classrooms/${id}/questions$`) },
  { service: 'learning', methods: ['POST'], pattern: new RegExp(`^/classrooms/${id}/question-generation-jobs$`) },
  { service: 'learning', methods: ['POST', 'GET'], pattern: new RegExp(`^/classrooms/${id}/assessments$`) },
  { service: 'learning', methods: ['POST', 'GET'], pattern: new RegExp(`^/classrooms/${id}/assignments$`) },
  { service: 'learning', methods: ['POST'], pattern: new RegExp(`^/classrooms/${id}/practice-sessions$`) },
  { service: 'learning', methods: ['GET'], pattern: new RegExp(`^/classrooms/${id}/analytics$`) },
  { service: 'learning', methods: ['POST'], pattern: new RegExp(`^/questions/${id}/versions$`) },
  { service: 'learning', methods: ['GET', 'DELETE'], pattern: new RegExp(`^/questions/${id}$`) },
  { service: 'learning', methods: ['POST'], pattern: new RegExp(`^/questions/${id}/approve$`) },
  { service: 'learning', methods: ['POST'], pattern: new RegExp(`^/assessments/${id}/publish$`) },
  { service: 'learning', methods: ['POST'], pattern: new RegExp(`^/assignments/${id}/publish$`) },
  { service: 'learning', methods: ['GET', 'POST'], pattern: new RegExp(`^/assignments/${id}$`) },
  { service: 'learning', methods: ['POST'], pattern: new RegExp(`^/assignments/${id}/close$`) },
  { service: 'learning', methods: ['POST'], pattern: new RegExp(`^/assignments/${id}/attempts$`) },
  { service: 'learning', methods: ['GET'], pattern: new RegExp(`^/attempts/${id}$`) },
  { service: 'learning', methods: ['PUT'], pattern: new RegExp(`^/attempts/${id}/answers/${id}$`) },
  { service: 'learning', methods: ['POST'], pattern: new RegExp(`^/attempts/${id}/submit$`) },
  { service: 'learning', methods: ['POST'], pattern: new RegExp(`^/attempts/${id}/grade$`) },
  { service: 'learning', methods: ['GET'], pattern: new RegExp(`^/attempts/${id}/result$`) },
  { service: 'learning', methods: ['POST'], pattern: new RegExp(`^/attempts/${id}/publish-result$`) },
  { service: 'learning', methods: ['PATCH'], pattern: new RegExp(`^/grades/${id}$`) },
  { service: 'learning', methods: ['POST'], pattern: new RegExp(`^/attempts/${id}/ai-grading-jobs$`) },
  { service: 'learning', methods: ['GET'], pattern: new RegExp(`^/ai-jobs/${id}$`) },
  { service: 'learning', methods: ['POST'], pattern: new RegExp(`^/question-generation-jobs/${id}/approve$`) },
  { service: 'notification', methods: ['GET'], pattern: /^\/notifications$/, query: ['cursor', 'limit'] },
  { service: 'notification', methods: ['GET'], pattern: /^\/notifications\/unread-count$/ },
  { service: 'notification', methods: ['PATCH'], pattern: new RegExp(`^/notifications/${id}/read$`) },
  { service: 'notification', methods: ['DELETE'], pattern: new RegExp(`^/notifications/${id}$`) },
  { service: 'notification', methods: ['POST'], pattern: /^\/notifications\/read-all$/ },
  { service: 'notification', methods: ['GET', 'PUT'], pattern: /^\/notification-preferences$/ },
];

export function findServiceRoute(method: string, path: string): ServiceRoute | undefined {
  if (!path.startsWith('/') || path.slice(1).split('/').some(part => !part || part === '.' || part === '..' || part.includes('\\'))) return undefined;
  return routes.find(route => route.methods.includes(method) && route.pattern.test(path));
}
