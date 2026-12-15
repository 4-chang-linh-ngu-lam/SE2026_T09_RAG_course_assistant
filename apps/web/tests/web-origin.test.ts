import test from 'node:test';
import assert from 'node:assert/strict';
import { resolveWebOrigin } from '../src/lib/api/web-origin';
import { createCoreProxy } from '../src/lib/api/proxy';
import { CloudRunIamTokenProvider } from '../src/lib/api/cloud-run-auth';

test('Preview BFF binds writes to the active deployment origin, not a stale static origin', async () => {
  const environment = {
    WEB_ORIGIN: 'https://production.example',
  };
  const originResolver = (request?: Request) => request ? resolveWebOrigin(request, environment) : undefined;
  let forwarded = 0;
  const proxy = createCoreProxy(
    () => 'https://core.example',
    (async () => { forwarded++; return Response.json({ ok: true }); }) as typeof fetch,
    originResolver,
    new CloudRunIamTokenProvider(false),
  );
  const previewOrigin = 'https://unique-preview.vercel.app';
  const allowed = await proxy(new Request(`${previewOrigin}/api/v1/auth/login`, {
    method: 'POST', headers: { Origin: previewOrigin }, body: '{}',
  }), ['auth', 'login']);
  assert.equal(allowed.status, 200);

  const denied = await proxy(new Request(`${previewOrigin}/api/v1/auth/login`, {
    method: 'POST', headers: { Origin: 'https://attacker.example' }, body: '{}',
  }), ['auth', 'login']);
  assert.equal(denied.status, 403);
  assert.equal(forwarded, 1);
});

test('Production BFF continues to require its explicitly configured public origin', () => {
  const preview = new Request('https://candidate.vercel.app/api/v1/auth/login', {
    method: 'POST', headers: { Origin: 'https://candidate.vercel.app' }, body: '{}',
  });
  assert.equal(resolveWebOrigin(preview, {
    WEB_ORIGIN: 'https://lumiforbrightfuture.io.vn',
  }), 'https://candidate.vercel.app');
  const production = new Request('https://lumiforbrightfuture.io.vn/api/v1/auth/login');
  assert.equal(resolveWebOrigin(production, { WEB_ORIGIN: 'https://lumiforbrightfuture.io.vn' }), 'https://lumiforbrightfuture.io.vn');
  assert.equal(resolveWebOrigin(production, {}), undefined);
  assert.equal(resolveWebOrigin(new Request('http://candidate.vercel.app'), {
    WEB_ORIGIN: 'https://lumiforbrightfuture.io.vn',
  }), 'https://lumiforbrightfuture.io.vn');
});

test('Preview BFF resolves the forwarded Vercel host when the framework URL is internal', () => {
  const previewOrigin = 'https://se-2026-t09-rag-course-assistant-unique.vercel.app';
  const request = new Request('http://internal-next:3000/api/v1/auth/login', {
    method: 'POST',
    headers: {
      Origin: previewOrigin,
      Host: 'internal-next:3000',
      'X-Forwarded-Host': 'se-2026-t09-rag-course-assistant-unique.vercel.app',
    },
    body: '{}',
  });
  assert.equal(resolveWebOrigin(request, { WEB_ORIGIN: 'https://old-preview.vercel.app' }), previewOrigin);

  const attacker = new Request('http://internal-next:3000/api/v1/auth/login', {
    method: 'POST',
    headers: {
      Origin: 'https://attacker.vercel.app',
      Host: 'internal-next:3000',
      'X-Forwarded-Host': 'se-2026-t09-rag-course-assistant-unique.vercel.app',
    },
    body: '{}',
  });
  assert.equal(resolveWebOrigin(attacker, { WEB_ORIGIN: 'https://old-preview.vercel.app' }), 'https://old-preview.vercel.app');
});
