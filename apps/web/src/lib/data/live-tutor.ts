import { routeHref } from '@/config/routes';
import { assessmentAttemptHref } from '../assessment';
import { ApiError } from '../api/errors';
import type { CitationItem, RouteParams, StudentTutorWorkspaceData, TutorConversation, TutorMessage, TutorMode, WorkspaceData } from '../domain';
import type { DataAdapter } from './port';
import type { LiveIdentitySession } from './live-identity';

type Row = Record<string, unknown>;
const tutorUnavailable = 'Trợ lý AI Lumi hiện chưa sẵn sàng trên máy chủ.';
function invalid(): never { throw new ApiError('CONTRACT_MISMATCH', 'Dữ liệu trợ lý AI chưa đúng hợp đồng.', 502); }
function record(value: unknown): Row { return typeof value === 'object' && value !== null && !Array.isArray(value) ? value as Row : invalid(); }
function string(value: unknown): string { return typeof value === 'string' ? value : invalid(); }
function optionalString(value: unknown): string | undefined { return value == null ? undefined : string(value); }
function isUuid(value: unknown): value is string { return typeof value === 'string' && /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(value); }
function apiError(response: Response, body: unknown, mutation: boolean): ApiError {
  const envelope = typeof body === 'object' && body !== null ? body as { error?: { code?: string; message?: string; correlation_id?: string } } : undefined;
  const error = envelope?.error;
  return new ApiError(
    typeof error?.code === 'string' ? error.code : 'AI_UNAVAILABLE',
    typeof error?.message === 'string' ? error.message : 'Dịch vụ trợ lý đang tạm thời gián đoạn.',
    response.status,
    mutation && response.status >= 500 ? 'unknown' : 'rejected',
    typeof error?.correlation_id === 'string' ? error.correlation_id : response.headers.get('X-Correlation-ID') ?? undefined,
    response.headers.get('Retry-After') ?? undefined,
  );
}
function parseDate(value: unknown): string {
  const date = new Date(string(value));
  return Number.isFinite(date.getTime()) ? date.toISOString() : invalid();
}

function decodeCitation(value: unknown, classId: string): CitationItem | undefined {
  const citation = record(value), location = citation.location == null ? {} : record(citation.location);
  if (citation.masked === true || !isUuid(citation.document_id)) return undefined;
  const documentId = citation.document_id;
  const sourceVersionId = isUuid(citation.source_id) ? citation.source_id : undefined;
  const page = Number.isInteger(location.page) && (location.page as number) >= 1 ? location.page as number : undefined;
  const slide = Number.isInteger(location.slide) && (location.slide as number) >= 1 ? location.slide as number : undefined;
  const section = optionalString(location.section);
  const locator = page ? `Trang ${page}` : slide ? `Slide ${slide}` : section ?? 'Vị trí trong tài liệu';
  const readerHref = sourceVersionId
    ? `${routeHref('s.reader', { classId, documentId }) ?? `/student/classes/${encodeURIComponent(classId)}/documents/${encodeURIComponent(documentId)}`}${page ? `?page=${page}` : slide ? `?slide=${slide}` : ''}`
    : '#';
  return {
    id: `${documentId}:${locator}:${sourceVersionId ?? 'version-unavailable'}`,
    documentId,
    ...(sourceVersionId ? { sourceVersionId } : {}),
    documentTitle: optionalString(location.document_name) ?? 'Tài liệu lớp',
    locator,
    pageNumber: page,
    excerpt: optionalString(citation.quote) ?? '',
    readerHref,
    isAccessible: sourceVersionId !== undefined,
  };
}

