import test from 'node:test';
import assert from 'node:assert/strict';
import { ApiError } from '../src/lib/api/errors';
import {
  createLiveDocument, decodeBookmark, decodeDocumentItem, decodeDocumentPolicy,
  decodeDocumentReader, decodeDocumentVersion, decodePersonalNote,
} from '../src/lib/data/live-document';
import { createLiveCore } from '../src/lib/data/live-core';
import { createLiveIdentitySession } from '../src/lib/data/live-identity';

const id = '00000000-0000-4000-8000-000000000001';
const owner = '00000000-0000-4000-8000-000000000002';
const versionId = '00000000-0000-4000-8000-000000000003';
const classId = '00000000-0000-4000-8000-000000000004';
const noteId = '00000000-0000-4000-8000-000000000005';
const otherClass = '00000000-0000-4000-8000-000000000006';
const created = '2026-11-21T10:00:00Z';
const document = {
  id, title: 'Mẫu Markdown', description: null, format: 'MARKDOWN', current_version: 2, processing_status: 'SUCCESS',
  owner_user_id: owner, owner_display_name: 'Giáo viên A', created_at: created, updated_at: created, page_count: 1,
};
const version = {
  id: versionId, version_number: 2, original_filename: 'source.md', file_size_bytes: 10,
  created_at: created, processing_status: 'SUCCESS', is_serving: true, is_superseded: false,
};
const note = {
  id: noteId, class_id: classId, document_id: id, document_title: document.title, document_format: 'MARKDOWN',
  version_number: 2, locator: 'Trang 1', page_number: 1, note_text: 'Ghi chú của tôi',
  updated_at: created, source_quote: null, is_source_accessible: false,
};
const policy = { max_size_bytes: 104857600, max_pages: 300, allowed_extensions: ['.md'], allowed_mime_types: ['text/markdown'] };
const klass = { id: classId, name: 'Toán', code: 'TOAN-CORE', grade_level: 9, enrollment_mode: 'MANUAL', status: 'ACTIVE', teaching_role: 'ASSISTING' };
const grant = { class_id: classId, document_id: id, is_active: true, serving_version: 2, granted_at: created, class_code: 'TOAN' };
const detail = { document, versions: [version], grants: [grant] };
const reader = {
  document, serving_version: 2, viewing_version: 2, is_source_accessible: true, total_pages: 1,
  outline: [{ id: 'outline-1', label: 'Mở đầu', page_number: 1 }],
  pages: [{ page_number: 1, title: 'Mở đầu', paragraphs: ['Nội dung'] }], notes: [],
};
const runtimeDocument = {
  id, owner_id: owner, title: 'Mẫu PDF', status: 'ACTIVE',
  latest_version: { id: versionId, version_number: 2, file_status: 'STORED' },
  active_rag_version: { id: versionId, version_number: 2, file_status: 'STORED' },
  ingestion_status: 'SUCCEEDED', rag_ready: true, created_at: created, updated_at: created,
};
const runtimeVersion = {
  id: versionId, document_id: id, version_number: 2, original_filename: 'source.pdf',
  mime_type: 'application/pdf', size_bytes: 2048, file_status: 'STORED',
  created_at: created, stored_at: created,
};
const runtimeGrant = {
  id: noteId, document_id: id, classroom_id: classId, granted_by: owner,
  granted_at: created, revoked_at: null,
};
const page = (items: unknown[], next_cursor: string | null = null) => ({ items, next_cursor });

function liveFor(fetcher: typeof fetch) {
  const session = createLiveIdentitySession({
    fetcher: async (input, init) => {
      if (input === '/api/v1/auth/refresh') return Response.json({ access_token: 'opaque', token_type: 'bearer', expires_in: 60 });
      if (input === '/api/v1/users/me') return Response.json({
        id: owner, email: null, username: null, school_id: null, display_name: null, roles: ['LECTURER'], status: 'ACTIVE',
      });
      assert.equal(new Headers(init?.headers).get('authorization'), 'Bearer opaque');
      return fetcher(input, init);
    },
  });
  return { session, ...createLiveDocument(session, createLiveCore(session).classroomReads) };
}

