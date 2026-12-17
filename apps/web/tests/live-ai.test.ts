import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import test from 'node:test';
import { aiOperations, aiOperationPath, type AiOperationId } from '../src/lib/api/ai-operations';
import { ApiError } from '../src/lib/api/errors';
import { createAiHttpClient } from '../src/lib/api/http';
import { createAiProxy } from '../src/lib/api/proxy';
import { createLiveAi, decodeTutorMedia } from '../src/lib/data/live-ai';
import { createLiveExamStudio } from '../src/lib/data/live-exam-studio';
import { createLiveAssessment } from '../src/lib/data/live-assessment';
import { createLiveCore } from '../src/lib/data/live-core';
import { createLiveIdentitySession } from '../src/lib/data/live-identity';
import { createLivePracticeAuthoring } from '../src/lib/data/live-practice-authoring';
import type { DocumentItem, PersonalNoteItem } from '../src/lib/domain';

const classId = randomUUID(), conversationId = randomUUID(), otherConversationId = randomUUID();
const messageId = randomUUID(), jobId = randomUUID(), draftId = randomUUID(), documentId = randomUUID();
const documentVersionId = randomUUID(), assessmentId = randomUUID(), practiceId = randomUUID(), attemptId = randomUUID();
const userId = randomUUID(), schoolId = randomUUID();
const pathParams = { classId, conversationId, messageId, jobId, draftId, rowIndex: '0' };
const now = new Date().toISOString();
const classPath = `/classes/${classId}`;
const configPath = classPath + '/tutor/config';
const conversationsPath = classPath + '/tutor/conversations';
const messagesPath = `/tutor/conversations/${conversationId}/messages`;
const stopPath = messagesPath + `/${messageId}/stop`;
const quizPath = classPath + '/quiz';
const web = 'https://web.example';
const upstream = 'https://ai.example';
const sourceId = 'source-content-hash';
const errorResponse = (status: number, code: string) => Response.json({ error: { code, message: 'Dịch vụ chưa thể hoàn tất yêu cầu.' } }, { status });
const event = (name: string, data: unknown, line = '\n') => `event: ${name}${line}data: ${JSON.stringify(data)}${line}${line}`;
const start = event('start', { message_id: messageId }, '\r\n');
const streamHeaders = { 'Content-Type': 'text/event-stream; charset=utf-8' };
const parts = (path: string) => path.slice(1).split('/');

test('AI proxy forwards only the contracted operations, query keys and headers', async () => {
  const calls: { url: URL; init?: RequestInit }[] = [];
  let responseStatus = 200;
  let responseType = 'application/json';
  const proxy = createAiProxy(() => upstream, async (input, init) => {
    calls.push({ url: new URL(String(input)), init });
    return new Response('{}', {
      status: responseStatus, headers: { 'Content-Type': responseType, 'Set-Cookie': 'ignored', 'X-Correlation-ID': messageId },
    });
  }, () => web);

  for (const [id, operation] of Object.entries(aiOperations)) {
    const path = aiOperationPath(id as AiOperationId, pathParams);
    const url = new URL(`/api/ai/v1${path}?limit=8&private=true`, web);
    responseStatus = operation.status;
    responseType = operation.mode === 'sse' ? 'text/event-stream' : 'application/json';
    const headers = {
      Authorization: 'Bearer test-token', Origin: web, 'Content-Type': 'application/json',
      Accept: 'application/json', 'X-Correlation-ID': messageId, Cookie: 'refresh=private', 'X-Service-Key': 'secret',
    };
    const request = new Request(url, { method: operation.method, headers, body: operation.method === 'GET' || operation.method === 'DELETE' ? undefined : '{"test":true}' });
    const response = await proxy(request, parts(path));
    assert.equal(response.status, operation.status);
    assert.equal(response.headers.get('Cache-Control'), 'no-store');
    assert.equal(response.headers.get('X-Content-Type-Options'), 'nosniff');
    assert.equal(response.headers.get('Set-Cookie'), null);
    assert.equal(response.headers.get('X-Correlation-ID'), messageId);
    assert.equal(response.headers.get('X-Accel-Buffering'), operation.mode === 'sse' ? 'no' : null);
    const call = calls.at(-1)!;
    assert.equal(call.url.href, upstream + '/api/v1' + path + (operation.query.includes('limit') ? '?limit=8' : ''));
    assert.equal(call.init?.redirect, 'manual');
    assert.equal(call.init?.method, operation.method);
    if (operation.method !== 'GET' && operation.method !== 'DELETE') assert.equal(new TextDecoder().decode(call.init?.body as ArrayBuffer), '{"test":true}');
    const forwarded = new Headers(call.init?.headers);
    assert.equal(forwarded.get('Authorization'), headers.Authorization);
    assert.equal(forwarded.get('X-Correlation-ID'), messageId);
    assert.equal(forwarded.get('Content-Type'), 'application/json');
    assert.equal(forwarded.get('Accept'), operation.mode === 'sse' ? 'text/event-stream' : 'application/json');
    for (const name of ['Origin', 'Cookie', 'X-Service-Key']) assert.equal(forwarded.get(name), null);
    assert.equal(await response.text(), '{}');
  }
  assert.equal(calls.length, 27);
});

test('AI proxy routes through Gateway BFF and preserves the validated browser origin', async () => {
  const gateway = 'https://gateway.example';
  const calls: { url: URL; headers: Headers }[] = [];
  const proxy = createAiProxy(() => gateway, async (input, init) => {
    calls.push({ url: new URL(String(input)), headers: new Headers(init?.headers) });
    return Response.json({ ok: true });
  }, () => web, undefined, true);
  const request = new Request(`${web}/api/ai/v1${messagesPath}`, {
    method: 'POST',
    headers: { Origin: web, Authorization: 'Bearer test-token', 'Content-Type': 'application/json' },
    body: '{}',
  });

  assert.equal((await proxy(request, parts(messagesPath))).status, 200);
  assert.equal(calls[0].url.href, `${gateway}/api/ai/v1${messagesPath}`);
  assert.equal(calls[0].headers.get('Origin'), web);

  const foreign = new Request(`${web}/api/ai/v1${messagesPath}`, {
    method: 'POST', headers: { Origin: 'https://cross.example' }, body: '{}',
  });
  assert.equal((await proxy(foreign, parts(messagesPath))).status, 403);
  assert.equal(calls.length, 1);
});

test('AI proxy rejects unlisted routes, traversal, invalid UUIDs, CSRF and broken upstreams', async () => {
  let sent = 0;
  const fetcher: typeof fetch = async () => {
    sent++;
    return new Response(null, { status: 307, headers: { Location: 'https://elsewhere.example' } });
  };
  const proxy = createAiProxy(() => upstream, fetcher, () => web);
  const req = (method = 'GET', origin?: string) => new Request(web, { method, headers: origin ? { Origin: origin } : {} });
  for (const path of ['/health/ready', '/internal/v1/explain-mistake', '/classes/../tutor/config',
    '/classes/%2e%2e/tutor/config', '/classes/%2F/tutor/config', '/classes/not-a-uuid/tutor/config',
    `/classes/${classId}/quiz/jobs/${jobId}/cells/-1/regenerate`,
    `/classes/${classId}/quiz/jobs/${jobId}/cells/01/regenerate`,
    `/classes/${classId}/quiz/jobs/${jobId}/cells/abc/regenerate`,
    `/classes/${classId}\n/tutor/config`, '/classes/\\/tutor/config', configPath + '/']) {
    assert.equal((await proxy(req(), parts(path))).status, 404);
  }
  assert.equal((await proxy(req('DELETE', web), parts(configPath))).status, 404);
  for (const origin of [undefined, 'https://cross.example']) {
    assert.equal((await proxy(req('PUT', origin), parts(configPath))).status, 403);
    assert.equal((await proxy(req('POST', origin), parts(messagesPath))).status, 403);
  }
  for (const value of [undefined, 'ftp://ai.example', 'https://user@ai.example', upstream + '/api/v1', upstream + '?untrusted=1', upstream + '/path/..']) {
    const response = await createAiProxy(() => value, fetcher)(req(), parts(configPath));
    assert.equal(response.status, 503);
    assert.equal((await response.json()).error.code, 'CONFIGURATION_ERROR');
  }
  assert.equal(sent, 0);
  const redirect = await proxy(req(), parts(configPath));
  assert.equal(redirect.status, 502);
  assert.equal(redirect.headers.get('Location'), null);
  const outage = await createAiProxy(() => upstream, async () => { throw new Error('offline'); })(req(), parts(configPath));
  assert.equal(outage.status, 503);
  assert.equal((await outage.json()).error.code, 'UPSTREAM_UNAVAILABLE');
});

test('AI proxy pipes SSE before the upstream finishes and preserves JSON errors', async () => {
  let controller!: ReadableStreamDefaultController<Uint8Array>;
  const body = new ReadableStream<Uint8Array>({ start(value) { controller = value; } });
  const proxy = createAiProxy(() => upstream, async () => new Response(body, { headers: streamHeaders }), () => web);
  const request = new Request(web, { method: 'POST', headers: { Origin: web } });
  const response = await proxy(request, parts(messagesPath));
  assert.equal(response.status, 200);
  assert.equal(response.headers.get('Content-Type'), streamHeaders['Content-Type']);
  assert.equal(response.headers.get('X-Accel-Buffering'), 'no');
  controller.enqueue(new TextEncoder().encode(start));
  const reader = response.body!.getReader();
  assert.equal(new TextDecoder().decode((await reader.read()).value), start);
  controller.close();
  assert.equal((await reader.read()).done, true);

  const denied = createAiProxy(() => upstream, async () => errorResponse(403, 'ASSESSMENT_LOCKED'), () => web);
  const rejected = await denied(new Request(web, { method: 'POST', headers: { Origin: web } }), parts(messagesPath));
  assert.equal(rejected.status, 403);
  assert.equal(rejected.headers.get('X-Accel-Buffering'), null);
  assert.equal((await rejected.json()).error.code, 'ASSESSMENT_LOCKED');
});

type Reply = (request: Request) => Response | Promise<Response>;
type TestDocumentContext = {
  listClassDocuments(classId: string, signal?: AbortSignal): Promise<DocumentItem[]>;
  listClassNotes(classId: string, signal?: AbortSignal): Promise<PersonalNoteItem[]>;
};

