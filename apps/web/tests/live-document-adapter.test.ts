import test from 'node:test';
import assert from 'node:assert/strict';
import { createLiveIdentitySession } from '../src/lib/data/live-identity';
import { createLiveDocument } from '../src/lib/data/live-document';
import type { WorkspaceData } from '../src/lib/domain';

const userId = '00000000-0000-4000-8000-000000000101';
const documentId = '00000000-0000-4000-8000-000000000102';
const versionId = '00000000-0000-4000-8000-000000000103';
const classroomId = '00000000-0000-4000-8000-000000000104';
const timestamps = { created_at: '2026-11-01T00:00:00Z', updated_at: '2026-11-02T00:00:00Z' };
function document(status: 'PROCESSING' | 'FAILED' = 'PROCESSING') {
  return { id: documentId, owner_id: userId, title: 'Lý thuyết', status: 'ACTIVE', latest_version: { id: versionId, version_number: 1, file_status: 'STORED' }, active_rag_version: null, ingestion_status: status, rag_ready: false, ...timestamps };
}
function versionRead() { return { id: versionId, document_id: documentId, version_number: 1, original_filename: 'lesson.pdf', mime_type: 'application/pdf', size_bytes: 1234, file_status: 'STORED', created_at: timestamps.created_at, stored_at: timestamps.created_at }; }
function coreLoader(): (routeId: string, params: Record<string, string>) => Promise<WorkspaceData> {
  return async routeId => routeId === 't.classes'
    ? { kind: 'ready', classes: [{ id: classroomId, code: '10A', name: 'Lớp 10A', status: 'ACTIVE', metadata: '', teachingRole: 'PRIMARY' }] }
    : { kind: 'ready', classSummary: { id: classroomId, code: '10A', name: 'Lớp 10A', status: 'ACTIVE', metadata: '', teachingRole: 'PRIMARY' } };
}
function harness(fetcher: typeof fetch) {
  const session = createLiveIdentitySession({ fetcher, onLost() {} });
  const adapter = createLiveDocument(session, coreLoader());
  return { session, adapter };
}
function authRoutes(url: URL) {
  if (url.pathname === '/api/v1/auth/login') return Response.json({ token_type: 'bearer', access_token: 'access-test', expires_in: 900 });
  if (url.pathname === '/api/v1/users/me') return Response.json({ id: userId, email: 'teacher@example.com', username: null, school_id: classroomId, display_name: 'Giáo viên', roles: ['LECTURER'], status: 'ACTIVE' });
  return null;
}

test('live Document upload sends the original file as multipart and library uses API metadata', async () => {
  let multipart: FormData | undefined;
  let calls = 0;
  const fetcher = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), 'https://web.example');
    const auth = authRoutes(url); if (auth) return auth;
    if (url.pathname === '/api/v1/documents' && init?.method === 'POST') { calls++; multipart = init.body as FormData; return Response.json(document(), { status: 201 }); }
    if (url.pathname === '/api/v1/documents' && init?.method === 'GET') return Response.json({ items: [document()], next_cursor: null });
    if (url.pathname === `/api/v1/documents/${documentId}/versions/${versionId}`) return Response.json(versionRead());
    if (url.pathname === `/api/v1/documents/${documentId}/grants`) return Response.json({ items: [], next_cursor: null });
    return Response.json({ detail: 'NOT_FOUND' }, { status: 404 });
  }) as typeof fetch;
  const { session, adapter } = harness(fetcher);
  await session.identity.login({ email: 'teacher@example.com', password: 'password' });
  const file = new File([new Uint8Array([0, 255, 13])], 'lesson.pdf', { type: 'application/pdf' });
  const uploaded = await adapter.uploadDocument({ name: file.name, size: file.size, type: file.type, title: 'Lý thuyết', file });
  assert.equal(uploaded.id, documentId);
  assert.equal(calls, 1);
  assert.ok(multipart instanceof FormData);
  assert.equal((multipart!.get('file') as File).name, 'lesson.pdf');
  assert.equal(multipart!.get('title'), 'Lý thuyết');
  const workspace = await adapter.loadWorkspace('t.library', {});
  assert.equal(workspace.kind, 'ready');
  if (workspace.kind === 'ready') {
    assert.equal(workspace.libraryDocuments?.[0].processingStatus, 'PROCESSING');
    assert.equal(workspace.libraryDocuments?.[0].ownerName, 'Giáo viên');
    assert.equal(workspace.libraryDocuments?.[0].sharedClassCount, 0);
    assert.deepEqual(workspace.capabilityPolicy?.allowedExtensions, ['.pdf', '.pptx', '.docx', '.txt', '.md', '.markdown']);
  }
});