test('Document decoders map wire enums, version flags and the upload policy', () => {
  assert.equal(decodeDocumentItem(document).format, 'MD');
  assert.equal(decodeDocumentVersion(version).status, 'READY');
  assert.equal(decodeDocumentVersion({ ...version, is_serving: false, is_superseded: true }).isSuperseded, true);
  const review = decodeDocumentVersion({
    ...version, processing_status: 'NEEDS_REVIEW', is_serving: false,
    review_summary: { review_item_count: 2, flag_codes: ['FAST_OCR_REVIEW'], flagged_pages: [1, 2] },
  });
  assert.equal(review.id, versionId);
  assert.equal(review.status, 'NEEDS_REVIEW');
  assert.deepEqual(review.reviewSummary, { reviewItemCount: 2, flagCodes: ['FAST_OCR_REVIEW'], flaggedPages: [1, 2] });
  assert.deepEqual(decodeDocumentPolicy(policy), { maxSizeBytes: 104857600, maxPages: 300, allowedExtensions: ['.md'], allowedMimeTypes: ['text/markdown'] });
  for (const badVersion of [
    { ...version, id: 'not-a-uuid' }, { ...version, is_superseded: 'false' },
    { ...version, processing_status: 'SUPERSEDED' }, { ...version, file_size_bytes: 0 },
  ]) assert.throws(() => decodeDocumentVersion(badVersion), { code: 'CONTRACT_MISMATCH' });
  assert.throws(() => decodeDocumentPolicy({ ...policy, max_pages: '300' }), { code: 'CONTRACT_MISMATCH' });
});

test('revoked reader redacts source text and preserves the owner’s personal note', () => {
  const decoded = decodePersonalNote(note);
  assert.equal(decoded.isSourceAccessible, false);
  assert.equal(decoded.sourceQuote, undefined);
  assert.equal(decoded.noteText, note.note_text);
  assert.equal(decodeBookmark({ ...note, created_at: created }).isSourceAccessible, false);
  const revoked = decodeDocumentReader({
    ...reader, is_source_accessible: false, serving_version: null, viewing_version: null,
    notes: [{ ...note, is_source_accessible: true, source_quote: 'Private source text' }],
  });
  assert.deepEqual(revoked.outline, []);
  assert.deepEqual(revoked.pageContents, []);
  assert.equal(revoked.totalPages, 0);
  assert.equal(revoked.notes[0].isSourceAccessible, false);
  assert.equal(revoked.notes[0].sourceQuote, undefined);
  assert.equal(revoked.notes[0].noteText, note.note_text);
  assert.equal(decodePersonalNote({ ...note, is_source_accessible: true, source_quote: 'Visible' }).sourceQuote, 'Visible');
});

test('live uploads transmit file bytes and accept explicitly by version UUID', async () => {
  const bytes = new Uint8Array([0x80, 0xff, 0x00]);
  const file = new File([bytes], 'source.md', { type: 'text/markdown' });
  const calls: string[] = [];
  const adapter = liveFor(async (path, init) => {
    calls.push(String(path));
    assert.equal(init?.method, 'POST');
    if (String(path).endsWith('/accept')) {
      assert.equal(init?.body, undefined);
      return Response.json(version);
    }
    assert.ok(init?.body instanceof FormData);
    assert.equal(new Headers(init?.headers).has('content-type'), false);
    const upload = init.body.get('file');
    assert.ok(upload instanceof File);
    assert.equal(upload.name, 'source.md');
    assert.deepEqual(new Uint8Array(await upload.arrayBuffer()), bytes);
    if (String(path).endsWith('/versions')) {
      assert.equal(init.body.has('title'), false);
      return Response.json({ ...version, processing_status: 'PENDING', is_serving: false }, { status: 201 });
    }
    assert.equal(init.body.get('title'), document.title);
    assert.equal(init.body.get('description'), 'Mô tả');
    return Response.json(document, { status: 201 });
  }).document;
  const input = { file, name: file.name, size: file.size, type: file.type };
  assert.equal((await adapter.uploadDocument({ ...input, title: document.title, description: 'Mô tả' })).format, 'MD');
  assert.equal((await adapter.uploadVersion(id, input)).status, 'PENDING');
  assert.equal((await adapter.acceptVersion(id, versionId)).status, 'READY');
  assert.deepEqual(calls, ['/api/v1/documents', `/api/v1/documents/${id}/versions`, `/api/v1/documents/${id}/versions/${versionId}/accept`]);
});