function harness(replies: Record<string, Reply>, roles = ['STUDENT'], documentContext?: TestDocumentContext) {
  const calls: string[] = [];
  let lost = 0;
  const fetcher: typeof fetch = async (input, init) => {
    const request = new Request(new URL(String(input), web), init);
    const { pathname } = new URL(request.url);
    const key = `${request.method} ${pathname}`;
    calls.push(key);
    if (['/api/v1/auth/refresh', '/api/v1/auth/login'].includes(pathname)) {
      return Response.json({ access_token: 'test-token', token_type: 'bearer', expires_in: 60 });
    }
    assert.equal(request.headers.get('Authorization'), 'Bearer test-token');
    if (pathname === '/api/v1/auth/logout') return new Response(null, { status: 204 });
    if (pathname === '/api/v1/users/me') return Response.json({
      id: userId, school_id: schoolId, roles, status: 'ACTIVE', display_name: 'Lumi', username: 'learner', email: null,
    });
    if (pathname === '/api/v1' + classPath) return Response.json({
      id: classId, name: 'Toán', grade_level: 9, status: 'ACTIVE', enrollment_mode: 'AUTO', membership_status: 'ACTIVE',
      teaching_role: roles.includes('LECTURER') ? 'PRIMARY' : null,
    });
    return replies[key]?.(request) ?? errorResponse(404, 'NOT_FOUND');
  };
  const session = createLiveIdentitySession({ fetcher, onLost: () => { lost++; } });
  const core = createLiveCore(session);
  const ai = createLiveAi(session, core, { pollDelayMs: 0, ...(documentContext ? { documentContext } : {}) });
  return {
    calls, session, ai, lost: () => lost,
    practice: createLivePracticeAuthoring(session, core, ai),
    assessment: createLiveAssessment(session, core, ai),
  };
}
const aiKey = (method: string, path: string) => method + ' /api/ai/v1' + path;
const learningKey = (method: string, path: string) => method + ' /api/learning/v1' + path;
const listKey = aiKey('GET', conversationsPath);
const historyKey = aiKey('GET', messagesPath);
const sendKey = aiKey('POST', messagesPath);
const lockKey = learningKey('GET', classPath + '/assessments');
const conversation = (id = conversationId) => ({ id, class_id: classId, title: 'Ôn tập', default_mode: 'STEP_BY_STEP', updated_at: now });
const citation = { source_id: sourceId, quote: 'Công thức trong tài liệu', location: { document_name: 'Tài liệu Toán', page: 7 } };
const assistant = {
  id: messageId, role: 'ASSISTANT', status: 'COMPLETED', mode: 'STEP_BY_STEP', content: null, created_at: now,
  rendered: { step: { step: 2, total_steps: 4 }, claims: [
    { text: 'Bắt đầu bằng công thức', basis: 'source', citations: [citation] },
    { text: 'Thay số', basis: 'source', citations: [citation, { source_id: 'revoked', masked: true, location: null, quote: 'Hidden' }] },
  ] },
};

test('student workspace loads owned history, masks revoked citations and selects only listed conversations', async () => {
  const unknownId = randomUUID();
  const h = harness({
    [listKey]: () => Response.json([conversation(), conversation(otherConversationId)]),
    [historyKey]: () => Response.json([
      { id: randomUUID(), role: 'USER', content: 'Giúp em giải bài này', status: 'COMPLETED', created_at: now }, assistant,
    ]),
    [aiKey('GET', `/tutor/conversations/${otherConversationId}/messages`)]: () => Response.json([]),
    [lockKey]: () => Response.json({ items: [] }),
  });
  const result = await h.ai.workspace.load('s.tutor', { classId, conversationId: unknownId });
  assert.equal(result.kind, 'ready');
  if (result.kind !== 'ready') return;
  const tutor = result.tutorWorkspace!;
  assert.equal(tutor.activeConversationId, conversationId);
  assert.equal(tutor.classHasSources, true);
  assert.equal(tutor.isOfficialAssessmentActive, false);
  const [user, response] = tutor.conversations[0].messages;
  assert.equal(user.role, 'user');
  assert.equal(user.content, 'Giúp em giải bài này');
  assert.equal(user.timestamp, now);
  assert.equal(response.content, 'Bắt đầu bằng công thức\n\nThay số');
  assert.equal(response.knowledgeType, 'CLASS_SOURCE');
  assert.equal(response.stepNumber, 2);
  assert.equal(response.totalSteps, 4);
  assert.deepEqual(tutor.citations.map(({ isAccessible, locator, excerpt, readerHref }) => ({ isAccessible, locator, excerpt, readerHref })), [
    { isAccessible: true, locator: 'Trang 7', excerpt: citation.quote, readerHref: `/student/classes/${classId}/documents` },
    { isAccessible: false, locator: '', excerpt: '', readerHref: '#' },
  ]);
  const selected = await h.ai.workspace.load('s.tutor', { classId, conversationId: otherConversationId });
  assert.equal(selected.kind === 'ready' && selected.tutorWorkspace?.activeConversationId, otherConversationId);
  const fresh = await h.ai.workspace.load('s.tutor', { classId, compose: 'new' });
  assert.equal(fresh.kind === 'ready' && fresh.tutorWorkspace?.activeConversationId, null);
  assert.equal(h.calls.filter(call => call.includes('/messages')).length, 2);
  assert.ok(h.calls.every(call => !call.includes(unknownId)));
});

test('legacy Document citations resolve a visible title from the current class roster', async () => {
  const legacyCitation = {
    source_id: documentVersionId,
    document_id: documentId,
    version: 3,
    quote: 'Native source evidence for regression.',
    location: { document_name: 'Tài liệu lớp học' },
  };
  const legacyAssistant = {
    ...assistant,
    rendered: { claims: [{ text: 'Native source evidence for regression.', basis: 'source', citations: [legacyCitation] }] },
  };
  const document: DocumentItem = {
    id: documentId, title: 'Phase 6 native RAG fixture', format: 'PDF', currentVersion: 3,
    activeVersionId: documentVersionId, processingStatus: 'READY', ownerId: userId,
    ownerName: 'Teacher', createdAt: now, updatedAt: now,
  };
  const h = harness({
    [listKey]: () => Response.json([conversation()]),
    [historyKey]: () => Response.json([legacyAssistant]),
    [lockKey]: () => Response.json({ items: [] }),
  }, ['STUDENT'], {
    listClassDocuments: async () => [document],
    listClassNotes: async () => [],
  });

  const result = await h.ai.workspace.load('s.tutor', { classId });
  assert.equal(result.kind, 'ready');
  if (result.kind !== 'ready') return;
  const citationResult = result.tutorWorkspace?.citations[0];
  assert.equal(citationResult?.documentTitle, 'Phase 6 native RAG fixture');
  assert.equal(citationResult?.isAccessible, true);
  assert.equal(
    citationResult?.readerHref,
    `/student/classes/${classId}/documents/${documentId}?version=3&quote=Native+source+evidence+for+regression.`,
  );
});

test('D6 lock skips Tutor history loading and handles 403 ASSESSMENT_LOCK_ACTIVE gracefully', async () => {
  const lockedByList = harness({
    [listKey]: () => Response.json([conversation()]),
    [historyKey]: () => errorResponse(403, 'ASSESSMENT_LOCK_ACTIVE'),
    [lockKey]: () => Response.json({ items: [{ id: assessmentId, active_attempt_id: attemptId, title: 'Bài kiểm tra' }] }),
  });
  const res1 = await lockedByList.ai.workspace.load('s.tutor', { classId });
  assert.equal(res1.kind, 'ready');
  if (res1.kind !== 'ready') return;
  assert.equal(res1.tutorWorkspace?.isOfficialAssessmentActive, true);
  assert.equal(res1.tutorWorkspace?.assessmentTitle, 'Bài kiểm tra');
  assert.equal(res1.tutorWorkspace?.assessmentHref, `/student/classes/${classId}/assessments/${assessmentId}/attempts/${attemptId}`);
  assert.equal(lockedByList.calls.filter(call => call.includes('/messages')).length, 0);

  const lockedCrossClass = harness({
    [listKey]: () => Response.json([conversation()]),
    [historyKey]: () => errorResponse(403, 'ASSESSMENT_LOCK_ACTIVE'),
    [lockKey]: () => Response.json({ items: [] }),
  });
  const res2 = await lockedCrossClass.ai.workspace.load('s.tutor', { classId });
  assert.equal(res2.kind, 'ready');
  if (res2.kind !== 'ready') return;
  assert.equal(res2.tutorWorkspace?.isOfficialAssessmentActive, true);
  assert.deepEqual(res2.tutorWorkspace?.conversations[0].messages, []);
});

test('Tutor history tolerates unavailable Learning and exposes unavailable AI', async () => {
  for (const status of [403, 404, 503]) {
    const h = harness({ [listKey]: () => Response.json([]), [lockKey]: () => errorResponse(status, 'UNAVAILABLE') });
    const result = await h.ai.workspace.load('s.tutor', { classId });
    assert.equal(result.kind === 'ready' && result.tutorWorkspace?.isOfficialAssessmentActive, false);
  }
  const h = harness({ [listKey]: () => errorResponse(503, 'UPSTREAM_UNAVAILABLE') });
  const result = await h.ai.workspace.load('s.tutor', { classId });
  assert.equal(result.kind, 'unavailable');
});

