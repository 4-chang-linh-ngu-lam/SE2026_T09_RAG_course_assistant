import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, writeFile, readFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { assertDataSource, resolveDataMode } from '../config/data-mode.mjs';
import configure from '../next.config.mjs';
import { inspectSource } from '../scripts/boundary-policy.mjs';
import { findFixtureLeaks } from '../scripts/release-policy.mjs';
import { createHttpClient } from '../src/lib/api/http';
import { createCoreProxy } from '../src/lib/api/proxy';
import { ApiError } from '../src/lib/api/errors';
import { decodeMutation, decodeUser } from '../src/lib/api/decoders';
import { isImplementedOperation } from '../src/lib/api/operations';
import { findServiceRoute } from '../src/lib/api/service-routes';
import { safeReturnTo } from '../src/lib/navigation';

test('production rejects mock, including actual Next config', () => {
  assert.equal(resolveDataMode(undefined, true), 'live');
  assert.throws(() => resolveDataMode('mock', true));
  assert.throws(() => resolveDataMode('typo', false));
  const previous = process.env.NEXT_PUBLIC_DATA_MODE;
  try { process.env.NEXT_PUBLIC_DATA_MODE = 'mock'; assert.throws(() => configure('phase-production-build')); }
  finally { if (previous === undefined) delete process.env.NEXT_PUBLIC_DATA_MODE; else process.env.NEXT_PUBLIC_DATA_MODE = previous; }
});
test('boundary analysis rejects fixture imports, bypasses and persisted credentials', () => {
  assert.ok(inspectSource('src/features/example.ts', "import { users } from '../../dev/mocks/fixtures';").length);
  assert.ok(inspectSource('app/example/page.tsx', "fetch('/api/v1/users/me');").length);
  assert.ok(inspectSource('src/features/example.ts', "window.localStorage.setItem('access', token);").length);
  assert.ok(inspectSource('src/features/example.ts', "import { adapter } from '@data-adapter';").length);
  assert.ok(inspectSource('src/features/example.ts', "require('../../dev/mocks/fixtures');").length);
  assert.ok(inspectSource('src/features/example.ts', "import(variablePath);").length);
  assert.equal(inspectSource('src/features/example.ts', "import { adapter } from '@/lib/data';").length, 0);
});
test('adapter provenance cannot silently differ from selected live mode', () => {
  assert.throws(() => assertDataSource('live', 'mock', false));
  assert.throws(() => assertDataSource('mock', 'mock', true));
  assert.doesNotThrow(() => assertDataSource('live', 'live', true));
});
test('schema mismatch after a successful mutation is an unknown outcome', () => {
  assert.throws(() => decodeMutation(decodeUser, { unexpected: true }), (e: unknown) => e instanceof ApiError && e.outcome === 'unknown');
});
test('release scanner detects a fixture leak, not just a source filename', async () => {
  const dir = await mkdtemp(join(tmpdir(), 'lumi-release-'));
  try { await writeFile(join(dir, 'chunk.js'), 'const data="__LUMI_PREVIEW_FIXTURE_CANARY_20261018__";'); assert.equal((await findFixtureLeaks(dir)).length, 1); }
  finally { await rm(dir, { recursive: true, force: true }); }
});
test('transport sends exact login credentials without generic idempotency, includes cookie, no cache', async () => {
  let call: { url: string; options?: RequestInit } | null = null;
  const client = createHttpClient(() => null, (async (url, options) => { call = { url: String(url), options }; return Response.json({ ok: true }); }) as typeof fetch);
  await client('login', { body: { username: 'user', password: 'password' } });
  assert.equal(call!.url, '/api/v1/auth/login');
  assert.equal(call!.options!.credentials, 'include'); assert.equal(call!.options!.cache, 'no-store');
  assert.equal(new Headers(call!.options!.headers).has('Idempotency-Key'), false);
  assert.deepEqual(JSON.parse(String(call!.options!.body)), { username: 'user', password: 'password' });
});
test('network failure after mutation remains unknown, never retries or returns fixture success', async () => {
  let calls = 0; const client = createHttpClient(() => null, (async () => { calls++; throw new TypeError('offline'); }) as typeof fetch);
  await assert.rejects(() => client('createStudent', { body: { username: 'user' } }), (e: unknown) => e instanceof ApiError && e.outcome === 'unknown');
  assert.equal(calls, 1);
  await assert.rejects(() => client('me'), (e: unknown) => e instanceof ApiError && e.outcome === 'rejected');
});
test('invalid live response never becomes preview user data', () => {
  assert.throws(() => decodeUser({ id: 'x', roles: ['OWNER'], status: 'ACTIVE' }), ApiError);
});
test('unexpected successful HTTP status is not a confirmed mutation', async () => {
  const client = createHttpClient(() => null, (async () => Response.json({})) as typeof fetch);
  await assert.rejects(() => client('activate', { body: {} }), (e: unknown) => e instanceof ApiError && e.outcome === 'unknown');
});
test('configured public origin works behind an internal proxy URL', async () => {
  const proxy = createCoreProxy(() => 'http://core:8000', (async () => Response.json({})) as typeof fetch, () => 'https://school.example');
  const request = new Request('http://internal-next:3000/api/v1/auth/login', { method: 'POST', headers: { Origin: 'https://school.example' }, body: '{}' });
  assert.equal((await proxy(request, ['auth','login'])).status, 200);
  const missing = createCoreProxy(() => 'http://core:8000', fetch, () => undefined);
  assert.equal((await missing(request, ['auth','login'])).status, 503);
});
test('only implemented public Core operations enter the proxy', () => {
  assert.equal(isImplementedOperation('POST', '/auth/login'), true);
  assert.equal(isImplementedOperation('POST', '/auth/register'), false);
  assert.equal(isImplementedOperation('GET', '/classes'), true);
  assert.equal(isImplementedOperation('GET', '/classes/00000000-0000-4000-8000-000000000101/posts'), true);
  assert.equal(isImplementedOperation('PUT', '/admin/classes/00000000-0000-4000-8000-000000000101/members'), true);
  assert.equal(isImplementedOperation('GET', '/admin/students/imports/00000000-0000-4000-8000-000000000101'), true);
  assert.equal(isImplementedOperation('DELETE', '/classes/00000000-0000-4000-8000-000000000101/posts/00000000-0000-4000-8000-000000000102'), true);
  assert.equal(isImplementedOperation('GET', '/classes/not-a-uuid/posts'), false);
  assert.equal(isImplementedOperation('GET', '/internal/v1/classes/x/access'), false);
  assert.equal(isImplementedOperation('POST', '/admin/students/../../auth/login/activation-codes'), false);
});
test('proxy preserves backend cookies, origin, retry/correlation metadata without service keys', async () => {
  let forwarded: Headers | undefined;
  const proxy = createCoreProxy(() => 'http://core:8000', (async (url, init) => {
    assert.equal(String(url), 'http://core:8000/api/v1/auth/login'); forwarded = new Headers(init?.headers);
    const headers = new Headers({ 'X-Correlation-ID': 'correlation', 'Retry-After': '3' });
    headers.append('Set-Cookie', 'refresh_token=opaque; HttpOnly; Path=/api/v1/auth');
    return Response.json({ access_token: 'opaque' }, { headers });
  }) as typeof fetch);
  const response = await proxy(new Request('http://localhost:3000/api/v1/auth/login', { method: 'POST', headers: { Origin: 'http://localhost:3000', 'X-Service-Key': 'must-not-forward' }, body: '{}' }), ['auth','login']);
  assert.equal(response.status, 200); assert.equal(forwarded!.get('Origin'), 'http://localhost:3000'); assert.equal(forwarded!.has('X-Service-Key'), false);
  assert.equal(response.headers.getSetCookie().length, 1); assert.equal(response.headers.get('Cache-Control'), 'no-store'); assert.equal(response.headers.get('X-Correlation-ID'), 'correlation');
});
test('document multipart uploads stream through the BFF without buffering the full body', async () => {
  const stream = new ReadableStream<Uint8Array>({
    start(controller) { controller.enqueue(new Uint8Array([1, 2, 3])); controller.close(); },
  });
  let initSeen: (RequestInit & { duplex?: string }) | undefined;
  const proxy = createCoreProxy(
    () => 'http://core:8000',
    (async (_url, init) => { initSeen = init; return Response.json({ id: 'document' }, { status: 201 }); }) as typeof fetch,
    () => 'https://school.example',
    () => 'http://document:8100',
  );
  const response = await proxy(
    new Request('https://school.example/api/v1/documents', {
      method: 'POST',
      headers: { Origin: 'https://school.example', 'Content-Type': 'multipart/form-data; boundary=test' },
      body: stream,
      duplex: 'half',
    } as RequestInit & { duplex: 'half' }),
    ['documents'],
  );
  assert.equal(response.status, 201);
  assert.equal(initSeen?.body, stream);
  assert.equal(initSeen?.duplex, 'half');
});
test('upstream outage produces 503, does not fall back to local data', async () => {
  const proxy = createCoreProxy(() => 'http://core:8000', (async () => { throw new TypeError('down'); }) as typeof fetch);
  const response = await proxy(new Request('http://localhost:3000/api/v1/users/me'), ['users','me']);
  assert.equal(response.status, 503); assert.equal((await response.json()).error.code, 'UPSTREAM_UNAVAILABLE');
});
test('Cloud Run IAM token uses its separate header and preserves the application JWT', async () => {
  const previous = process.env.CLOUD_RUN_IAM_AUTH_ENABLED;
  process.env.CLOUD_RUN_IAM_AUTH_ENABLED = 'true';
  let forwarded: Headers | undefined;
  let audience: string | undefined;
  const proxy = createCoreProxy(
    () => 'https://core-123456789.asia-southeast1.run.app',
    (async (_url, init) => {
      forwarded = new Headers(init?.headers);
      return Response.json({ id: 'user' });
    }) as typeof fetch,
    () => 'https://school.example',
    undefined,
    async origin => { audience = origin; return 'Bearer google-id-token'; },
  );
  try {
    const response = await proxy(
      new Request('https://school.example/api/v1/users/me', {
        headers: { Authorization: 'Bearer user-access-token' },
      }),
      ['users', 'me'],
    );
    assert.equal(response.status, 200);
    assert.equal(forwarded?.get('Authorization'), 'Bearer user-access-token');
    assert.equal(forwarded?.get('X-Serverless-Authorization'), 'Bearer google-id-token');
    assert.equal(audience, 'https://core-123456789.asia-southeast1.run.app');
  } finally {
    if (previous === undefined) delete process.env.CLOUD_RUN_IAM_AUTH_ENABLED;
    else process.env.CLOUD_RUN_IAM_AUTH_ENABLED = previous;
  }
});
test('missing configuration, cross-origin mutation and uncontracted paths are closed', async () => {
  let calls = 0; const fetcher = (async () => { calls++; return Response.json({}); }) as typeof fetch;
  assert.equal((await createCoreProxy(() => undefined, fetcher)(new Request('http://local/api/v1/users/me'), ['users','me'])).status, 503);
  assert.equal((await createCoreProxy(() => 'http://core', fetcher)(new Request('http://local/api/v1/auth/login', { method: 'POST', headers: { Origin: 'http://evil' } }), ['auth','login'])).status, 403);
  assert.equal((await createCoreProxy(() => 'http://core', fetcher)(new Request('http://local/api/v1/internal/v1/classes/x/access'), ['internal','v1','classes','x','access'])).status, 404); assert.equal(calls, 0);
});