function decodeMessage(value: unknown, classId: string, conversationId: string): TutorMessage {
  const row = record(value), role = string(row.role).toUpperCase(), status = string(row.status);
  if (role !== 'USER' && role !== 'ASSISTANT') return invalid();
  const rendered = row.rendered == null ? {} : record(row.rendered);
  const claims = Array.isArray(rendered.claims) ? rendered.claims.map(record) : [];
  const content = role === 'USER'
    ? optionalString(row.content) ?? ''
    : claims.map(claim => optionalString(claim.text) ?? '').filter(Boolean).join('\n\n')
      || optionalString(rendered.notice)
      || '';
  const citations = claims.flatMap(claim => Array.isArray(claim.citations)
    ? claim.citations.map(item => decodeCitation(item, classId)).filter((item): item is CitationItem => item !== undefined)
    : []);
  const mode = row.mode === 'STEP_BY_STEP' ? 'STEP_BY_STEP' : row.mode === 'QUICK_QA' ? 'QUICK_QA' : invalid();
  const step = rendered.step == null ? undefined : record(rendered.step);
  const stepState = step?.state;
  return {
    id: string(row.id),
    conversationId,
    role: role === 'USER' ? 'user' : 'assistant',
    content,
    timestamp: parseDate(row.created_at),
    ...(step && Number.isInteger(step.step_number) ? { stepNumber: step.step_number as number } : {}),
    ...(step && Number.isInteger(step.total_steps) ? { totalSteps: step.total_steps as number } : {}),
    ...(stepState === 'PLANNED' || stepState === 'HINT' || stepState === 'IN_PROGRESS'
      || stepState === 'SOLVED' || stepState === 'REVEALED' ? { stepState } : {}),
    knowledgeType: claims.some(claim => claim.basis === 'source') ? 'CLASS_SOURCE' : 'GENERAL_KNOWLEDGE',
    citations,
    isStreaming: status === 'STREAMING',
    isFailed: status === 'FAILED',
    isIncomplete: ['insufficient_evidence', 'partially_answered', 'source_access_revoked'].includes(String(rendered.status)),
  };
}

function decodeConversation(value: unknown, classId: string): TutorConversation {
  const row = record(value);
  if (row.class_id !== classId) return invalid();
  return {
    id: string(row.id),
    classId,
    title: string(row.title),
    updatedAt: parseDate(row.updated_at),
    preview: '',
    messages: [],
  };
}

async function readError(response: Response, mutation: boolean): Promise<ApiError> {
  let body: unknown;
  try { body = await response.json(); } catch { body = null; }
  return apiError(response, body, mutation);
}

function unavailable(error: unknown): never {
  if (error instanceof ApiError && (error.status === 0 || error.status >= 500)) {
    throw new ApiError(
      'UNAVAILABLE',
      tutorUnavailable,
      503,
      error.outcome,
      error.correlationId,
      error.retryAfter,
    );
  }
  throw error;
}

