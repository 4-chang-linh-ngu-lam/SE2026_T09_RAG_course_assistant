import { learningUuid } from './learning-operations';

type AiOperation = {
  method: 'GET' | 'POST' | 'PUT' | 'DELETE';
  template: string;
  status: number;
  query: readonly string[];
  mode: 'json' | 'sse';
};

function operation(method: AiOperation['method'], template: string, status = 200,
  query: string[] = [], mode: AiOperation['mode'] = 'json'): AiOperation {
  return { method, template, status, query, mode };
}

const tutor = '/classes/:classId/tutor';
const messages = '/tutor/conversations/:conversationId/messages';
const quiz = '/classes/:classId/quiz';

export const aiOperations = {
  listTutorConversations: operation('GET', tutor + '/conversations', 200, ['limit']),
  createTutorConversation: operation('POST', tutor + '/conversations', 201),
  renameTutorConversation: operation('PUT', '/tutor/conversations/:conversationId'),
  deleteTutorConversation: operation('DELETE', '/tutor/conversations/:conversationId'),
  listTutorMessages: operation('GET', messages, 200, ['limit']),
  sendTutorMessage: operation('POST', messages, 200, [], 'sse'),
  stopTutorMessage: operation('POST', messages + '/:messageId/stop'),
  getTutorConfig: operation('GET', tutor + '/config'),
  updateTutorConfig: operation('PUT', tutor + '/config'),
  listQuizSources: operation('GET', quiz + '/sources'),
  listQuizPresets: operation('GET', quiz + '/presets'),
  preflightQuiz: operation('POST', quiz + '/preflight'),
  proposeQuiz: operation('POST', quiz + '/proposals'),
  listQuizSections: operation('POST', quiz + '/sections'),
  listQuizJobs: operation('GET', quiz + '/jobs', 200, ['limit']),
  createQuizJob: operation('POST', quiz + '/jobs', 202),
  getQuizJob: operation('GET', quiz + '/jobs/:jobId'),
  cancelQuizJob: operation('POST', quiz + '/jobs/:jobId/cancel'),
  listQuizJobItems: operation('GET', quiz + '/jobs/:jobId/items'),
  reviewQuizBatch: operation('POST', quiz + '/jobs/:jobId/review-batch'),
  exportQuizBatch: operation('POST', quiz + '/jobs/:jobId/export-batch'),
  regenerateQuizCell: operation('POST', quiz + '/jobs/:jobId/cells/:rowIndex/regenerate'),
  exportExamPaper: operation('POST', quiz + '/jobs/:jobId/export-paper'),
  reviewQuizItem: operation('POST', quiz + '/items/:draftId/review'),
  regenerateQuizItem: operation('POST', quiz + '/items/:draftId/regenerate'),
  exportQuizItem: operation('POST', quiz + '/items/:draftId/export'),
  getVisualBlockCatalog: operation('GET', quiz + '/visual-blocks/catalog'),
  buildVisualBlock: operation('POST', quiz + '/visual-blocks/build'),
  buildVisualVariants: operation('POST', quiz + '/visual-blocks/variants'),
} as const;

export type AiOperationId = keyof typeof aiOperations;
export const aiStreamTimeoutMs = 190_000;
// Proposals extract facts from up to 8 units of a large book before answering.
export const aiProposalTimeoutMs = 45_000;
// Regenerating a whole matrix cell runs several items (two at a time by default).
export const aiCellRegenerateTimeoutMs = 180_000;

const aiRowIndex = /^(?:0|[1-9]\d{0,3})$/;

function validAiParameter(name: string, value: unknown): string | null {
  if (name === 'rowIndex') {
    const raw = typeof value === 'number' && Number.isSafeInteger(value) ? String(value) : typeof value === 'string' ? value : '';
    return aiRowIndex.test(raw) ? raw : null;
  }
  return typeof value === 'string' && learningUuid.test(value) ? value : null;
}

export function aiOperationPath(id: AiOperationId, params: Record<string, unknown> = {}) {
  return aiOperations[id].template.replace(/:([A-Za-z]+)\b/g, (_, name: string) => {
    const value = validAiParameter(name, params[name]);
    if (value === null) throw new Error(`Invalid AI path parameter ${name}`);
    return encodeURIComponent(value);
  });
}

export function findAiOperation(method: string, parts: string[]) {
  return Object.entries(aiOperations).find(([, operation]) => {
    if (operation.method !== method) return false;
    const segments = operation.template.slice(1).split('/');
    return segments.length === parts.length && segments.every((segment, index) =>
      segment.startsWith(':') ? validAiParameter(segment.slice(1), parts[index]) !== null : segment === parts[index]);
  });
}