test('service routing keeps classroom ownership explicit and rejects internal or unknown endpoints', () => {
  const id = '00000000-0000-4000-8000-000000000101';
  assert.equal(findServiceRoute('GET', `/classrooms/${id}/documents`)?.service, 'document');
  assert.equal(findServiceRoute('GET', `/classrooms/${id}/documents/${id}/versions/${id}/preview`)?.service, 'document');
  assert.equal(findServiceRoute('GET', `/classrooms/${id}/assignments`)?.service, 'learning');
  assert.equal(findServiceRoute('GET', `/classrooms/${id}/practice-questions`)?.service, 'learning');
  assert.equal(findServiceRoute('GET', `/classrooms/${id}/practice-sessions/history`)?.service, 'learning');
  assert.equal(findServiceRoute('GET', `/classrooms/${id}/active-assessment-attempts/mine`)?.service, 'learning');
  assert.equal(findServiceRoute('GET', `/questions/${id}/versions`)?.service, 'learning');
  assert.equal(findServiceRoute('GET', `/assignments/${id}/attempts/mine`)?.service, 'learning');
  assert.equal(findServiceRoute('GET', `/assignments/${id}/submissions`)?.service, 'learning');
  assert.equal(findServiceRoute('GET', `/attempts/${id}/grading`)?.service, 'learning');
  assert.equal(findServiceRoute('GET', `/attempts/${id}/grade-history`)?.service, 'learning');
  assert.equal(findServiceRoute('GET', `/attempts/${id}/practice-feedback`)?.service, 'learning');
  assert.equal(findServiceRoute('POST', `/classrooms/${id}/assignments/publish`)?.service, 'learning');
  assert.equal(findServiceRoute('POST', `/classrooms/${id}/assessments/drafts`)?.service, 'learning');
  assert.equal(findServiceRoute('PUT', `/assessments/${id}/draft`)?.service, 'learning');
  assert.equal(findServiceRoute('POST', `/assessments/${id}/questions/${id}/review`)?.service, 'learning');
  assert.equal(findServiceRoute('GET', '/notifications')?.service, 'notification');
  assert.equal(findServiceRoute('GET', `/classes/${id}/tutor/conversations`)?.service, 'ai');
  assert.equal(findServiceRoute('POST', `/tutor/conversations/${id}/messages`)?.service, 'ai');
  assert.equal(findServiceRoute('GET', `/tutor/conversations/${id}/messages`)?.service, 'ai');
  assert.equal(findServiceRoute('GET', `/internal/v1/classes/${id}/tutor/conversations`), undefined);
  assert.equal(findServiceRoute('GET', `/classrooms/${id}/posts`), undefined);
  assert.equal(findServiceRoute('GET', '/internal/v1/versions/not-a-uuid/file'), undefined);
  assert.equal(findServiceRoute('POST', `/documents/${id}/versions/${id}/jobs` )?.service, 'document');
});