test('Tutor creates conversations and decodes split SSE events and terminal outcomes', async () => {
  let status = 'COMPLETED';
  let operation = 'ASK';
  const h = harness({
    [aiKey('POST', conversationsPath)]: async request => {
      assert.deepEqual(await request.json(), { title: 'Cuộc trò chuyện mới', default_mode: 'STEP_BY_STEP' });
      return Response.json({ id: conversationId }, { status: 201 });
    },
    [sendKey]: async request => {
      assert.equal(request.headers.get('Accept'), 'text/event-stream');
      assert.deepEqual(await request.json(), { mode: 'STEP_BY_STEP', operation, ...(operation === 'ASK' ? { text: 'Câu hỏi' } : {}) });
      if (status === 'LOCKED') return errorResponse(403, 'ASSESSMENT_LOCKED');
      if (status === 'NO_FINAL') return new Response(start, { headers: streamHeaders });
      const message = { ...assistant, status, rendered: status === 'COMPLETED' ? assistant.rendered : null };
      const payload = new TextEncoder().encode(start + event('message', message));
      const body = new ReadableStream<Uint8Array>({ start(controller) {
        for (let i = 0; i < payload.length; i += 7) controller.enqueue(payload.slice(i, i + 7));
        controller.close();
      } });
      return new Response(body, { headers: streamHeaders });
    },
  });
  assert.equal((await h.ai.tutor.createConversation(classId, '  ')).id, conversationId);
  const chunks: string[] = [];
  const input = { classId, conversationId, content: 'Câu hỏi', mode: 'STEP_BY_STEP' as const, onChunk: (chunk: string) => { chunks.push(chunk); } };
  const complete = await h.ai.tutor.sendMessage(input);
  assert.deepEqual(chunks, [complete.content]);
  assert.equal(complete.stepNumber, 2);
  assert.equal(complete.totalSteps, 4);
  status = 'STOPPED';
  const stopped = await h.ai.tutor.sendMessage(input);
  assert.equal(stopped.isIncomplete, true);
  assert.match(stopped.content, /đã dừng/);
  status = 'FAILED';
  assert.equal((await h.ai.tutor.sendMessage(input)).isFailed, true);
  status = 'LOCKED';
  await assert.rejects(h.ai.tutor.sendMessage(input), { code: 'ASSESSMENT_LOCKED', status: 403 });
  status = 'NO_FINAL';
  await assert.rejects(h.ai.tutor.sendMessage(input), { code: 'INVALID_RESPONSE', status: 502 });
  status = 'COMPLETED';
  operation = 'HINT';
  await h.ai.tutor.sendMessage({ ...input, operation: 'HINT' });
});

test('Tutor SSE forwards retrieving/generating/locating status frames and ignores unknown stages', async () => {
  const h = harness({
    [sendKey]: async () => {
      const payload = new TextEncoder().encode(
        start +
          event('status', { message_id: messageId, stage: 'retrieving' }) +
          event('status', { message_id: messageId, stage: 'verifying' }) +
          event('status', { message_id: messageId, stage: 'generating' }) +
          event('status', { message_id: messageId, stage: 'locating' }) +
          event('message', { ...assistant, status: 'COMPLETED' }),
      );
      return new Response(payload, { headers: streamHeaders });
    },
  });
  const stages: string[] = [];
  const complete = await h.ai.tutor.sendMessage({
    classId,
    conversationId,
    content: 'Câu hỏi',
    mode: 'QUICK_QA',
    onStatus: stage => {
      stages.push(stage);
    },
  });
  assert.equal(complete.id, messageId);
  assert.deepEqual(stages, ['retrieving', 'generating', 'locating']);
});

for (const early of [true, false]) {
  test(`Tutor Stop uses the real turn ID when requested ${early ? 'before' : 'after'} start`, async () => {
    let controller!: ReadableStreamDefaultController<Uint8Array>;
    const encoder = new TextEncoder();
    const body = new ReadableStream<Uint8Array>({ start(value) { controller = value; } });
    const h = harness({
      [sendKey]: () => new Response(body, { headers: streamHeaders }),
      [aiKey('POST', stopPath)]: () => {
        controller.enqueue(encoder.encode(event('message', { ...assistant, rendered: null, status: 'STOPPED' })));
        controller.close();
        return Response.json({ stopped: true });
      },
    });
    await h.ai.tutor.stopStreaming(conversationId);
    assert.equal(h.calls.length, 0);
    const answering = h.ai.tutor.sendMessage({ classId, conversationId, content: 'Câu hỏi', mode: 'STEP_BY_STEP' });
    if (!early) {
      controller.enqueue(encoder.encode(start));
      await new Promise<void>(resolve => setImmediate(resolve));
    }
    const stopped = h.ai.tutor.stopStreaming(conversationId);
    if (early) controller.enqueue(encoder.encode(start));
    const [message] = await Promise.all([answering, stopped]);
    assert.equal(message.isIncomplete, true);
    assert.equal(h.calls.filter(call => call === aiKey('POST', stopPath)).length, 1);
  });
}

test('SSE client rejects wrong media types and aborts a stalled stream', async () => {
  const options = { pathParams, body: { text: 'Câu hỏi' } };
  const mismatch = createAiHttpClient(() => null, async () => Response.json({}));
  await assert.rejects(mismatch('sendTutorMessage', options), { code: 'CONTRACT_MISMATCH' });
  const controller = new AbortController();
  let cancelled = false;
  const body = new ReadableStream<Uint8Array>({ cancel() { cancelled = true; } });
  const request = createAiHttpClient(() => null, async () => new Response(body, { headers: streamHeaders }));
  const promise = request('sendTutorMessage', { ...options, signal: controller.signal });
  await Promise.resolve();
  controller.abort();
  await assert.rejects(promise, { name: 'AbortError' });
  assert.equal(cancelled, true);
});

test('AI authentication clears unauthorized sessions and withholds SSE events after the session changes', async () => {
  const unauthorized = harness({ [listKey]: () => errorResponse(401, 'UNAUTHORIZED') });
  await assert.rejects(unauthorized.ai.workspace.load('s.tutor', { classId }), { status: 401 });
  assert.equal(unauthorized.lost(), 1);
  assert.equal(await unauthorized.session.identity.restore(), null);
  let controller!: ReadableStreamDefaultController<Uint8Array>;
  const body = new ReadableStream<Uint8Array>({ start(value) { controller = value; } });
  const h = harness({ [sendKey]: () => new Response(body, { headers: streamHeaders }) });
  const chunks: string[] = [];
  const result = h.ai.tutor.sendMessage({ classId, conversationId, mode: 'STEP_BY_STEP', content: 'Câu hỏi', onChunk: chunk => chunks.push(chunk) });
  const refused = assert.rejects(result, { code: 'SESSION_CHANGED', status: 401 });
  await new Promise<void>(resolve => setImmediate(resolve));
  await h.session.identity.logout();
  controller.enqueue(new TextEncoder().encode(start + event('message', assistant)));
  controller.close();
  await refused;
  assert.deepEqual(chunks, []);
});

test('teacher Tutor workspace reads only config and saves policy using expected_version', async () => {
  const policy = { allow_general_knowledge: true, hint_reveal_after: 3, allow_solution_reveal: false,
    guidance_level: 'balanced', max_answer_words: 120 };
  let version: number | null = null;
  const h = harness({
    [aiKey('GET', configPath)]: () => Response.json({ ...policy, version }),
    [aiKey('PUT', configPath)]: async request => {
      const body = await request.json();
      if (body.expected_version !== version) return errorResponse(409, 'CONFLICT');
      assert.deepEqual(body, { ...policy, guidance_level: 'strong', expected_version: version });
      version = (version ?? 0) + 1;
      return Response.json({ ...policy, guidance_level: 'strong', version });
    },
  }, ['LECTURER']);
  const load = () => h.ai.workspace.load('t.tutor', { classId });
  const initial = await load();
  if (initial.kind !== 'ready' || !initial.teacherTutorConfig?.policy) assert.fail('Missing teacher policy');
  const initialPolicy = initial.teacherTutorConfig.policy;
  assert.equal(initialPolicy.version, null);
  assert.equal(initialPolicy.allowSolutionReveal, false);
  const { version: expectedVersion, ...values } = initialPolicy;
  const update = h.ai.tutor.updatePolicyConfig!;
  const payload = { ...values, guidanceLevel: 'strong' as const, expectedVersion };
  assert.equal((await update(classId, payload)).policy?.version, 1);
  const loaded = await load();
  assert.equal(loaded.kind === 'ready' && loaded.teacherTutorConfig?.policy?.version, 1);
  await assert.rejects(update(classId, payload), { status: 409, code: 'CONFLICT' });
  assert.ok(h.calls.every(path => !path.includes('/conversations')));
});

const practiceEditor = {
  revision: '1', defaultPoints: 2, questionTypes: ['single_choice', 'multiple_choice', 'true_false', 'short_answer'],
  editor: {
    practiceId, classId, className: 'Toán', title: 'Luyện tập', topic: 'Đại số', versionLabel: 'V1',
    currentVersionNumber: 1, isDraft: true, questions: [], reviewedCount: 0, totalQuestions: 0, canPublish: false,
    availableClassSources: [{ id: documentId, title: 'Bài giảng', version: 2, isReady: true, documentVersionId, sourceId }],
  },
};
const assessmentDraft = {
  class_id: classId, assessment_id: assessmentId, revision: 1, status: 'DRAFT', version_number: 1,
  settings: {}, questions: [], rejection_reason: null, can_approve: true,
  available_sources: [{ document_id: documentId, title: 'Bài giảng', version: 2, accessible: true,
    document_version_id: documentVersionId, source_id: sourceId, locator: '' }],
};
const itemByType = {
  single_choice: { type: 'single_choice', stem: 'Tính tổng.', correct_answer: '4', distractors: [{ text: '5' }] },
  multiple_choice: { type: 'multiple_choice', stem: 'Chọn các giá trị.', correct_answers: ['4', '5'], distractors: [{ text: '9' }] },
  true_false: { type: 'true_false_4', context: 'Xét các mệnh đề.', statements: [
    { text: 'Một', truth: true }, { text: 'Hai', truth: false }, { text: 'Ba', truth: false }, { text: 'Bốn', truth: true },
  ] },
  short_answer: { type: 'short_answer', stem: 'Tính giá trị.', answer: { kind: 'number', value: '0.5', accepted: ['1/2'], tolerance: 0.02 } },
};
const practicePath = classPath + `/practices/${practiceId}/editor`;
const assessmentPath = classPath + `/assessments/${assessmentId}/draft`;
const quizJobs = quizPath + '/jobs';
function quizHarness(type: keyof typeof itemByType, purpose: 'PRACTICE' | 'ASSESSMENT_DRAFT',
  result: 'usable' | 'revoked' | 'failed' = 'usable', proposedCount?: number, focusTopic?: string) {
  let polls = 0;
  const count = purpose === 'PRACTICE' ? 1 : 2;
  const section = ['Đại số', 'Tổng'];
  const scope = [{ document_version_id: documentVersionId }];
  const focus = focusTopic ? { focus_topic: focusTopic } : {};
  const item = { ...itemByType[type], evidence: [{ source_id: sourceId, source_spans: [{ start: 2, end: 10 }] }] };
  return harness({
    [learningKey('GET', practicePath)]: () => Response.json(practiceEditor),
    [learningKey('GET', assessmentPath)]: () => Response.json(assessmentDraft),
    [aiKey('POST', quizPath + '/proposals')]: async req => {
      assert.deepEqual(await req.json(), { purpose, scope, total: count, ...focus });
      return Response.json(Array.from({ length: proposedCount ?? count }, (_, i) => ({ section, level: 'biet',
        type: i === 0 ? 'short_answer' : 'single_choice', count: 1 })));
    },
    [aiKey('POST', quizJobs)]: async req => {
      assert.deepEqual(await req.json(), { purpose, scope, matrix: [{ section, level: 'biet', type: item.type, count }], ...focus });
      return Response.json({ id: jobId, status: 'QUEUED' }, { status: 202 });
    },
    [aiKey('GET', quizJobs + '/' + jobId)]: () => Response.json({
      id: jobId, class_id: classId, status: ++polls === 1 ? 'RUNNING' : result === 'failed' ? 'FAILED' : 'COMPLETED',
    }),
    [aiKey('GET', quizJobs + '/' + jobId + '/items')]: () => Response.json([
      { id: randomUUID(), item: null }, { id: draftId, item: result === 'revoked' ? null : item },
    ]),
  }, ['LECTURER']);
}