test('live Document library counts only active grants so list matches detail view', async () => {
  const secondClassId = '00000000-0000-4000-8000-000000000109';
  const fetcher = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), 'https://web.example');
    const auth = authRoutes(url); if (auth) return auth;
    if (url.pathname === '/api/v1/documents' && init?.method === 'GET') return Response.json({ items: [document()], next_cursor: null });
    if (url.pathname === `/api/v1/documents/${documentId}/versions/${versionId}`) return Response.json(versionRead());
    if (url.pathname === `/api/v1/documents/${documentId}/grants`) {
      return Response.json({
        items: [
          { id: '00000000-0000-4000-8000-000000000105', document_id: documentId, classroom_id: classroomId, granted_by: userId, granted_at: timestamps.created_at, revoked_at: null },
          { id: '00000000-0000-4000-8000-000000000106', document_id: documentId, classroom_id: secondClassId, granted_by: userId, granted_at: timestamps.created_at, revoked_at: timestamps.updated_at },
        ],
        next_cursor: null,
      });
    }
    return Response.json({ detail: 'NOT_FOUND' }, { status: 404 });
  }) as typeof fetch;
  const { session, adapter } = harness(fetcher);
  await session.identity.login({ email: 'teacher@example.com', password: 'password' });
  const workspace = await adapter.loadWorkspace('t.library', {});
  assert.equal(workspace.kind, 'ready');
  if (workspace.kind === 'ready') {
    assert.equal(workspace.libraryDocuments?.[0].sharedClassCount, 1);
    assert.deepEqual(workspace.libraryDocuments?.[0].sharedClasses?.map(item => item.classId), [classroomId]);
  }
});

test('live Document detail maps versions and grants without exposing internal fields', async () => {
  const fetcher = (async (input: RequestInfo | URL) => {
    const url = new URL(String(input), 'https://web.example');
    const auth = authRoutes(url); if (auth) return auth;
    if (url.pathname === `/api/v1/documents/${documentId}`) return Response.json(document('PROCESSING'));
    if (url.pathname === `/api/v1/documents/${documentId}/versions`) return Response.json({ items: [versionRead()], next_cursor: null });
    if (url.pathname === `/api/v1/documents/${documentId}/versions/${versionId}/jobs`) return Response.json({ items: [{ id: classroomId, version_id: versionId, status: 'FAILED', error_code: 'INGESTION_FAILED', created_at: timestamps.created_at, updated_at: timestamps.updated_at, completed_at: timestamps.updated_at }], next_cursor: null });
    if (url.pathname === `/api/v1/documents/${documentId}/grants`) return Response.json({ items: [{ id: '00000000-0000-4000-8000-000000000105', document_id: documentId, classroom_id: classroomId, granted_by: userId, granted_at: timestamps.created_at, revoked_at: null }], next_cursor: null });
    return Response.json({ detail: 'NOT_FOUND' }, { status: 404 });
  }) as typeof fetch;
  const { session, adapter } = harness(fetcher);
  await session.identity.login({ email: 'teacher@example.com', password: 'password' });
  const workspace = await adapter.loadWorkspace('t.libraryDocument', { documentId });
  assert.equal(workspace.kind, 'ready');
  if (workspace.kind === 'ready') {
    const detail = workspace.sourceDocumentDetail!;
    assert.equal(detail.document.processingStatus, 'FAILED');
    assert.equal(detail.versions[0].status, 'FAILED');
    assert.equal(detail.versions[0].isServing, false);
    assert.equal(detail.grants[0].isShared, true);
    assert.equal(detail.shareableClasses?.[0].id, classroomId);
    assert.equal('storage_key' in detail.document, false);
    assert.equal('index_ref' in detail.document, false);
  }
});