test('BFF streams Tutor SSE to AI with user JWT and never forwards service keys', async () => {
  const id = '00000000-0000-4000-8000-000000000101';
  let target = '';
  let upstreamHeaders: Headers | undefined;
  const proxy = createCoreProxy(
    () => 'http://core:8000',
    (async (url, init) => {
      target = String(url);
      upstreamHeaders = new Headers(init?.headers);
      return new Response('event: start\ndata: {"message_id":"test"}\n\n', {
        headers: { 'Content-Type': 'text/event-stream', 'X-Accel-Buffering': 'no' },
      });
    }) as typeof fetch,
    () => 'https://school.example',
    service => service === 'ai' ? 'http://ai:8400' : undefined,
  );
  const response = await proxy(new Request(`https://school.example/api/v1/tutor/conversations/${id}/messages`, {
    method: 'POST',
    headers: { Origin: 'https://school.example', Authorization: 'Bearer user-jwt', Cookie: 'refresh_token=core-only', 'X-Service-Key': 'must-not-forward' },
    body: JSON.stringify({ operation: 'ASK', text: 'Giải thích giúp em.' }),
  }), ['tutor', 'conversations', id, 'messages']);

  assert.equal(target, `http://ai:8400/api/v1/tutor/conversations/${id}/messages`);
  assert.equal(upstreamHeaders?.get('Accept'), 'text/event-stream');
  assert.equal(upstreamHeaders?.get('Authorization'), 'Bearer user-jwt');
  assert.equal(upstreamHeaders?.has('Cookie'), false);
  assert.equal(upstreamHeaders?.has('X-Service-Key'), false);
  assert.equal(response.headers.get('Content-Type'), 'text/event-stream');
  assert.match(await response.text(), /event: start/);
});