for (const type of Object.keys(itemByType) as (keyof typeof itemByType)[]) {
  test(`Practice and Assessment convert AI ${type} into unreviewed questions (D1)`, async () => {
    const p = quizHarness(type, 'PRACTICE');
    const practiceScope = { classId, practiceId };
    const snapshot = await p.practice.load(practiceScope);
    assert.equal(snapshot.editor.availableClassSources[0].documentVersionId, documentVersionId);
    const proposed = await p.practice.propose({ ...practiceScope, expectedRevision: '1', sourceId: documentId, sourceVersion: 2, type });
    assert.equal(proposed.id, draftId);
    assert.equal(proposed.question.type, type);
    assert.equal(proposed.question.isReviewed, false);
    assert.equal(proposed.question.isAiProposed, true);
    assert.equal(proposed.question.points, 2);
    assert.equal(proposed.question.sourceRef?.documentId, documentId);
    assert.equal(p.calls.filter(call => call === learningKey('GET', practicePath)).length, 1);
    const a = quizHarness(type, 'ASSESSMENT_DRAFT');
    const questions = await a.assessment.generateQuestions({ classId, assessmentId, documentId, version: 2, type, instructions: '' });
    assert.equal(questions.length, 1);
    const [question] = questions;
    assert.equal(question.type, type);
    assert.equal(question.aiProposed, true);
    assert.equal(question.reviewed, false);
    assert.equal(question.source?.sourceId, sourceId);
    assert.equal(question.source?.documentVersionId, documentVersionId);
    assert.deepEqual(question.source?.wire?.source_spans, [{ start: 2, end: 10 }]);
    if (question.type === 'single_choice') {
      assert.equal(question.options.find(o => o.id === question.key)?.text, itemByType.single_choice.correct_answer);
    }
    if (question.type === 'multiple_choice') {
      const keySet = new Set(Array.isArray(question.key) ? question.key : []);
      assert.deepEqual(
        question.options.filter(o => keySet.has(o.id)).map(o => o.text).sort(),
        [...itemByType.multiple_choice.correct_answers].sort(),
      );
    }
    if (question.type === 'true_false') assert.deepEqual(question.key, { 'stmt-1': true, 'stmt-2': false, 'stmt-3': false, 'stmt-4': true });
    if (question.type === 'short_answer') {
      assert.equal(question.key, '0.5');
      assert.deepEqual(question.acceptedAnswers, ['1/2']);
      assert.equal(question.tolerance, 0.02);
    }
    assert.equal(a.calls.filter(call => call === aiKey('GET', quizJobs + '/' + jobId)).length, 2);
  });
}

test('single_choice AI batch distributes correct options across A, B, C, D positions', async () => {
  let polls = 0;
  const section = ['Đại số', 'Tổng'];
  const batchItems = [1, 2, 3, 4].map(n => ({
    id: randomUUID(),
    item: {
      type: 'single_choice',
      stem: `Câu hỏi ${n}?`,
      correct_answer: `Đúng ${n}`,
      distractors: [{ text: `Sai ${n}a` }, { text: `Sai ${n}b` }, { text: `Sai ${n}c` }],
      evidence: [{ source_id: sourceId, source_spans: [{ start: 0, end: 5 }] }],
    },
  }));
  const h = harness({
    [learningKey('GET', assessmentPath)]: () => Response.json(assessmentDraft),
    [aiKey('POST', quizPath + '/proposals')]: () => Response.json([{ section, level: 'biet', type: 'single_choice', count: 4 }]),
    [aiKey('POST', quizJobs)]: () => Response.json({ id: jobId, status: 'QUEUED' }, { status: 202 }),
    [aiKey('GET', quizJobs + '/' + jobId)]: () => Response.json({
      id: jobId, class_id: classId, status: ++polls === 1 ? 'RUNNING' : 'COMPLETED',
    }),
    [aiKey('GET', quizJobs + '/' + jobId + '/items')]: () => Response.json(batchItems),
  }, ['LECTURER']);
  const questions = await h.assessment.generateQuestions({
    classId, assessmentId, documentId, version: 2, type: 'single_choice', instructions: '', count: 4,
  });
  assert.equal(questions.length, 4);
  const keys = questions.map(q => q.key);
  assert.equal(new Set(keys).size, 4);
  assert.deepEqual([...keys].sort(), ['opt-1', 'opt-2', 'opt-3', 'opt-4']);
  questions.forEach((q, idx) => {
    assert.equal(q.type, 'single_choice');
    if (q.type === 'single_choice') {
      assert.equal(q.options.find(o => o.id === q.key)?.text, batchItems[idx].item.correct_answer);
    }
  });
});

test('AI quiz surfaces failed jobs and revoked items without inventing a question', async () => {
  for (const scenario of ['failed', 'revoked'] as const) {
    const h = quizHarness('single_choice', 'PRACTICE', scenario);
    await assert.rejects(h.practice.propose({
      classId, practiceId, sourceId: documentVersionId, sourceVersion: 2, type: 'single_choice', expectedRevision: '1',
    }), scenario === 'failed' ? { status: 502, code: 'QUIZ_JOB_FAILED' } : { status: 503, code: 'UNAVAILABLE' });
    assert.equal(h.calls.some(call => call.endsWith('/items')), scenario === 'revoked');
  }
});

test('Assessment uses its loaded source and fills the requested matrix count when AI proposes one slot', async () => {
  const h = quizHarness('single_choice', 'ASSESSMENT_DRAFT', 'usable', 1);
  const snapshot = await h.assessment.load('t.assessmentEditor', { classId, assessmentId });
  assert.equal(snapshot.kind, 'ready');
  const result = await h.assessment.generateQuestions({
    classId, assessmentId, documentId, version: 2, instructions: '', type: 'single_choice',
  });
  assert.equal(result.length, 1);
  assert.equal(h.calls.filter(call => call === learningKey('GET', assessmentPath)).length, 1);
});

test('Teacher focus topic is normalised and sent with both the proposal and the quiz job', async () => {
  const a = quizHarness('single_choice', 'ASSESSMENT_DRAFT', 'usable', undefined, 'Định lí Pythagore trong tam giác vuông');
  const questions = await a.assessment.generateQuestions({
    classId, assessmentId, documentId, version: 2, type: 'single_choice',
    instructions: '  Định lí Pythagore' + String.fromCharCode(10) + ' trong   tam giác vuông ',
  });
  assert.equal(questions.length, 1);
  const p = quizHarness('single_choice', 'PRACTICE', 'usable', undefined, 'lực ma sát');
  const proposed = await p.practice.propose({
    classId, practiceId, sourceId: documentId, sourceVersion: 2, type: 'single_choice', expectedRevision: '1', focusTopic: 'lực ma sát',
  });
  assert.equal(proposed.id, draftId);
  const tooLong = quizHarness('single_choice', 'PRACTICE');
  await assert.rejects(tooLong.ai.generateQuizDrafts({ classId, documentVersionId, type: 'single_choice', purpose: 'PRACTICE',
    count: 1, focusTopic: 'x'.repeat(301) }), { code: 'BAD_REQUEST', status: 400 });
  assert.ok(tooLong.calls.every(call => !call.includes('/quiz/')));
});

test('Exercise content asks for exercise rows and keeps their source in the job matrix', async () => {
  const scope = [{ document_version_id: documentVersionId }];
  const row = { section: 'Bài 2. Vận tốc', level: 'van_dung', count: 1 };
  const item = { ...itemByType.short_answer, evidence: [{ source_id: sourceId, source_spans: [{ start: 2, end: 10 }] }] };
  const h = harness({
    [aiKey('POST', quizPath + '/proposals')]: async req => {
      assert.deepEqual(await req.json(), { purpose: 'PRACTICE', scope, total: 1, content: 'exercise' });
      return Response.json([{ ...row, type: 'single_choice', source: 'exercise' }]);
    },
    [aiKey('POST', quizJobs)]: async req => {
      assert.deepEqual(await req.json(), {
        purpose: 'PRACTICE', scope, content: 'exercise', matrix: [{ ...row, type: 'short_answer', source: 'exercise' }],
      });
      return Response.json({ id: jobId, status: 'QUEUED' }, { status: 202 });
    },
    [aiKey('GET', quizJobs + '/' + jobId)]: () => Response.json({ id: jobId, class_id: classId, status: 'COMPLETED' }),
    [aiKey('GET', quizJobs + '/' + jobId + '/items')]: () => Response.json([{ id: draftId, item: { ...item, source: 'exercise' } }]),
  }, ['LECTURER']);
  const drafts = await h.ai.generateQuizDrafts({ classId, documentVersionId, type: 'short_answer', purpose: 'PRACTICE',
    count: 1, content: 'exercise' });
  assert.equal(drafts.length, 1);
  await assert.rejects(h.ai.generateQuizDrafts({ classId, documentVersionId, type: 'true_false', purpose: 'PRACTICE',
    count: 1, content: 'mixed' }), { code: 'BAD_REQUEST', status: 400 });
});