test('live retry is sent only after the latest job is confirmed FAILED; reconciliation hold stays untouched', async () => {
  for (const jobStatus of ['PROCESSING', 'FAILED'] as const) {
    let retryCalls = 0;
    let idempotencyKey = '';
    const fetcher = (async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input), 'https://web.example');
      const auth = authRoutes(url); if (auth) return auth;
      if (url.pathname === `/api/v1/documents/${documentId}/versions`) return Response.json({ items: [{ id: versionId, version_number: 1, original_filename: 'lesson.pdf', file_status: 'STORED', created_at: timestamps.created_at }], next_cursor: null });
      if (url.pathname === `/api/v1/documents/${documentId}/versions/${versionId}`) return Response.json(versionRead());
      if (url.pathname === `/api/v1/documents/${documentId}/versions/${versionId}/jobs` && init?.method !== 'POST') return Response.json({ items: [{ id: classroomId, status: jobStatus, error_code: jobStatus === 'PROCESSING' ? 'RECONCILIATION_HOLD' : 'INGESTION_FAILED', created_at: timestamps.created_at, updated_at: timestamps.updated_at }], next_cursor: null });
      if (url.pathname === `/api/v1/documents/${documentId}/versions/${versionId}/jobs` && init?.method === 'POST') { retryCalls++; idempotencyKey = new Headers(init.headers).get('Idempotency-Key') ?? ''; return Response.json({ id: '00000000-0000-4000-8000-000000000106', version_id: versionId, status: 'PENDING', error_code: null, created_at: timestamps.updated_at, updated_at: timestamps.updated_at, completed_at: null }, { status: 202 }); }
      if (url.pathname === `/api/v1/documents/${documentId}`) return Response.json(document('PROCESSING'));
      return Response.json({ detail: 'NOT_FOUND' }, { status: 404 });
    }) as typeof fetch;
    const { session, adapter } = harness(fetcher);
    await session.identity.login({ email: 'teacher@example.com', password: 'password' });
    if (jobStatus === 'PROCESSING') {
      await assert.rejects(() => adapter.retryProcessing(documentId, 1), (error: unknown) => error instanceof Error && error.message.includes('đối soát'));
      assert.equal(retryCalls, 0);
    } else {
      await adapter.retryProcessing(documentId, 1);
      assert.equal(retryCalls, 1);
      assert.ok(idempotencyKey);
    }
  }
});

test('student download targets only the currently authorized active RAG version', async () => {
  const ownerId = '00000000-0000-4000-8000-000000000109';
  const servingVersionId = '00000000-0000-4000-8000-000000000108';
  let downloadPath = '';
  const fetcher = (async (input: RequestInfo | URL) => {
    const url = new URL(String(input), 'https://web.example');
    if (url.pathname === '/api/v1/auth/login') return Response.json({ token_type: 'bearer', access_token: 'access-test', expires_in: 900 });
    if (url.pathname === '/api/v1/users/me') return Response.json({ id: userId, email: 'student@example.com', username: null, school_id: classroomId, display_name: 'Học sinh', roles: ['STUDENT'], status: 'ACTIVE' });
    if (url.pathname === `/api/v1/documents/${documentId}`) return Response.json({ ...document(), owner_id: ownerId, latest_version: { id: versionId, version_number: 2, file_status: 'STORED' }, active_rag_version: { id: servingVersionId, version_number: 1, file_status: 'STORED' } });
    if (url.pathname === `/api/v1/documents/${documentId}/versions/${servingVersionId}/download`) { downloadPath = url.pathname; return new Response(new Uint8Array([37, 80, 68, 70]), { headers: { 'Content-Type': 'application/pdf' } }); }
    return Response.json({ detail: 'NOT_FOUND' }, { status: 404 });
  }) as typeof fetch;
  const { session, adapter } = harness(fetcher);
  await session.identity.login({ email: 'student@example.com', password: 'password' });
  const result = await adapter.downloadVersion(documentId, 1);
  assert.equal(downloadPath, `/api/v1/documents/${documentId}/versions/${servingVersionId}/download`);
  assert.deepEqual([...result.bytes], [37, 80, 68, 70]);
  await assert.rejects(() => adapter.downloadVersion(documentId, 2), (error: unknown) => error instanceof Error);
});

