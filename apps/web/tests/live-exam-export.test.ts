import assert from 'node:assert/strict';
import test from 'node:test';
import { routeHref } from '../src/config/routes';
import { createLearningProxy } from '../src/lib/api/proxy';
import { createLiveExamExport } from '../src/lib/data/live-exam-export';
import { createLiveIdentitySession } from '../src/lib/data/live-identity';
import { isRouteAvailable } from '../src/lib/route-availability';

const id = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`;
const classId = id(1);
const activityId = id(2);
const versionId = id(3);
const exportId = id(4);
const actorId = id(5);
const schoolId = id(6);
const web = 'https://web.example';
const upstream = 'https://learning.example';
const now = '2026-12-01T10:00:00Z';

const parts = (path: string) => path.slice(1).split('/').map(decodeURIComponent);
const reqTo = (path: string, init?: RequestInit) => new Request(`${web}/api/learning/v1${path}`, init);

test('Exam Export proxy allows contracted PDF/ZIP/lint endpoints and rejects traversal/invalid slugs', async () => {
  const hits: { url: string; accept: string | null }[] = [];
  const pdfBytes = Uint8Array.of(0x25, 0x50, 0x44, 0x46, 0x2d);
  const proxy = createLearningProxy(() => upstream, async (input, init) => {
    const headers = new Headers(init?.headers);
    const url = String(input);
    hits.push({ url, accept: headers.get('Accept') });
    if (url.includes('/files/')) {
      return new Response(pdfBytes, {
        status: 200,
        headers: {
          'Content-Type': 'application/pdf',
          'Content-Disposition': "attachment; filename*=UTF-8''De_101.pdf",
          'Content-Length': String(pdfBytes.byteLength),
          'X-Content-Type-Options': 'nosniff',
        },
      });
    }
    return Response.json({ items: [] }, { status: url.endsWith('/exports') && init?.method === 'POST' ? 201 : 200 });
  }, () => web);

  const exportPath = `/classes/${classId}/activities/${activityId}/versions/${versionId}/exports`;
  assert.equal((await proxy(reqTo(exportPath, { method: 'POST', headers: { Origin: web } }), parts(exportPath))).status, 201);
  assert.equal((await proxy(reqTo(exportPath), parts(exportPath))).status, 200);
  const statusPath = `/classes/${classId}/exam-exports/${exportId}`;
  assert.equal((await proxy(reqTo(statusPath), parts(statusPath))).status, 200);
  const lintPath = `/classes/${classId}/exam-exports/lint`;
  assert.equal((await proxy(reqTo(lintPath, { method: 'POST', headers: { Origin: web } }), parts(lintPath))).status, 200);

  const filePath = `${statusPath}/files/exam_101`;
  const downloadRes = await proxy(reqTo(filePath, { headers: { Accept: '*/*' } }), parts(filePath));
  assert.equal(downloadRes.status, 200);
  assert.equal(downloadRes.headers.get('Content-Type'), 'application/pdf');
  assert.equal(downloadRes.headers.get('Content-Disposition'), "attachment; filename*=UTF-8''De_101.pdf");
  assert.equal(downloadRes.headers.get('Content-Length'), String(pdfBytes.byteLength));
  assert.deepEqual(new Uint8Array(await downloadRes.arrayBuffer()), pdfBytes);

  // Invalid artifact slugs and traversal must fail with 404 without calling upstream
  const before = hits.length;
  for (const bad of ['..', 'bad.pdf', 'a/b', 'x'.repeat(65)]) {
    const res = await proxy(reqTo(`${statusPath}/files/${encodeURIComponent(bad)}`), [...parts(statusPath), 'files', bad]);
    assert.equal(res.status, 404);
  }
  assert.equal(hits.length, before);
});

test('createLiveExamExport handles lint, create, poll, and PDF/ZIP downloads', async () => {
  const pdfBytes = Uint8Array.of(0x25, 0x50, 0x44, 0x46);
  const zipBytes = Uint8Array.of(0x50, 0x4b, 0x03, 0x04);
  const jobDto = {
    id: exportId,
    school_id: schoolId,
    class_id: classId,
    activity_id: activityId,
    activity_version_id: versionId,
    content_sha256: 'a'.repeat(64),
    requested_by: actorId,
    status: 'COMPLETED',
    config: {
      form_codes: ['101', '102'],
      seed: 42,
      template_id: 'thpt_2025_standard',
      audience_mode: 'STUDENT_SAFE',
      artifacts: ['exam_pdfs', 'tex_source_zip'],
      sort_by_difficulty: true,
      header_override: null,
    },
    forms_manifest: { '101': ['q1'] },
    files: [
      { file_id: 'exam_101', kind: 'exam_pdfs', form_code: '101', filename: 'De_101.pdf', mime_type: 'application/pdf', size_bytes: 4, page_count: 2, sha256: 'b'.repeat(64) },
      { file_id: 'tex_source', kind: 'tex_source_zip', form_code: null, filename: 'De_LaTeX.zip', mime_type: 'application/zip', size_bytes: 4, page_count: 0, sha256: 'c'.repeat(64) },
    ],
    compile_errors: [],
    error_code: null,
    started_at: now,
    completed_at: now,
    created_at: now,
    updated_at: now,
  };

  const session = createLiveIdentitySession({
    fetcher: (async (input, init) => {
      const url = new URL(String(input), web);
      const req = new Request(url, init);
      if (url.pathname === '/api/v1/auth/refresh') {
        return Response.json({ access_token: 'tok', token_type: 'bearer', expires_in: 60 });
      }
      if (url.pathname === '/api/v1/users/me') {
        return Response.json({ id: actorId, school_id: schoolId, roles: ['LECTURER'], status: 'ACTIVE', display_name: 'GV', username: 'gv', email: null });
      }
      if (url.pathname === `/api/learning/v1/classes/${classId}/exam-exports/lint` && req.method === 'POST') {
        return Response.json({ valid: true, errors: [] });
      }
      if (url.pathname === `/api/learning/v1/classes/${classId}/activities/${activityId}/versions/${versionId}/exports`) {
        if (req.method === 'POST') return Response.json(jobDto, { status: 201 });
        return Response.json({ items: [jobDto] });
      }
      if (url.pathname === `/api/learning/v1/classes/${classId}/exam-exports/${exportId}`) {
        return Response.json(jobDto);
      }
      if (url.pathname.endsWith('/files/exam_101')) {
        return new Response(pdfBytes, {
          status: 200,
          headers: { 'Content-Type': 'application/pdf', 'Content-Disposition': "attachment; filename*=UTF-8''%C4%90%E1%BB%81%20101.pdf" },
        });
      }
      if (url.pathname.endsWith('/files/tex_source')) {
        return new Response(zipBytes, {
          status: 200,
          headers: { 'Content-Type': 'application/zip', 'Content-Disposition': 'attachment; filename="Ma_nguon_TeX.zip"' },
        });
      }
      throw new Error(`Unexpected call: ${req.method} ${url.pathname}`);
    }) as typeof fetch,
    onLost: () => undefined,
  });

  const port = createLiveExamExport(session);
  const lint = await port.lintLatex({ classId, questions: [{ id: 'q1', prompt: '$x^2=1$' }] });
  assert.equal(lint.valid, true);

  const created = await port.createExport({
    classId,
    activityId,
    versionId,
    formCodes: ['101', '102'],
    audienceMode: 'STUDENT_SAFE',
    artifacts: ['exam_pdfs', 'tex_source_zip'],
    sortByDifficulty: true,
  });
  assert.equal(created.status, 'COMPLETED');
  assert.equal(created.files.length, 2);

  const listed = await port.listExports({ classId, activityId, versionId });
  assert.equal(listed.length, 1);

  const fetched = await port.getExport({ classId, exportId });
  assert.equal(fetched.id, exportId);

  const pdfFile = await port.downloadExportFile({ classId, exportId, fileId: 'exam_101' });
  assert.equal(pdfFile.mimeType, 'application/pdf');
  assert.equal(pdfFile.filename, 'Đề 101.pdf');
  assert.deepEqual(new Uint8Array(await pdfFile.blob.arrayBuffer()), pdfBytes);

  const zipFile = await port.downloadExportFile({ classId, exportId, fileId: 'tex_source' });
  assert.equal(zipFile.mimeType, 'application/zip');
  assert.equal(zipFile.filename, 'Ma_nguon_TeX.zip');
  assert.deepEqual(new Uint8Array(await zipFile.blob.arrayBuffer()), zipBytes);
});

test('Exam Studio route is registered and enabled in live mode', () => {
  assert.equal(isRouteAvailable('t.examStudio', 'live'), true);
  assert.equal(routeHref('t.examStudio', { classId }), `/teacher/classes/${classId}/exam-studio`);
});