test('AI quiz polling is abortable before fetching items', async () => {
  const controller = new AbortController();
  const h = harness({
    [aiKey('POST', quizPath + '/proposals')]: () => Response.json([{ section: 'Đại số', level: 'biet', count: 1 }]),
    [aiKey('POST', quizJobs)]: () => Response.json({ id: jobId, status: 'QUEUED' }, { status: 202 }),
    [aiKey('GET', quizJobs + '/' + jobId)]: () => {
      controller.abort();
      return Response.json({ id: jobId, class_id: classId, status: 'RUNNING' });
    },
  }, ['LECTURER']);
  await assert.rejects(h.ai.generateQuizDrafts({ classId, documentVersionId, type: 'single_choice',
    purpose: 'PRACTICE', count: 1, signal: controller.signal }), { name: 'AbortError' });
  assert.ok(h.calls.every(call => !call.endsWith('/items')));
});

test('Student history workspace (s.history) loads read-only AI conversations and masks revoked citations', async () => {
  const revokedOnlyMessage = {
    id: messageId,
    role: 'ASSISTANT',
    status: 'COMPLETED',
    mode: 'STEP_BY_STEP',
    content: null,
    created_at: now,
    rendered: {
      status: 'source_access_revoked',
      claims: [],
      missing_parts: [],
      notice: 'Nội dung đã được ẩn do quyền truy cập nguồn thay đổi.',
    },
  };
  const h = harness({
    [listKey]: () => Response.json([conversation()]),
    [historyKey]: () => Response.json([
      { id: randomUUID(), role: 'USER', status: 'COMPLETED', mode: 'STEP_BY_STEP', content: 'Câu hỏi lịch sử', rendered: null, created_at: now },
      revokedOnlyMessage,
    ]),
  });
  const loaded = await h.ai.workspace.load('s.history', { classId });
  assert.equal(loaded.kind, 'ready');
  assert.equal(loaded.historyData?.conversations.length, 1);
  assert.equal(loaded.historyData?.conversations[0].messages[0].content, 'Câu hỏi lịch sử');
  assert.equal(loaded.historyData?.conversations[0].messages[1].content, 'Nội dung đã được ẩn do quyền truy cập nguồn thay đổi.');

  // When Core /classes/:classId returns 404 for an ended enrollment, readHistoryClass degrades to fallback summary
  const fallbackFetcher: typeof fetch = async (input, init) => {
    const request = new Request(new URL(String(input), web), init);
    const { pathname } = new URL(request.url);
    if (['/api/v1/auth/refresh', '/api/v1/auth/login'].includes(pathname)) {
      return Response.json({ access_token: 'test-token', token_type: 'bearer', expires_in: 60 });
    }
    if (pathname === '/api/v1/users/me') {
      return Response.json({ id: userId, school_id: schoolId, roles: ['STUDENT'], status: 'ACTIVE', display_name: 'Lumi', username: 'learner', email: null });
    }
    if (pathname === '/api/v1' + classPath) return errorResponse(404, 'NOT_FOUND');
    if (pathname === '/api/ai/v1' + conversationsPath) return Response.json([conversation()]);
    if (pathname === '/api/ai/v1' + messagesPath) return Response.json([revokedOnlyMessage]);
    return errorResponse(404, 'NOT_FOUND');
  };
  const fallbackSession = createLiveIdentitySession({ fetcher: fallbackFetcher });
  const fallbackAi = createLiveAi(fallbackSession, createLiveCore(fallbackSession));
  const fallbackLoaded = await fallbackAi.workspace.load('s.history', { classId });
  assert.equal(fallbackLoaded.kind, 'ready');
  assert.equal(fallbackLoaded.historyData?.summary.membershipStatus, 'ENDED');
  assert.equal(fallbackLoaded.historyData?.conversations[0].id, conversationId);
});

test('Tutor sendMessage forwards retry_of_message_id, CHECK/HINT/REVEAL payloads, and decodes HINT stepState', async () => {
  const retryUserId = randomUUID();
  const bodies: Record<string, unknown>[] = [];
  let nextStepState = 'HINT';
  const h = harness({
    [sendKey]: async request => {
      bodies.push(await request.json() as Record<string, unknown>);
      const payload = new TextEncoder().encode(
        start +
          event('message', {
            ...assistant,
            status: 'COMPLETED',
            rendered: {
              ...assistant.rendered,
              step: { state: nextStepState, step: 2, total_steps: 4 },
            },
          }),
      );
      return new Response(payload, { headers: streamHeaders });
    },
  });

  const hintMsg = await h.ai.tutor.sendMessage({
    classId,
    conversationId,
    content: '',
    mode: 'STEP_BY_STEP',
    operation: 'HINT',
  });
  assert.equal(hintMsg.stepState, 'HINT');

  nextStepState = 'IN_PROGRESS';
  const checked = await h.ai.tutor.sendMessage({
    classId,
    conversationId,
    content: 'x = 2',
    mode: 'STEP_BY_STEP',
    operation: 'CHECK',
  });
  assert.equal(checked.stepState, 'IN_PROGRESS');

  nextStepState = 'REVEALED';
  const revealed = await h.ai.tutor.sendMessage({
    classId,
    conversationId,
    content: '',
    mode: 'STEP_BY_STEP',
    operation: 'REVEAL',
  });
  assert.equal(revealed.stepState, 'REVEALED');

  await h.ai.tutor.sendMessage({
    classId,
    conversationId,
    content: 'Thử lại câu hỏi',
    mode: 'QUICK_QA',
    isRetry: true,
    retryUserMessageId: retryUserId,
  });

  assert.deepEqual(bodies, [
    { operation: 'HINT', mode: 'STEP_BY_STEP' },
    { operation: 'CHECK', mode: 'STEP_BY_STEP', text: 'x = 2' },
    { operation: 'REVEAL', mode: 'STEP_BY_STEP' },
    { operation: 'ASK', mode: 'QUICK_QA', text: 'Thử lại câu hỏi', retry_of_message_id: retryUserId },
  ]);
});

test('Tutor listMessages fetches and decodes conversation messages in place with masked citations preserved', async () => {
  const h = harness({
    [historyKey]: () =>
      Response.json([
        { id: randomUUID(), role: 'USER', content: 'Hỏi về đạo hàm', status: 'COMPLETED', created_at: now },
        assistant,
      ]),
  });

  const messages = await h.ai.tutor.listMessages!(classId, conversationId);
  assert.equal(messages.length, 2);
  assert.equal(messages[0].role, 'user');
  assert.equal(messages[0].content, 'Hỏi về đạo hàm');
  assert.equal(messages[1].role, 'assistant');
  assert.equal(messages[1].stepNumber, 2);
  assert.equal(messages[1].citations?.length, 2);
  assert.equal(messages[1].citations?.[0].isAccessible, true);
  assert.equal(messages[1].citations?.[1].isAccessible, false);
  assert.equal(messages[1].citations?.[1].excerpt, '');
  assert.equal(h.calls.filter(call => call === historyKey).length, 1);

  const controller = new AbortController();
  controller.abort();
  await assert.rejects(h.ai.tutor.listMessages!(classId, conversationId, controller.signal), { name: 'AbortError' });
});

test('AI quiz handles manual short answers, error_code status mapping, malformed items, and TEACHER_LIBRARY batch drafts', async () => {
  const libDocId = randomUUID();
  const libVerId = randomUUID();
  let polls = 0;
  const h = harness({
    [learningKey('GET', practicePath)]: () => Response.json({
      ...practiceEditor,
      editor: {
        ...practiceEditor.editor,
        availableClassSources: [
          ...practiceEditor.editor.availableClassSources,
          { id: libDocId, title: 'Sách riêng GV', version: 1, isReady: true, documentVersionId: libVerId, sourceId: 'lib-src', accessScope: 'TEACHER_LIBRARY' },
        ],
      },
    }),
    [learningKey('GET', assessmentPath)]: () => Response.json({
      ...assessmentDraft,
      author_name: 'Cô Hà',
      available_sources: [
        { document_id: libDocId, title: 'Sách riêng GV', version: 1, accessible: true, document_version_id: libVerId, source_id: 'lib-src', locator: '', access_scope: 'TEACHER_LIBRARY' },
      ],
    }),
    [aiKey('POST', quizPath + '/proposals')]: async req => {
      const body = await req.json() as { total: number };
      return Response.json([{ section: 'Giải tích', level: 'biet', count: body.total }]);
    },
    [aiKey('POST', quizJobs)]: () => Response.json({ id: jobId, status: 'QUEUED' }, { status: 202 }),
    [aiKey('GET', quizJobs + '/' + jobId)]: () => Response.json({
      id: jobId, class_id: classId, status: ++polls === 1 ? 'RUNNING' : 'COMPLETED', error_code: null,
    }),
    [aiKey('GET', quizJobs + '/' + jobId + '/items')]: () => Response.json([
      { id: randomUUID(), item: { type: 'short_answer', stem: '' } },
      { id: randomUUID(), item: { type: 'short_answer', stem: 'Chứng minh tính liên tục.', answer: null, manual_grading_required: true, evidence: [{ source_id: 'lib-src', source_spans: [{ page: 7, start: 0, end: 12 }] }] } },
      { id: draftId, item: { type: 'short_answer', stem: 'Tính giới hạn.', expected_answer: '1', evidence: [{ source_id: 'lib-src', source_spans: [{ page: 9 }] }] } },
    ]),
  }, ['LECTURER']);

  const batch = await h.practice.proposeBatch!({
    classId, practiceId, expectedRevision: '1', sourceId: libDocId, sourceVersion: 1, type: 'short_answer', count: 2,
  });
  assert.equal(batch.length, 2);
  assert.equal(batch[0].question.type, 'short_answer');
  if (batch[0].question.type === 'short_answer') {
    assert.equal(batch[0].question.manualGradingRequired, true);
    assert.equal(batch[0].question.expectedAnswer, '');
  }
  assert.equal(batch[0].question.sourceRef?.pageNumber, 7);
  assert.equal(batch[0].question.sourceRef?.accessScope, 'TEACHER_LIBRARY');

  polls = 0;
  const generated = await h.assessment.generateQuestions({
    classId, assessmentId, documentId: libDocId, version: 1, type: 'short_answer', instructions: '', count: 3,
  });
  assert.equal(generated.length, 2);
  assert.equal(generated[0].manualGradingRequired, true);
  assert.equal(generated[0].key, '');
  assert.equal(generated[0].source?.accessScope, 'TEACHER_LIBRARY');
  assert.equal(generated[1].source?.locator, 'Trang 9');

  for (const [errorCode, expectedStatus] of [['NO_USABLE_UNITS', 502], ['SOURCE_ACCESS_REVOKED', 403]] as const) {
    const failedHarness = harness({
      [learningKey('GET', practicePath)]: () => Response.json(practiceEditor),
      [aiKey('POST', quizPath + '/proposals')]: () => Response.json([{ section: 'Giải tích', level: 'biet', count: 1 }]),
      [aiKey('POST', quizJobs)]: () => Response.json({ id: jobId, status: 'QUEUED' }, { status: 202 }),
      [aiKey('GET', quizJobs + '/' + jobId)]: () => Response.json({
        id: jobId, class_id: classId, status: 'FAILED', error_code: errorCode,
      }),
    }, ['LECTURER']);
    await assert.rejects(
      failedHarness.practice.propose({ classId, practiceId, expectedRevision: '1', sourceId: documentId, sourceVersion: 2, type: 'short_answer' }),
      (err: unknown) => err instanceof ApiError && err.code === errorCode && err.status === expectedStatus,
    );
  }
});