test('live upload resolves the deployed DocumentRead response before returning', async () => {
  const calls: string[] = [];
  const file = new File([new Uint8Array([0x25, 0x50, 0x44, 0x46])], 'scan.pdf', { type: 'application/pdf' });
  const adapter = liveFor(async (input, init) => {
    const path = new URL(String(input), 'http://web').pathname;
    calls.push(path);
    if (path === '/api/v1/documents') {
      assert.equal(init?.method, 'POST');
      assert.ok(init?.body instanceof FormData);
      return Response.json(
        { ...runtimeDocument, active_rag_version: null, ingestion_status: 'PENDING' },
        { status: 201 },
      );
    }
    if (path === `/api/v1/documents/${id}/versions`) {
      return Response.json(page([runtimeVersion]));
    }
    throw new Error(`Unexpected request ${path}`);
  }).document;

  const result = await adapter.uploadDocument({
    file,
    name: file.name,
    size: file.size,
    type: file.type,
    title: 'Đề Toán kiểm thử',
  });

  assert.equal(result.id, id);
  assert.equal(result.format, 'PDF');
  assert.equal(result.processingStatus, 'PENDING');
  assert.equal(result.currentVersion, 2);
  assert.deepEqual(calls, ['/api/v1/documents', `/api/v1/documents/${id}/versions`]);
});

test('live version upload resolves the deployed DocumentVersionRead response', async () => {
  const nextVersionId = '00000000-0000-4000-8000-000000000007';
  const nextVersion = {
    id: nextVersionId, document_id: id, version_number: 3, original_filename: 'scan.pdf',
    mime_type: 'application/pdf', size_bytes: 4096, file_status: 'STORED',
    created_at: created, stored_at: created,
  };
  const currentDocument = {
    ...runtimeDocument,
    latest_version: { id: nextVersionId, version_number: 3, file_status: 'STORED' },
    ingestion_status: 'PENDING',
  };
  const adapter = liveFor(async (input, init) => {
    const path = new URL(String(input), 'http://web').pathname;
    if (path === `/api/v1/documents/${id}/versions` && init?.method === 'POST') {
      return Response.json(nextVersion, { status: 201 });
    }
    if (path === `/api/v1/documents/${id}/versions`) return Response.json(page([runtimeVersion, nextVersion]));
    if (path === `/api/v1/documents/${id}`) return Response.json(currentDocument);
    if (path === `/api/v1/documents/${id}/grants`) return Response.json(page([runtimeGrant]));
    throw new Error(`Unexpected request ${path}`);
  }).document;

  const file = new File([new Uint8Array([0x25, 0x50, 0x44, 0x46])], 'scan.pdf', { type: 'application/pdf' });
  const result = await adapter.uploadVersion(id, { file, name: file.name, size: file.size, type: file.type });

  assert.equal(result.id, nextVersionId);
  assert.equal(result.versionNumber, 3);
  assert.equal(result.status, 'PENDING');
  assert.equal(result.isServing, false);
});

test('live workspaces stitch Document DTOs to current Core classroom context', async () => {
  const readerQueries: (string | null)[] = [];
  const live = liveFor(async input => {
    const path = new URL(String(input), 'http://web');
    switch (path.pathname) {
      case '/api/v1/documents/policy': return Response.json(policy);
      case '/api/v1/documents': return Response.json(path.searchParams.has('cursor') ? page([]) : page([document], 'next'));
      case `/api/v1/documents/${id}`: return Response.json(detail);
      case '/api/v1/classes': return Response.json(page([klass, { ...klass, id: otherClass, status: 'ARCHIVED' }]));
      case `/api/v1/classes/${classId}`: return Response.json(klass);
      case `/api/v1/classes/${classId}/documents`: return Response.json(page([{ ...document, serving_version: 2 }]));
      case `/api/v1/classes/${classId}/documents/${id}/reader`:
        readerQueries.push(path.searchParams.get('version'));
        return Response.json(reader);
      case '/api/v1/users/me/notes': return Response.json(page([note]));
      case '/api/v1/users/me/bookmarks': return Response.json(page([{ ...note, created_at: created }]));
      default: throw new Error(`Unexpected request ${path.pathname}`);
    }
  });
  await live.session.identity.restore();
  const library = await live.loadWorkspace('t.library', {});
  assert.equal(library?.kind === 'ready' && library.libraryDocuments?.length, 1);
  const source = await live.loadWorkspace('t.libraryDocument', { documentId: id });
  assert.ok(source?.kind === 'ready' && source.sourceDocumentDetail);
  assert.deepEqual(source.sourceDocumentDetail.shareableClasses?.map(item => item.id), [classId]);
  assert.equal(source.sourceDocumentDetail.grants[0].className, klass.name);
  assert.equal(source.sourceDocumentDetail.grants[0].classStatus, 'ACTIVE');
  assert.equal(source.sourceDocumentDetail.grants[0].classCode, klass.code);
  for (const route of ['t.documents', 's.documents']) {
    const data = await live.loadWorkspace(route, { classId });
    assert.equal(data?.kind === 'ready' && data.classSummary?.id, classId);
    assert.equal(data?.kind === 'ready' && data.classDocuments?.[0].canRevokeGrant, route === 't.documents');
  }
  const notes = await live.loadWorkspace('s.notes', {});
  assert.ok(notes?.kind === 'ready');
  assert.equal(notes.studentNotes?.[0].className, klass.name);
  assert.equal(notes.studentBookmarks?.[0].classStatus, 'ACTIVE');
  const opened = await live.loadWorkspace('s.reader', { classId, documentId: id, version: '2' });
  assert.equal(opened?.kind === 'ready' && opened.readerModel?.pageContents?.[0].title, 'Mở đầu');
  await live.loadWorkspace('s.reader', { classId, documentId: id, version: '2.5' });
  const preview = await live.document.previewClassSource({ classId, documentId: id, version: 2 });
  assert.equal(preview.version, 2);
  assert.equal(preview.format, 'MD');
  const latestPreview = await live.document.previewClassSource({ classId, documentId: id });
  assert.equal(latestPreview.version, 2);
  assert.deepEqual(readerQueries, ['2', null, '2', null]);
  assert.equal(live.loadWorkspace('t.feed', { classId }), undefined);
});