test('Nginx Gateway forwards only to the BFF and rejects internal and encoded path separators', async () => {
  const config = await readFile(join(process.cwd(), '../../gateway/nginx.conf'), 'utf8');
  const cloudRunConfig = await readFile(join(process.cwd(), '../../gateway/cloudrun.conf'), 'utf8');
  assert.ok(config.includes('location ~* ^/(internal|_internal)(/|$)'));
  assert.ok(config.includes('request_uri ~* "%(2f|5c|2e)"'));
  assert.match(config, /proxy_pass\s+http:\/\/web:3000/);
  assert.doesNotMatch(config, /proxy_pass\s+http:\/\/(core|document|learning|notification):/);
  assert.match(config, /client_max_body_size\s+52m/);
  assert.ok(config.includes('default $request_id;'));
  assert.ok(cloudRunConfig.includes('http2 on;'));
  assert.match(cloudRunConfig, /proxy_request_buffering\s+off;/);
  assert.match(cloudRunConfig, /proxy_pass\s+http:\/\/127\.0\.0\.1:3000/);
});

test('BFF routes Document multipart bytes without text conversion and preserves safe download headers', async () => {
  const id = '00000000-0000-4000-8000-000000000101';
  const bytes = new Uint8Array([0, 255, 12, 128]);
  const requestBodies: ArrayBuffer[] = [];
  let requestIsStreamed = false;
  let destination = '';
  const proxy = createCoreProxy(() => 'http://core:8000', (async (url, init) => {
    destination = String(url);
    requestIsStreamed = init?.body instanceof ReadableStream && (init as RequestInit & { duplex?: string }).duplex === 'half';
    requestBodies.push(await new Response(init?.body).arrayBuffer());
    return new Response(bytes, { status: 200, headers: { 'Content-Type': 'application/pdf', 'Content-Disposition': 'attachment; filename="lesson.pdf"' } });
  }) as typeof fetch, () => 'https://school.example', service => service === 'document' ? 'http://document:8100' : undefined);
  const response = await proxy(new Request('https://school.example/api/v1/documents', {
    method: 'POST', headers: { Origin: 'https://school.example', 'Content-Type': 'multipart/form-data; boundary=unit' }, body: bytes,
  }), ['documents']);
  assert.equal(destination, 'http://document:8100/api/v1/documents');
  assert.equal(requestIsStreamed, true);
  assert.deepEqual([...new Uint8Array(requestBodies[0])], [...bytes]);
  assert.equal(response.headers.get('Content-Disposition'), 'attachment; filename="lesson.pdf"');
});