export function createLiveTutorPort(
  session: LiveIdentitySession,
  loadCore: (routeId: string, params: RouteParams, signal?: AbortSignal) => Promise<WorkspaceData>,
  loadDocuments: (routeId: string, params: RouteParams, signal?: AbortSignal) => Promise<WorkspaceData>,
): DataAdapter['tutor'] & { loadWorkspace(routeId: string, params: RouteParams, signal?: AbortSignal): Promise<WorkspaceData> } {
  const activeMessageIds = new Map<string, string>();

  const createConversation: DataAdapter['tutor']['createConversation'] = async (classId, title) => session.authenticated(async request => {
    const value = record(await request('aiTutorConversationCreate', {
      pathParams: { classId },
      body: { title: title?.trim() || 'Cuộc trò chuyện mới', default_mode: 'QUICK_QA' satisfies TutorMode },
    }),);
    return {
      id: string(value.id),
      classId,
      title: title?.trim() || 'Cuộc trò chuyện mới',
      updatedAt: new Date().toISOString(),
      preview: '',
      messages: [],
    };
  }, true).catch(unavailable);

  const listMessages: NonNullable<DataAdapter['tutor']['listMessages']> = async (
    classId,
    conversationId,
    signal,
  ) => {
    try {
      return await session.authenticated(async request => {
        const value = await request('aiTutorMessages', {
          pathParams: { conversationId },
          query: { limit: 100 },
          signal,
        });
        if (!Array.isArray(value)) return invalid();
        return value.map(row => decodeMessage(row, classId, conversationId));
      });
    } catch (error) {
      unavailable(error);
    }
  };

  const sendMessage: DataAdapter['tutor']['sendMessage'] = async input => {
    let assistant: TutorMessage | undefined;
    let buffer = '';
    let eventName = '';
    let dataLines: string[] = [];
    const processBlock = (block: string) => {
      for (const line of block.split(/\r?\n/)) {
        if (line.startsWith('event:')) eventName = line.slice(6).trim();
        else if (line.startsWith('data:')) dataLines.push(line.slice(5).trimStart());
      }
      if (!dataLines.length) { eventName = ''; return; }
      const payloadText = dataLines.join('\n');
      dataLines = [];
      if (eventName === 'start') {
        try { activeMessageIds.set(input.conversationId, string(record(JSON.parse(payloadText)).message_id)); }
        catch { throw new ApiError('CONTRACT_MISMATCH', 'Phản hồi bắt đầu của Tutor chưa đúng hợp đồng.', 502); }
      } else if (eventName === 'message') {
        let decoded: TutorMessage;
        try { decoded = decodeMessage(JSON.parse(payloadText), input.classId, input.conversationId); }
        catch (error) { if (error instanceof ApiError) throw error; throw new ApiError('CONTRACT_MISMATCH', 'Phản hồi của Tutor chưa đúng hợp đồng.', 502); }
        if (decoded.role === 'assistant') {
          assistant = decoded;
          input.onChunk?.(decoded.content);
          if (!decoded.isStreaming) activeMessageIds.delete(input.conversationId);
        }
      } else if (eventName === 'error') {
        throw new ApiError('AI_UNAVAILABLE', 'Dịch vụ trợ lý chưa thể hoàn tất câu trả lời.', 503, 'unknown');
      }
      eventName = '';
    };

    try {
      await session.authenticatedFetch(async (fetcher, accessToken) => {
      const combinedSignal = input.signal
        ? AbortSignal.any([input.signal, AbortSignal.timeout(180_000)])
        : AbortSignal.timeout(180_000);
      let response: Response;
      try {
        response = await fetcher(`/api/v1/tutor/conversations/${encodeURIComponent(input.conversationId)}/messages`, {
          method: 'POST',
          headers: { Accept: 'text/event-stream', 'Content-Type': 'application/json', Authorization: `Bearer ${accessToken}` },
          credentials: 'include',
          cache: 'no-store',
          redirect: 'manual',
          signal: combinedSignal,
          body: JSON.stringify({
            operation: input.operation ?? 'ASK',
            mode: input.mode,
            text: input.content,
            ...(input.isRetry && input.retryUserMessageId ? { retry_of_message_id: input.retryUserMessageId } : {}),
          }),
        });
      } catch (error) {
        if (input.signal?.aborted) throw error;
        throw new ApiError('CONNECTION_ERROR', 'Chưa kết nối được máy chủ AI.', 0, 'unknown');
      }
      if (!response.ok) throw await readError(response, true);
      if (!response.headers.get('content-type')?.toLowerCase().includes('text/event-stream') || !response.body) {
        throw new ApiError('CONTRACT_MISMATCH', 'Phản hồi Tutor không phải luồng SSE.', 502, 'unknown');
      }
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      while (true) {
        const part = await reader.read();
        buffer += decoder.decode(part.value, { stream: !part.done });
        let boundary: number;
        while ((boundary = buffer.search(/\r?\n\r?\n/)) >= 0) {
          const block = buffer.slice(0, boundary);
          const separator = buffer.slice(boundary).match(/^\r?\n\r?\n/)?.[0] ?? '\n\n';
          buffer = buffer.slice(boundary + separator.length);
          processBlock(block);
        }
        if (part.done) break;
      }
      if (buffer.trim()) processBlock(buffer);
      if (!assistant) throw new ApiError('INVALID_RESPONSE', 'Tutor kết thúc luồng mà không có message.', 502, 'unknown');
      if (assistant.isFailed) throw new ApiError('AI_UNAVAILABLE', 'AI chưa thể hoàn tất câu trả lời.', 503, 'unknown');
      return assistant;
      }, true).then(value => { assistant = value; });
    } catch (error) {
      unavailable(error);
    }

    return assistant ?? invalid();
  };

  const stopStreaming: DataAdapter['tutor']['stopStreaming'] = async conversationId => session.authenticated(async request => {
    const messageId = activeMessageIds.get(conversationId);
    if (!messageId) throw new ApiError('CONTRACT_MISMATCH', 'Không có message ID để xác nhận dừng Tutor.', 409);
    const response = record(await request('aiTutorStop', { pathParams: { conversationId, messageId }, body: {} }),);
    if (typeof response.stopped !== 'boolean') invalid();
    activeMessageIds.delete(conversationId);
  }, true).catch(unavailable);

  return {
    updateConfig: async () => { throw new ApiError('UNAVAILABLE', 'Cấu hình Tutor hiện chưa có DTO tương thích với giao diện giáo viên.', 503); },
    createConversation,
    listMessages,
    sendMessage,
    stopStreaming,
    async loadWorkspace(routeId, params, signal) {
      if (routeId === 't.tutor') {
        return { kind: 'unavailable', message: 'TutorConfig API chưa tương thích với cấu hình chỉ dẫn hiện trên giao diện.' };
      }
      if (routeId !== 's.tutor') return { kind: 'unavailable', message: 'Không tìm thấy luồng Tutor.' };
      const classId = params.classId;
      if (!classId) return { kind: 'unavailable', message: 'Thiếu mã lớp trong đường dẫn.' };
      const user = session.currentUser() ?? await session.identity.restore();
      if (!user || !user.roles.includes('STUDENT') || user.status !== 'ACTIVE') {
        return { kind: 'unavailable', message: 'Phiên học sinh không còn hoạt động.' };
      }
      const classData = await loadCore('s.overview', { classId }, signal);
      if (classData.kind !== 'ready' || !classData.classSummary) return classData;
      const [conversationPayload, documentData, d6Payload, notesData] = await Promise.all([
        session.authenticated(request => request('aiTutorConversationList', { pathParams: { classId }, query: { limit: 50 }, signal })),
        loadDocuments('s.documents', { classId }, signal),
        session.authenticated(request => request('learningOwnActiveAssessmentAttempts', { pathParams: { classId }, signal })),
        loadDocuments('s.notes', { classId }, signal),
      ]);
      if (documentData.kind !== 'ready' || !Array.isArray(documentData.classDocuments)) return documentData;
      const conversationRows = Array.isArray(conversationPayload) ? conversationPayload : invalid();
      const conversations = conversationRows.map(row => decodeConversation(row, classId));
      const activeConversationId = params.compose === 'new'
        ? null
        : params.conversationId && conversations.some(item => item.id === params.conversationId)
          ? params.conversationId
          : conversations[0]?.id ?? null;
      if (activeConversationId) {
        const messagesPayload = await session.authenticated(request => request('aiTutorMessages', {
          pathParams: { conversationId: activeConversationId }, query: { limit: 50 }, signal,
        }));
        if (!Array.isArray(messagesPayload)) invalid();
        const active = conversations.find(item => item.id === activeConversationId);
        if (active) active.messages = messagesPayload.map(row => decodeMessage(row, classId, activeConversationId));
      }
      const d6 = record(d6Payload);
      if (d6.classroom_id !== classId || d6.user_id !== user.id || !Array.isArray(d6.items)) invalid();
      const activeAttempt = d6.items.map(record)[0];
      const docs = documentData.classDocuments;
      const lastAssistant = activeConversationId
        ? conversations.find(item => item.id === activeConversationId)?.messages.filter(item => item.role === 'assistant').slice(-1)[0]
        : undefined;
      const tutorWorkspace: StudentTutorWorkspaceData = {
        classSummary: classData.classSummary,
        conversations,
        activeConversationId,
        isOfficialAssessmentActive: !!activeAttempt,
        ...(activeAttempt ? {
          assessmentTitle: string(activeAttempt.assessment_title),
          assessmentHref: assessmentAttemptHref({ classId, assessmentId: string(activeAttempt.assignment_id), attemptId: string(activeAttempt.attempt_id) }),
        } : {}),
        classHasSources: docs.length > 0,
        citations: lastAssistant?.citations ?? [],
        quickNotes: notesData.kind === 'ready' ? notesData.studentNotes ?? [] : [],
        quickNotesAvailable: notesData.kind === 'ready',
      };
      return { kind: 'ready', classSummary: classData.classSummary, tutorWorkspace, pendingCapabilities: [] };
    },
  };
}