test('teacher library remains readable when the optional upload-policy route is absent', async () => {
  const live = liveFor(async input => {
    const path = new URL(String(input), 'http://web').pathname;
    if (path === '/api/v1/documents/policy') {
      return Response.json({ error: { code: 'VALIDATION_ERROR', message: 'Unsupported route' } }, { status: 422 });
    }
    if (path === '/api/v1/documents') return Response.json(page([document]));
    throw new Error(`Unexpected request ${path}`);
  });
  await live.session.identity.restore();

  const workspace = await live.loadWorkspace('t.library', {});

  assert.equal(workspace?.kind, 'ready');
  assert.equal(workspace?.kind === 'ready' && workspace.libraryDocuments?.[0].id, id);
  assert.equal(workspace?.kind === 'ready' && workspace.capabilityPolicy?.maxSizeBytes, 50_000_000);
  assert.deepEqual(
    workspace?.kind === 'ready' && workspace.capabilityPolicy?.allowedExtensions,
    ['.pdf', '.pptx', '.docx', '.txt', '.md', '.markdown'],
  );
});

test('live Document runtime DTOs load teacher library and grant detail', async () => {
  const live = liveFor(async input => {
    const path = new URL(String(input), 'http://web');
    switch (path.pathname) {
      case '/api/v1/documents/policy':
        return Response.json({ error: { code: 'VALIDATION_ERROR', message: 'Unsupported route' } }, { status: 422 });
      case '/api/v1/documents':
        return Response.json(page([runtimeDocument]));
      case `/api/v1/documents/${id}`:
        return Response.json(runtimeDocument);
      case `/api/v1/documents/${id}/versions`:
        return Response.json(page([runtimeVersion]));
      case `/api/v1/documents/${id}/grants`:
        return Response.json(page([runtimeGrant]));
      case '/api/v1/classes':
        return Response.json(page([klass]));
      default:
        throw new Error(`Unexpected request ${path.pathname}`);
    }
  });
  await live.session.identity.restore();

  const library = await live.loadWorkspace('t.library', {});
  assert.equal(library?.kind === 'ready' && library.libraryDocuments?.[0].format, 'PDF');
  assert.equal(library?.kind === 'ready' && library.libraryDocuments?.[0].processingStatus, 'READY');

  const detail = await live.loadWorkspace('t.libraryDocument', { documentId: id });
  assert.ok(detail?.kind === 'ready' && detail.sourceDocumentDetail);
  if (detail?.kind !== 'ready' || !detail.sourceDocumentDetail) throw new Error('Expected document detail');
  assert.equal(detail.sourceDocumentDetail.versions[0].isServing, true);
  assert.equal(detail.sourceDocumentDetail.grants[0].grantId, noteId);
  assert.deepEqual(detail.sourceDocumentDetail.shareableClasses?.map(item => item.id), [classId]);
});