test('Quiz supports section discovery, level/option overrides, live progress/shortages, abort cancel, and regenerate with instruction', async () => {
  let polls = 0;
  let cancelledJobs = 0;
  let reviewCalls = 0;
  const item = {
    ...itemByType.single_choice,
    stem: 'Câu hỏi đã kiểm chứng.',
    evidence: [{ source_id: sourceId, source_spans: [{ page: 4, start: 2, end: 10 }] }],
  };
  const regeneratedItem = {
    ...itemByType.single_choice,
    stem: 'Câu hỏi mới sau khi chỉnh sửa?',
    evidence: [{ source_id: sourceId, source_spans: [{ page: 5, start: 0, end: 8 }] }],
  };

  const h = harness({
    [learningKey('GET', practicePath)]: () => Response.json(practiceEditor),
    [learningKey('GET', assessmentPath)]: () => Response.json(assessmentDraft),
    [aiKey('POST', quizPath + '/sections')]: async req => {
      assert.deepEqual(await req.json(), { scope: [{ document_version_id: documentVersionId }], content: 'theory' });
      return Response.json([
        {
          document_version_id: documentVersionId,
          section_path: ['Chương 1', 'Bài 2'],
          label: 'Chương 1 > Bài 2',
          theory_units: 3,
          exercise_units: 1,
        },
      ]);
    },
    [aiKey('POST', quizPath + '/proposals')]: async req => {
      assert.deepEqual(await req.json(), {
        purpose: 'PRACTICE',
        scope: [{ document_version_id: documentVersionId, section_paths: [['Chương 1', 'Bài 2']] }],
        total: 2,
        content: 'mixed',
        options: { explanations: false, allow_fact_reuse: true },
      });
      return Response.json([
        { section: ['Chương 1', 'Bài 2'], level: 'biet', type: 'short_answer', count: 1 },
        { section: ['Chương 1', 'Bài 2'], level: 'hieu', type: 'single_choice', count: 1 },
      ]);
    },
    [aiKey('POST', quizJobs)]: async req => {
      assert.deepEqual(await req.json(), {
        purpose: 'PRACTICE',
        scope: [{ document_version_id: documentVersionId, section_paths: [['Chương 1', 'Bài 2']] }],
        content: 'mixed',
        options: { explanations: false, allow_fact_reuse: true },
        matrix: [{ section: ['Chương 1', 'Bài 2'], level: 'van_dung', type: 'single_choice', count: 2 }],
      });
      return Response.json({ id: jobId, status: 'QUEUED' }, { status: 202 });
    },
    [aiKey('GET', quizJobs + '/' + jobId)]: () => Response.json({
      id: jobId,
      class_id: classId,
      status: ++polls === 1 ? 'RUNNING' : 'COMPLETED',
      completed_items: polls === 1 ? 1 : 2,
      total_items: 2,
      shortages: polls === 1 ? [] : [{ row_index: 0, section: ['Chương 1', 'Bài 2'], type: 'single_choice', level: 'van_dung', requested: 2, filled: 1 }],
      error_code: null,
    }),
    [aiKey('GET', quizJobs + '/' + jobId + '/items')]: () => Response.json([
      {
        id: draftId,
        slot_id: 'r0-0',
        status: 'FLAGGED',
        level: 'van_dung',
        flags: ['exercise_variant'],
        source: 'exercise',
        regenerations: 0,
        form_index: 1,
        duplicate_of: null,
        item,
      },
    ]),
    [aiKey('POST', quizPath + `/items/${draftId}/review`)]: async req => {
      reviewCalls += 1;
      assert.deepEqual(await req.json(), { decision: 'regenerate' });
      // First regenerate marks it REGENERATE; second test tolerates 409 when already REGENERATE.
      return reviewCalls === 1
        ? Response.json({ status: 'REGENERATE' })
        : Response.json({ error: { code: 'CONFLICT', message: 'already marked' } }, { status: 409 });
    },
    [aiKey('POST', quizPath + `/items/${draftId}/regenerate`)]: async req => {
      assert.deepEqual(await req.json(), { instruction: 'Đổi số liệu đơn giản hơn' });
      return Response.json({
        id: draftId,
        slot_id: 'r0-0',
        status: 'PASSED',
        level: 'van_dung',
        flags: [],
        source: 'exercise',
        regenerations: 1,
        form_index: 1,
        duplicate_of: null,
        item: regeneratedItem,
      });
    },
  }, ['LECTURER']);

  await h.practice.load({ classId, practiceId });
  const sections = await h.practice.listQuizSections!({ classId, sourceId: documentId, sourceVersion: 2, content: 'theory' });
  assert.equal(sections.length, 1);
  assert.deepEqual(sections[0].sectionPath, ['Chương 1', 'Bài 2']);
  assert.equal(sections[0].theoryUnits, 3);

  const stages: string[] = [];
  let shortageCount = 0;
  const batch = await h.practice.proposeBatch!({
    classId,
    practiceId,
    expectedRevision: '1',
    sourceId: documentId,
    sourceVersion: 2,
    type: 'single_choice',
    count: 2,
    content: 'mixed',
    level: 'van_dung',
    sectionPaths: [['Chương 1', 'Bài 2']],
    explanations: false,
    allowFactReuse: true,
    onProgress: p => stages.push(`${p.stage}:${p.completedItems}/${p.totalItems}`),
    onShortages: s => { shortageCount = s.length; },
  });
  assert.ok(stages.includes('proposing:0/2'));
  assert.ok(stages.includes('running:1/2'));
  assert.equal(shortageCount, 1);
  assert.equal(batch[0].aiMeta?.status, 'FLAGGED');
  assert.deepEqual(batch[0].aiMeta?.flags, ['exercise_variant']);
  assert.equal(batch[0].aiMeta?.source, 'exercise');

  const regenPractice = await h.practice.regenerateProposal!({
    classId,
    practiceId,
    expectedRevision: '1',
    draftId,
    sourceId: documentId,
    sourceVersion: 2,
    type: 'single_choice',
    instruction: 'Đổi số liệu đơn giản hơn',
  });
  assert.equal(regenPractice.question.prompt, 'Câu hỏi mới sau khi chỉnh sửa?');
  assert.equal(regenPractice.aiMeta?.status, 'PASSED');
  assert.equal(regenPractice.aiMeta?.regenerations, 1);

  await h.assessment.load('t.assessmentEditor', { classId, assessmentId });
  const assessSections = await h.assessment.listQuizSections!({ classId, assessmentId, documentId, version: 2, content: 'theory' });
  assert.equal(assessSections.length, 1);
  const regenAssessment = await h.assessment.regenerateQuestion!({
    classId,
    assessmentId,
    draftId,
    documentId,
    version: 2,
    type: 'single_choice',
    instruction: 'Đổi số liệu đơn giản hơn',
  });
  assert.equal(regenAssessment.prompt, 'Câu hỏi mới sau khi chỉnh sửa?');
  assert.equal(regenAssessment.aiMeta?.regenerations, 1);

  // AbortSignal during polling automatically fires POST /quiz/jobs/:jobId/cancel
  const ac = new AbortController();
  const cancelHarness = harness({
    [learningKey('GET', practicePath)]: () => Response.json(practiceEditor),
    [aiKey('POST', quizPath + '/proposals')]: () => Response.json([{ section: ['Chương 1'], level: 'biet', count: 1 }]),
    [aiKey('POST', quizJobs)]: () => Response.json({ id: jobId, status: 'QUEUED' }, { status: 202 }),
    [aiKey('GET', quizJobs + '/' + jobId)]: () => {
      ac.abort();
      return Response.json({ id: jobId, class_id: classId, status: 'RUNNING', completed_items: 0, total_items: 1 });
    },
    [aiKey('POST', quizJobs + '/' + jobId + '/cancel')]: () => {
      cancelledJobs += 1;
      return Response.json({ cancelled: true, status: 'FAILED' });
    },
  }, ['LECTURER']);
  await assert.rejects(
    cancelHarness.practice.propose({ classId, practiceId, expectedRevision: '1', sourceId: documentId, sourceVersion: 2, type: 'single_choice', signal: ac.signal }),
  );
  await new Promise(resolve => setTimeout(resolve, 20));
  assert.equal(cancelledJobs, 1);
});