test('BFF preserves an exact 50 MB multipart body for the Document HTTP/2 upstream', async () => {
  const fileBytes = 50_000_000;
  const body = new Uint8Array(fileBytes);
  body[0] = 0x25;
  body[body.length - 1] = 0x7f;
  const forwarded: ArrayBuffer[] = [];
  const proxy = createCoreProxy(() => 'http://core:8000', (async (_url, init) => {
    assert.ok(init?.body instanceof ReadableStream);
    assert.equal((init as RequestInit & { duplex?: string }).duplex, 'half');
    forwarded.push(await new Response(init.body).arrayBuffer());
    return Response.json({ ok: true }, { status: 201 });
  }) as typeof fetch, () => 'https://school.example', service => service === 'document' ? 'https://document.example.run.app' : undefined);
  const response = await proxy(new Request('https://school.example/api/v1/documents', {
    method: 'POST',
    headers: { Origin: 'https://school.example', 'Content-Type': 'multipart/form-data; boundary=lumi-50mb' },
    body,
  }), ['documents']);
  assert.equal(response.status, 201);
  assert.equal(forwarded[0]?.byteLength, fileBytes);
  const result = new Uint8Array(forwarded[0]);
  assert.equal(result[0], 0x25);
  assert.equal(result[result.length - 1], 0x7f);
});

test('BFF routes the exact class PDF preview and preserves only source identity headers', async () => {
  const classId = '00000000-0000-4000-8000-000000000101';
  const documentId = '00000000-0000-4000-8000-000000000102';
  const versionId = '00000000-0000-4000-8000-000000000103';
  const bytes = new Uint8Array([37, 80, 68, 70]);
  let destination = '';
  const proxy = createCoreProxy(() => 'http://core:8000', (async (url, init) => {
    destination = String(url);
    assert.equal(new Headers(init?.headers).get('Authorization'), 'Bearer user-jwt');
    return new Response(bytes, { status: 200, headers: {
      'Content-Type': 'application/pdf',
      'Content-Disposition': 'inline; filename*=UTF-8\'\'lesson.pdf',
      'X-Document-ID': documentId,
      'X-Document-Version-ID': versionId,
    } });
  }) as typeof fetch, () => 'https://school.example', service => service === 'document' ? 'http://document:8100' : undefined);
  const response = await proxy(new Request(`https://school.example/api/v1/classrooms/${classId}/documents/${documentId}/versions/${versionId}/preview`, {
    headers: { Origin: 'https://school.example', Authorization: 'Bearer user-jwt', Cookie: 'refresh_token=core-only', 'X-Service-Key': 'must-not-forward' },
  }), ['classrooms', classId, 'documents', documentId, 'versions', versionId, 'preview']);
  assert.equal(destination, `http://document:8100/api/v1/classrooms/${classId}/documents/${documentId}/versions/${versionId}/preview`);
  assert.deepEqual([...new Uint8Array(await response.arrayBuffer())], [...bytes]);
  assert.equal(response.headers.get('X-Document-ID'), documentId);
  assert.equal(response.headers.get('X-Document-Version-ID'), versionId);
  assert.equal(response.headers.get('Content-Type'), 'application/pdf');
});