test('class document enrichment fetches only the currently granted version', async () => {
  const calls: string[] = [];
  const live = liveFor(async input => {
    const path = new URL(String(input), 'http://web').pathname;
    calls.push(path);
    if (path === `/api/v1/classes/${classId}`) return Response.json(klass);
    if (path === `/api/v1/classes/${classId}/documents`) return Response.json(page([runtimeDocument]));
    if (path === `/api/v1/documents/${id}/versions/${versionId}`) return Response.json(runtimeVersion);
    throw new Error(`Unexpected request ${path}`);
  });
  await live.session.identity.restore();

  const workspace = await live.loadWorkspace('s.documents', { classId });

  assert.equal(workspace?.kind === 'ready' && workspace.classDocuments?.[0].format, 'PDF');
  assert.ok(calls.includes(`/api/v1/documents/${id}/versions/${versionId}`));
  assert.equal(calls.some(path => path === `/api/v1/documents/${id}/versions`), false);
});

test('legacy PDF-only reader uses only the active class-granted version', async () => {
  const calls: string[] = [];
  const live = liveFor(async input => {
    const url = new URL(String(input), 'http://web');
    calls.push(`${url.pathname}${url.search}`);
    if (url.pathname === `/api/v1/classes/${classId}/documents/${id}/reader`) {
      return Response.json({ error: { code: 'NOT_FOUND' } }, { status: 404 });
    }
    if (url.pathname === `/api/v1/classes/${classId}/documents`) {
      return Response.json(page([runtimeDocument]));
    }
    if (url.pathname === `/api/v1/documents/${id}/versions/${versionId}`) {
      return Response.json({ ...runtimeVersion, page_count: 1 });
    }
    if (url.pathname === '/api/v1/users/me/notes') return Response.json(page([]));
    if (url.pathname === `/api/v1/classes/${classId}/documents/${id}/download`) {
      return new Response(new Uint8Array([0x25, 0x50, 0x44, 0x46]), {
        headers: { 'Content-Type': 'application/pdf' },
      });
    }
    throw new Error(`Unexpected request ${url.pathname}`);
  });

  const reader = await live.loadWorkspace('s.reader', { classId, documentId: id });
  assert.equal(reader?.kind === 'ready' && reader.readerModel?.isSourceAccessible, true);
  assert.equal(reader?.kind === 'ready' && reader.readerModel?.document.activeVersionId, versionId);
  assert.equal(reader?.kind === 'ready' && reader.readerModel?.pageContents?.length, 0);
  assert.equal(reader?.kind === 'ready' && reader.readerModel?.document.format, 'PDF');
  const preview = await live.document.previewClassSource({ classId, documentId: id, version: 2 });
  assert.equal(preview.versionId, versionId);
  assert.deepEqual(preview.pages, []);

  const downloaded = await live.document.downloadClassDocument(classId, id, 2, versionId);
  assert.equal(downloaded.blob.type, 'application/pdf');
  assert.ok(calls.some(call => call.includes(`download?version=2&version_id=${versionId}`)));

  const historicalReader = live.loadWorkspace('s.reader', { classId, documentId: id, version: '1' });
  assert.ok(historicalReader);
  await assert.rejects(
    historicalReader,
    (error: unknown) => error instanceof ApiError && error.status === 404,
  );
});

test('legacy DOCX reader/preview and missing notes endpoints degrade gracefully', async () => {
  const docxVersion = {
    ...runtimeVersion,
    original_filename: 'de-toan-6.docx',
    mime_type: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
  };
  const live = liveFor(async input => {
    const url = new URL(String(input), 'http://web');
    if (url.pathname === `/api/v1/classes/${classId}/documents/${id}/reader`) {
      return Response.json({ error: { code: 'NOT_FOUND' } }, { status: 404 });
    }
    if (url.pathname === `/api/v1/classes/${classId}/documents`) {
      return Response.json(page([runtimeDocument]));
    }
    if (url.pathname === `/api/v1/documents/${id}/versions/${versionId}`) {
      return Response.json(docxVersion);
    }
    if (url.pathname === '/api/v1/users/me/notes' || url.pathname === '/api/v1/users/me/bookmarks') {
      return Response.json({ error: { code: 'NOT_FOUND' } }, { status: 404 });
    }
    if (url.pathname === '/api/v1/classes') {
      return Response.json(page([]));
    }
    throw new Error(`Unexpected request ${url.pathname}`);
  });

  const reader = await live.loadWorkspace('s.reader', { classId, documentId: id });
  assert.equal(reader?.kind === 'ready' && reader.readerModel?.document.format, 'DOCX');
  assert.equal(reader?.kind === 'ready' && reader.readerModel?.document.activeVersionId, versionId);
  assert.equal(reader?.kind === 'ready' && reader.readerModel?.pageContents?.length, 0);

  const preview = await live.document.previewClassSource({ classId, documentId: id, version: 2 });
  assert.equal(preview.format, 'DOCX');
  assert.equal(preview.versionId, versionId);
  assert.deepEqual(preview.pages, []);

  const notes = await live.loadWorkspace('s.notes', {});
  assert.equal(notes?.kind, 'ready');
  assert.deepEqual(notes.studentNotes, []);
  assert.deepEqual(notes.studentBookmarks, []);
});