test('Quiz drafts extract verbatim evidence quotes and statement labels for Practice and Assessment', async () => {
  let polls = 0;
  const tfItem = {
    type: 'true_false_4',
    context: 'Xét chuyển động của một vật.',
    explanation: 'Dựa vào định nghĩa vận tốc.',
    statements: [
      { text: 'Vận tốc bằng quãng đường chia thời gian.', truth: true, evidence: [{ source_id: sourceId, quote: 'Công thức tính vận tốc là v = s / t.', source_spans: [{ page: 4, start: 0, end: 36 }] }] },
      { text: 'Đơn vị vận tốc là m/s.', truth: true, evidence: [{ source_id: sourceId, quote: 'Đơn vị thường dùng là m/s và km/h.', source_spans: [{ page: 5, start: 0, end: 34 }] }] },
      { text: 'Vận tốc luôn âm.', truth: false, evidence: [{ source_id: sourceId, quote: 'Công thức tính vận tốc là v = s / t.', source_spans: [{ page: 4, start: 0, end: 36 }] }] },
      { text: 'Quãng đường đo bằng giây.', truth: false, evidence: [{ source_id: sourceId, quote: 'Thời gian đo bằng giây.', source_spans: [{ page: 6, start: 0, end: 24 }] }] },
    ],
  };

  const h = harness({
    [learningKey('GET', practicePath)]: () => Response.json(practiceEditor),
    [learningKey('GET', assessmentPath)]: () => Response.json(assessmentDraft),
    [aiKey('POST', quizPath + '/proposals')]: () => Response.json([{ section: 'Bài 2', level: 'hieu', count: 1 }]),
    [aiKey('POST', quizJobs)]: () => Response.json({ id: jobId, status: 'QUEUED' }, { status: 202 }),
    [aiKey('GET', quizJobs + '/' + jobId)]: () => Response.json({
      id: jobId, class_id: classId, status: ++polls === 1 ? 'RUNNING' : 'COMPLETED', completed_items: 1, total_items: 1, shortages: [], error_code: null,
    }),
    [aiKey('GET', quizJobs + '/' + jobId + '/items')]: () => Response.json([
      { id: draftId, slot_id: 'r0-0', status: 'PASSED', level: 'hieu', flags: [], source: 'theory', regenerations: 0, form_index: 1, duplicate_of: null, item: tfItem },
    ]),
  }, ['LECTURER']);

  await h.practice.load({ classId, practiceId });
  const proposal = await h.practice.propose({ classId, practiceId, expectedRevision: '1', sourceId: documentId, sourceVersion: 2, type: 'true_false' });
  assert.equal(proposal.question.sourceRef?.pageNumber, 4);
  assert.equal(proposal.question.sourceRef?.locator, 'Trang 4');
  assert.deepEqual(proposal.question.sourceRef?.quotes, [
    { quote: 'Công thức tính vận tốc là v = s / t.', pageNumber: 4, statementLabel: 'a' },
    { quote: 'Đơn vị thường dùng là m/s và km/h.', pageNumber: 5, statementLabel: 'b' },
    { quote: 'Công thức tính vận tốc là v = s / t.', pageNumber: 4, statementLabel: 'c' },
    { quote: 'Thời gian đo bằng giây.', pageNumber: 6, statementLabel: 'd' },
  ]);

  polls = 0;
  const [question] = await h.assessment.generateQuestions({ classId, assessmentId, documentId, version: 2, type: 'true_false', instructions: '', count: 1 });
  assert.equal(question.source?.pageNumber, 4);
  assert.equal(question.source?.quotes?.length, 4);
  assert.equal(question.source?.quotes?.[1].statementLabel, 'b');
  assert.equal(question.source?.quotes?.[1].pageNumber, 5);

  // Verify saved quotes round-trip through practiceSource & decodeDraft/assessmentSource decoders.
  const reloadedPracticeHarness = harness({
    [learningKey('GET', practicePath)]: () => Response.json({
      ...practiceEditor,
      editor: {
        ...practiceEditor.editor,
        questions: [{ ...proposal.question }],
      },
    }),
    [learningKey('GET', assessmentPath)]: () => Response.json({
      ...assessmentDraft,
      questions: [{
        id: question.id,
        type: question.type,
        prompt: question.prompt,
        points: question.points,
        key: question.key,
        options: [],
        statements: question.type === 'true_false' ? question.statements.map((s, i) => ({ ...s, label: String.fromCharCode(97 + i) })) : [],
        explanation: question.explanation,
        rubric: question.rubric,
        reviewed: false,
        ai_proposed: true,
        manual_grading_required: false,
        accepted_answers: [],
        tolerance: 0,
        topic: '',
        source: question.source?.wire,
      }],
    }),
  }, ['LECTURER']);

  const loadedPractice = await reloadedPracticeHarness.practice.load({ classId, practiceId });
  assert.equal(loadedPractice.editor.questions[0].sourceRef?.pageNumber, 4);
  assert.equal(loadedPractice.editor.questions[0].sourceRef?.quotes?.length, 4);

  const loadedAssessment = await reloadedPracticeHarness.assessment.load('t.assessmentEditor', { classId, assessmentId });
  assert.equal(loadedAssessment.kind, 'ready');
  if (loadedAssessment.kind === 'ready' && loadedAssessment.page.type === 'editor') {
    assert.equal(loadedAssessment.page.draft.questions[0].source?.pageNumber, 4);
    assert.equal(loadedAssessment.page.draft.questions[0].source?.quotes?.[3].statementLabel, 'd');
  }
});

test('live Exam Studio loads presets and sources, runs preflight, regenerates cells, and exports exam papers', async () => {
  const versionIdExport = randomUUID();
  const itemUuid = randomUUID();
  const regenDraftId = randomUUID();
  const presetPayload = [{
    id: 'thpt_2025_toan',
    label: 'Toán THPT 2025',
    description: 'Cấu trúc chuẩn',
    duration_minutes: 90,
    exam_format: 'THPT_2025',
    scoring_rules: { true_false_mode: 'tiered_2025' },
    total_items: 22,
    total_points: 10,
    sections: [{
      section_key: 'PART_1',
      title: 'PHẦN I',
      item_type: 'single_choice',
      ai_item_type: 'single_choice',
      count: 12,
      points_per_item: 0.25,
      shuffle_items: true,
      shuffle_options: true,
    }],
  }];
  const sourcesPayload = [{
    document_id: documentId,
    document_version_id: documentVersionId,
    source_id: sourceId,
    title: 'Giải tích 12',
    version_number: 2,
    access_scope: 'TEACHER_LIBRARY',
  }];
  const jobView = {
    id: jobId,
    class_id: classId,
    status: 'COMPLETED',
    completed_items: 2,
    total_items: 2,
    shortages: [],
    error_code: null,
    created_at: now,
    updated_at: now,
    job_mode: 'THPT_EXAM',
    blueprint: { preset_id: 'thpt_2025_toan' },
    exam_critic: {
      total_items: 2,
      usable_items: 2,
      flagged_items: 0,
      rejected_items: 0,
      total_points: 1.5,
      points_by_section: { PART_1: 1.5 },
      counts_by_section: { PART_1: 2 },
      counts_by_level: { biet: 1, hieu: 1, van_dung: 0 },
      key_positions: { A: 1, B: 1 },
      key_distribution_skewed: false,
      latex_issue_slots: [],
      thpt_numeric_issue_slots: [],
      duplicate_slots: [],
      shortage_count: 0,
      warnings: [],
      flags_by_slot: {},
    },
  };
  const h = harness({
    [aiKey('GET', quizPath + '/presets')]: () => Response.json(presetPayload),
    [aiKey('GET', quizPath + '/sources')]: () => Response.json(sourcesPayload),
    [aiKey('GET', quizJobs)]: () => Response.json([jobView]),
    [aiKey('POST', quizPath + '/preflight')]: async request => {
      const body = await request.json();
      assert.equal(body.job_mode, 'THPT_EXAM');
      assert.equal(body.include_bank_coverage, true);
      return Response.json({
        rows: [{
          row_index: 0,
          section: ['Chương 1'],
          section_key: 'PART_1',
          type: 'single_choice',
          level: 'biet',
          source: 'theory',
          requested: 2,
          points_per_item: 0.25,
          available_units: 6,
          content_rich_units: 5,
          cached_units: 4,
          uncached_units: 2,
          cached_facts_total: 8,
          cached_facts_by_level: { biet: 4, hieu: 2, van_dung: 2 },
          bank_candidates: 1,
          status: 'ok',
          estimated_extract_calls: 0,
          estimated_item_calls: 6,
        }],
        summary: {
          total_requested: 2,
          total_points: 0.5,
          points_by_section: { PART_1: 0.5 },
          scoped_units_total: 6,
          cached_units_total: 4,
          uncached_units_total: 2,
          estimated_llm_calls: 6,
          has_hard_shortage: false,
          ready_to_generate: true,
          bank_total_items: 1,
        },
      });
    },
    [aiKey('POST', quizJobs)]: () => Response.json({ id: jobId, status: 'QUEUED' }, { status: 202 }),
    [aiKey('GET', quizJobs + '/' + jobId)]: () => Response.json(jobView),
    [aiKey('GET', quizJobs + '/' + jobId + '/items')]: () => Response.json([
      { id: draftId, slot_id: 'r0-0', status: 'PASSED', level: 'biet', item: itemByType.single_choice, review_reason: null, learning_item_id: null, flags: [], source: 'theory', regenerations: 0, form_index: 1, duplicate_of: null, row_index: 0, section_key: 'PART_1', points: 0.25, answer_format: 'text' },
    ]),
    [aiKey('POST', quizJobs + '/' + jobId + '/cells/0/regenerate')]: async request => {
      assert.deepEqual(await request.json(), { instruction: 'Đổi câu khó hơn' });
      return Response.json([
        { id: regenDraftId, slot_id: 'r0-0', status: 'PASSED', level: 'biet', item: itemByType.single_choice, review_reason: null, learning_item_id: null, flags: [], source: 'theory', regenerations: 1, form_index: 1, duplicate_of: null, row_index: 0, section_key: 'PART_1', points: 0.25, answer_format: 'text' },
      ]);
    },
    [aiKey('POST', quizJobs + '/' + jobId + '/review-batch')]: () => Response.json({ updated: 1, results: [{ draft_id: regenDraftId, ok: true, status: 'ACCEPTED', error_code: null }] }),
    [aiKey('POST', quizJobs + '/' + jobId + '/export-paper')]: async request => {
      const body = await request.json();
      assert.equal(body.target_kind, 'ASSESSMENT');
      return Response.json({
        class_id: classId,
        school_id: schoolId,
        idempotency_key: jobId,
        activity_id: assessmentId,
        version_id: versionIdExport,
        target_kind: 'ASSESSMENT',
        question_count: 1,
        learning_item_ids: [itemUuid],
      });
    },
  }, ['LECTURER']);

  const studio = createLiveExamStudio(h.session, createLiveCore(h.session));
  const ctx = await studio.loadContext(classId);
  assert.equal(ctx.presets[0].id, 'thpt_2025_toan');
  assert.equal(ctx.sources[0].accessScope, 'TEACHER_LIBRARY');

  const preflight = await studio.preflight({
    classId,
    purpose: 'ASSESSMENT_DRAFT',
    subject: 'Toán',
    documentVersionIds: [documentVersionId],
    content: 'theory',
    matrix: [{ section: ['Chương 1'], sectionKey: 'PART_1', type: 'single_choice', level: 'biet', count: 2, source: 'theory', points: 0.25 }],
  });
  assert.equal(preflight.summary.readyToGenerate, true);

  const created = await studio.createExamJob({
    classId,
    purpose: 'ASSESSMENT_DRAFT',
    subject: 'Toán',
    documentVersionIds: [documentVersionId],
    content: 'theory',
    matrix: [{ section: ['Chương 1'], sectionKey: 'PART_1', type: 'single_choice', level: 'biet', count: 2, source: 'theory', points: 0.25 }],
  });
  assert.equal(created.id, jobId);

  const loadedJob = await studio.getExamJob({ classId, jobId });
  assert.equal(loadedJob.examCritic?.totalPoints, 1.5);

  const regenCell = await studio.regenerateCell({ classId, jobId, rowIndex: 0, instruction: 'Đổi câu khó hơn' });
  assert.equal(regenCell[0].regenerations, 1);

  const batch = await studio.reviewBatch({ classId, jobId, draftIds: [regenDraftId], decision: 'accept' });
  assert.equal(batch.updated, 1);

  const receipt = await studio.exportExamPaper({ classId, jobId, targetKind: 'ASSESSMENT', title: 'Đề thi thử THPT' });
  assert.equal(receipt.activityId, assessmentId);
  assert.equal(receipt.editHref, `/teacher/classes/${classId}/assessments/${assessmentId}/edit`);
});