test('Notification public endpoints no longer fall through the legacy Core operation map', async () => {
  let target = '';
  const proxy = createCoreProxy(() => 'http://core:8000', (async url => { target = String(url); return Response.json({ items: [] }); }) as typeof fetch,
    () => 'https://school.example', service => service === 'notification' ? 'http://notification:8300' : undefined);
  const response = await proxy(new Request('https://school.example/api/v1/notifications'), ['notifications']);
  assert.equal(response.status, 200);
  assert.equal(target, 'http://notification:8300/api/v1/notifications');
});

test('proxy forwards only documented query parameters and Admin mutation headers', async () => {
  let target = '';
  let forwarded: Headers | undefined;
  const proxy = createCoreProxy(() => 'http://core:8000', (async (url, init) => {
    target = String(url);
    forwarded = new Headers(init?.headers);
    return Response.json({ id: 'ok' });
  }) as typeof fetch, () => 'https://school.example');
  const classId = '00000000-0000-4000-8000-000000000101';
  const response = await proxy(new Request(`https://school.example/api/v1/classes/${classId}/posts?limit=10&cursor=opaque&ignored=secret`, { headers: { Authorization: 'Bearer opaque', 'Idempotency-Key': '00000000-0000-4000-8000-000000000103', 'X-Service-Key': 'must-not-forward' } }), ['classes', classId, 'posts']);
  assert.equal(response.status, 200);
  const query = new URL(target).searchParams;
  assert.equal(new URL(target).pathname, `/api/v1/classes/${classId}/posts`);
  assert.deepEqual([...query.entries()].sort(), [['cursor', 'opaque'], ['limit', '10']]);
  const mutation = await proxy(new Request('https://school.example/api/v1/admin/users', { method: 'POST', headers: { Origin: 'https://school.example', 'X-Admin-Reason': 'ADMIN_INTERVENTION', 'Idempotency-Key': '00000000-0000-4000-8000-000000000103', 'X-Service-Key': 'must-not-forward' }, body: '{}' }), ['admin', 'users']);
  assert.equal(mutation.status, 200);
  assert.equal(forwarded?.get('Idempotency-Key'), '00000000-0000-4000-8000-000000000103');
  assert.equal(forwarded?.get('X-Admin-Reason'), 'ADMIN_INTERVENTION');
  assert.equal(forwarded?.has('X-Service-Key'), false);
});
test('return target rejects external URLs, unknown paths and wrong roles', () => {
  assert.equal(safeReturnTo('//evil/path', ['STUDENT'], '/student'), '/student');
  assert.equal(safeReturnTo('/admin/accounts', ['STUDENT'], '/student'), '/student');
  assert.equal(safeReturnTo('/student/classes/../../admin/accounts', ['STUDENT'], '/student'), '/student');
  assert.equal(safeReturnTo('/student/classes/class-1/documents', ['STUDENT'], '/student'), '/student/classes/class-1/documents');
});


test('Webpack and Turbopack resolve the same mode-specific adapter and keep output isolation', () => {
  const previous = process.env.NEXT_PUBLIC_DATA_MODE;
  try {
    for (const mode of ['live', 'mock']) {
      process.env.NEXT_PUBLIC_DATA_MODE = mode;
      const config = configure('phase-development-server');
      const expected = mode === 'mock' ? './dev/mocks/adapter.ts' : './src/lib/data/live.ts';
      assert.equal(config.turbopack.resolveAlias['@data-adapter'], expected);
      const webpack = { resolve: { alias: {} as Record<string, string> } };
      config.webpack(webpack);
      assert.ok(webpack.resolve.alias['@data-adapter$'].replaceAll('\\', '/').endsWith(expected.slice(1)));
      assert.equal(config.distDir, mode === 'mock' ? '.next-preview' : '.next');
    }
  } finally {
    if (previous === undefined) delete process.env.NEXT_PUBLIC_DATA_MODE; else process.env.NEXT_PUBLIC_DATA_MODE = previous;
  }
});