test('class preview binds the exact classroom and active PDF version through the authorized route', async () => {
  let previewPath = '';
  const fetcher = (async (input: RequestInfo | URL) => {
    const url = new URL(String(input), 'https://web.example');
    const auth = authRoutes(url); if (auth) return auth;
    if (url.pathname === `/api/v1/classrooms/${classroomId}/documents`) {
      return Response.json({ items: [{ ...document(), owner_id: '00000000-0000-4000-8000-000000000109', active_rag_version: { id: versionId, version_number: 1, file_status: 'STORED' } }], next_cursor: null });
    }
    if (url.pathname === `/api/v1/documents/${documentId}/versions/${versionId}`) return Response.json(versionRead());
    if (url.pathname === `/api/v1/classrooms/${classroomId}/documents/${documentId}/versions/${versionId}/preview`) {
      previewPath = url.pathname;
      return new Response(new Uint8Array([37, 80, 68, 70]), { headers: { 'Content-Type': 'application/pdf', 'X-Document-ID': documentId, 'X-Document-Version-ID': versionId } });
    }
    return Response.json({ detail: 'NOT_FOUND' }, { status: 404 });
  }) as typeof fetch;
  const { session, adapter } = harness(fetcher);
  await session.identity.login({ email: 'teacher@example.com', password: 'password' });

  const metadata = await adapter.previewClassSource({ classId: classroomId, documentId, versionId });
  assert.equal(metadata.format, 'PDF');
  assert.equal(metadata.version, 1);
  assert.deepEqual(metadata.pages, []);
  const downloaded = await adapter.downloadClassDocument!(classroomId, documentId, undefined, versionId);
  assert.equal(previewPath, `/api/v1/classrooms/${classroomId}/documents/${documentId}/versions/${versionId}/preview`);
  assert.equal(downloaded.blob.type, 'application/pdf');
  assert.deepEqual([...new Uint8Array(await downloaded.blob.arrayBuffer())], [37, 80, 68, 70]);
  await assert.rejects(
    () => adapter.previewClassSource({ classId: classroomId, documentId, versionId: '00000000-0000-4000-8000-000000000199' }),
    (error: unknown) => error instanceof Error,
  );
});

test('citation V1 is unavailable after Document reports V2 active; it never falls back to currentVersion', async () => {
  const version2 = '00000000-0000-4000-8000-000000000108';
  let previewCalled = false;
  const fetcher = (async (input: RequestInfo | URL) => {
    const url = new URL(String(input), 'https://web.example');
    const auth = authRoutes(url); if (auth) return auth;
    if (url.pathname === `/api/v1/classrooms/${classroomId}/documents`) {
      return Response.json({ items: [{ ...document(), owner_id: '00000000-0000-4000-8000-000000000109', active_rag_version: { id: version2, version_number: 2, file_status: 'STORED' } }], next_cursor: null });
    }
    if (url.pathname === `/api/v1/documents/${documentId}/versions/${version2}`) return Response.json({ ...versionRead(), id: version2, version_number: 2 });
    if (url.pathname.endsWith('/preview')) { previewCalled = true; return new Response(new Uint8Array([37, 80, 68, 70]), { headers: { 'Content-Type': 'application/pdf' } }); }
    return Response.json({ detail: 'NOT_FOUND' }, { status: 404 });
  }) as typeof fetch;
  const { session, adapter } = harness(fetcher);
  await session.identity.login({ email: 'teacher@example.com', password: 'password' });
  await assert.rejects(
    () => adapter.previewClassSource({ classId: classroomId, documentId, versionId }),
    (error: unknown) => error instanceof Error && (error as { status?: number }).status === 404,
  );
  assert.equal(previewCalled, false);
});

test('citation version is unavailable after its classroom grant is revoked', async () => {
  let previewCalled = false;
  const fetcher = (async (input: RequestInfo | URL) => {
    const url = new URL(String(input), 'https://web.example');
    const auth = authRoutes(url); if (auth) return auth;
    if (url.pathname === `/api/v1/classrooms/${classroomId}/documents`) {
      return Response.json({ items: [], next_cursor: null });
    }
    if (url.pathname.endsWith('/preview')) previewCalled = true;
    return Response.json({ detail: 'NOT_FOUND' }, { status: 404 });
  }) as typeof fetch;
  const { session, adapter } = harness(fetcher);
  await session.identity.login({ email: 'teacher@example.com', password: 'password' });

  await assert.rejects(
    () => adapter.previewClassSource({ classId: classroomId, documentId, versionId }),
    (error: unknown) => error instanceof Error && (error as { status?: number }).status === 404,
  );
  assert.equal(previewCalled, false);
});