test('decodeMessage preserves C1 claim basis/label, C3 partial notice/missingParts, refusal knowledgeType, and allowSolutionReveal', async () => {
  const mixedId = randomUUID();
  const partialId = randomUUID();
  const refusalId = randomUUID();
  const h = harness({
    [listKey]: () => Response.json([conversation()]),
    [historyKey]: () =>
      Response.json([
        {
          id: mixedId,
          role: 'ASSISTANT',
          status: 'COMPLETED',
          mode: 'STEP_BY_STEP',
          created_at: now,
          rendered: {
            status: 'answered',
            step: { state: 'HINT', step: 1, total_steps: 3, allow_solution_reveal: false },
            claims: [
              { text: 'Theo tài liệu, f(x) liên tục trên [a, b].', basis: 'source', citations: [citation] },
              {
                text: 'Vì f liên tục nên có thể áp dụng định lý giá trị trung gian.',
                basis: 'general',
                label: 'Kiến thức chung (không trích từ tài liệu lớp)',
                citations: [],
              },
            ],
            missing_parts: [],
          },
        },
        {
          id: partialId,
          role: 'ASSISTANT',
          status: 'COMPLETED',
          mode: 'QUICK_QA',
          created_at: now,
          rendered: {
            status: 'partially_answered',
            notice: 'Tài liệu của lớp chỉ trả lời được một phần câu hỏi.',
            claims: [{ text: 'Phần 1 có trong giáo trình.', basis: 'source', citations: [citation] }],
            missing_parts: ['Phần 2 về ứng dụng thực tế chưa được nêu trong tài liệu.'],
          },
        },
        {
          id: refusalId,
          role: 'ASSISTANT',
          status: 'COMPLETED',
          mode: 'QUICK_QA',
          created_at: now,
          rendered: {
            status: 'insufficient_evidence',
            notice: 'Tài liệu của lớp không có đủ căn cứ để trả lời câu hỏi này.',
            claims: [],
            missing_parts: ['Toàn bộ câu hỏi chưa có căn cứ.'],
          },
        },
      ]),
    [lockKey]: () => Response.json({ items: [] }),
  });

  const result = await h.ai.workspace.load('s.tutor', { classId, conversationId });
  assert.equal(result.kind, 'ready');
  if (result.kind !== 'ready') return;
  const [mixed, partial, refusal] = result.tutorWorkspace!.conversations[0].messages;

  assert.equal(mixed.content, 'Theo tài liệu, f(x) liên tục trên [a, b].\n\nVì f liên tục nên có thể áp dụng định lý giá trị trung gian.');
  assert.equal(mixed.knowledgeType, 'CLASS_SOURCE');
  assert.equal(mixed.allowSolutionReveal, false);
  assert.deepEqual(mixed.claims, [
    { text: 'Theo tài liệu, f(x) liên tục trên [a, b].', basis: 'source' },
    {
      text: 'Vì f liên tục nên có thể áp dụng định lý giá trị trung gian.',
      basis: 'general',
      label: 'Kiến thức chung (không trích từ tài liệu lớp)',
    },
  ]);

  assert.equal(partial.answerStatus, 'partially_answered');
  assert.equal(partial.notice, 'Tài liệu của lớp chỉ trả lời được một phần câu hỏi.');
  assert.deepEqual(partial.missingParts, ['Phần 2 về ứng dụng thực tế chưa được nêu trong tài liệu.']);
  assert.equal(partial.knowledgeType, 'CLASS_SOURCE');

  assert.equal(refusal.answerStatus, 'insufficient_evidence');
  assert.equal(refusal.knowledgeType, undefined);
  assert.equal(refusal.content, 'Tài liệu của lớp không có đủ căn cứ để trả lời câu hỏi này.');
  assert.deepEqual(refusal.missingParts, ['Toàn bộ câu hỏi chưa có căn cứ.']);
});

test('C7 figure readings: labelled claims, figure citations never searched as text, media attached to their claims', async () => {
  const docId = randomUUID(), versionId = randomUUID(), messageIdFig = randomUUID();
  const figure = { document_version_id: versionId, block_id: 'p0001_lay_021', page: 1 };
  const reading = {
    source_id: sourceId,
    quote: 'Đường cong cắt trục hoành tại $x=-2$',
    kind: 'figure_reading',
    label: 'Đọc từ hình (tự động, có thể sai)',
    figure,
    document_id: docId,
    location: { document_name: 'Đề ôn thi', page: 1, block_id: 'p0001_lay_021' },
  };
  const media = (blockId: string, extra: Record<string, unknown>) => ({
    kind: 'image', caption: '', document_id: docId, document_version_id: versionId, block_id: blockId, page: 1, source_id: sourceId, ...extra,
  });
  const h = harness({
    [listKey]: () => Response.json([conversation()]),
    [historyKey]: () =>
      Response.json([
        {
          id: messageIdFig,
          role: 'ASSISTANT',
          status: 'COMPLETED',
          mode: 'QUICK_QA',
          created_at: now,
          rendered: {
            status: 'answered',
            claims: [
              { text: 'Câu 4 cho đồ thị đạo hàm.', basis: 'source', citations: [citation] },
              { text: 'Đồ thị cắt trục hoành tại $x=-2$.', basis: 'source', label: 'Đọc từ hình (tự động, có thể sai)', citations: [reading] },
            ],
            missing_parts: [],
            media: [
              media('p0001_lay_021', { via: 'reading', claim_indexes: [1] }),
              media('p0001_lay_008', { via: 'anchor', claim_indexes: [7] }),
              { kind: 'image', document_id: 'not-a-uuid', document_version_id: versionId, block_id: 'x' },
            ],
          },
        },
      ]),
    [lockKey]: () => Response.json({ items: [] }),
  });
  const result = await h.ai.workspace.load('s.tutor', { classId, conversationId });
  assert.equal(result.kind, 'ready');
  if (result.kind !== 'ready') return;
  const [message] = result.tutorWorkspace!.conversations[0].messages;

  assert.equal(message.claims?.[0].figureReading, undefined);
  assert.equal(message.claims?.[0].media, undefined);
  const figureClaim = message.claims?.[1];
  assert.equal(figureClaim?.figureReading, true);
  assert.equal(figureClaim?.label, 'Đọc từ hình (tự động, có thể sai)');
  assert.deepEqual(figureClaim?.media?.map(m => [m.blockId, m.via, m.page]), [['p0001_lay_021', 'reading', 1]]);
  // A figure whose claim is not shown stays with the message, not with a wrong claim.
  assert.deepEqual(message.media?.map(m => m.blockId), ['p0001_lay_008']);

  const figureCite = message.citations?.find(c => c.kind === 'figure_reading');
  assert.ok(figureCite);
  assert.equal(figureCite.locator, 'Trang 1 · hình');
  assert.deepEqual(figureCite.figure, { documentVersionId: versionId, blockId: 'p0001_lay_021' });
  assert.ok(!figureCite.readerHref.includes('quote='), figureCite.readerHref);
  assert.ok(figureCite.readerHref.endsWith(`/documents/${docId}?page=1`), figureCite.readerHref);
});

test('decodeTutorMedia skips malformed items, dedupes and accepts legacy items without via', () => {
  const doc = randomUUID(), ver = randomUUID();
  const items = decodeTutorMedia([
    { kind: 'image', document_id: doc, document_version_id: ver, block_id: 'b1', caption: 'Hình 2', page: 3 },
    { kind: 'image', document_id: doc, document_version_id: ver, block_id: 'b1', via: 'anchor' },
    { kind: 'image', document_id: doc, document_version_id: ver, block_id: '../../etc', via: 'anchor' },
    { kind: 'video', document_id: doc, document_version_id: ver, block_id: 'b2' },
    null,
    'x',
  ]);
  assert.deepEqual(items, [
    {
      media: { kind: 'image', caption: 'Hình 2', documentId: doc, documentVersionId: ver, blockId: 'b1', page: 3, via: 'page' },
      claimIndexes: [],
    },
  ]);
  assert.deepEqual(decodeTutorMedia(undefined), []);
});