test('live Document mutations use the contracted paths, confirm flags and narrow note edits', async () => {
  const calls: string[] = [];
  const adapter = liveFor(async (input, init) => {
    const path = String(input);
    const pathname = new URL(path, 'http://web').pathname;
    calls.push(`${init?.method} ${path}`);
    if (pathname === `/api/v1/documents/${id}/grants` && init?.method === 'POST') {
      assert.deepEqual(JSON.parse(String(init?.body)), { classroom_id: classId });
      return Response.json(runtimeGrant, { status: 201 });
    }
    if (pathname === `/api/v1/documents/${id}/grants` && init?.method === 'GET') {
      return Response.json(page([runtimeGrant]));
    }
    if (pathname === `/api/v1/documents/${id}/grants/${noteId}` && init?.method === 'DELETE') {
      return new Response(null, { status: 204 });
    }
    if (path.endsWith('/retry')) return Response.json({ ...version, processing_status: 'PENDING' });
    if (init?.method === 'GET' && path.startsWith('/api/v1/documents/')) return Response.json(detail);
    if (init?.method === 'PATCH') {
      assert.deepEqual(JSON.parse(String(init.body)), { note_text: 'Đã sửa' });
      return Response.json(note);
    }
    if (path.endsWith('/notes')) {
      assert.deepEqual(JSON.parse(String(init?.body)), { document_id: id, version_number: 2, locator: 'Trang 1', page_number: 1, note_text: 'Đã sửa' });
      return Response.json(note, { status: 201 });
    }
    if (path.endsWith('/toggle')) return Response.json({ bookmarked: false, bookmark: null });
    return new Response(null, { status: 204 });
  }).document;
  await adapter.shareDocument(id, [classId, classId]);
  await adapter.revokeShare(id, classId);
  await adapter.retryProcessing(id, 2);
  const edit = { documentId: id, classId, locator: 'Trang 1', version: 2, pageNumber: 1, noteText: 'Đã sửa' };
  await adapter.saveNote(edit);
  await adapter.saveNote({ ...edit, id: noteId });
  await adapter.deleteNote(noteId);
  await adapter.toggleBookmark(id, classId, edit.locator, edit.version, edit.pageNumber);
  await adapter.deleteDocument(id, { confirmMultiClass: true });
  assert.deepEqual(calls, [
    `POST /api/v1/documents/${id}/grants`, `GET /api/v1/documents/${id}/grants?limit=100`, `DELETE /api/v1/documents/${id}/grants/${noteId}`,
    `GET /api/v1/documents/${id}`, `POST /api/v1/documents/${id}/versions/${versionId}/retry`, `GET /api/v1/documents/${id}`,
    `POST /api/v1/classes/${classId}/notes`, `PATCH /api/v1/notes/${noteId}`, `DELETE /api/v1/notes/${noteId}`,
    `POST /api/v1/classes/${classId}/bookmarks/toggle`, `DELETE /api/v1/documents/${id}?confirm_multi_class=true`,
  ]);
});

test('live downloads preserve the filename and bytes and surface Document authorization failures', async () => {
  const bytes = new Uint8Array([0x80, 0xff, 0]);
  const live = liveFor(async (path, init) => {
    assert.equal(new Headers(init?.headers).get('accept'), '*/*');
    assert.match(String(path), /\/download\?version=2$/);
    return new Response(bytes, { headers: { 'Content-Disposition': "attachment; filename*=UTF-8''t%C3%A0i-li%E1%BB%87u.md" } });
  });
  const downloaded = await live.document.downloadClassDocument(classId, id, 2);
  assert.equal(downloaded.filename, 'tài-liệu.md');
  assert.deepEqual(new Uint8Array(await downloaded.blob.arrayBuffer()), bytes);
  const denied = liveFor(async () => Response.json({ error: { code: 'FORBIDDEN' } }, { status: 403 }));
  await assert.rejects(() => denied.document.downloadClassDocument(classId, id), (error: unknown) => error instanceof ApiError && error.status === 403);
});
