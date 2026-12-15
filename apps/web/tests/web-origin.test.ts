import test from 'node:test';
import assert from 'node:assert/strict';
import { resolveWebOrigin } from '../src/lib/api/web-origin';
import { createCoreProxy } from '../src/lib/api/proxy';
import { CloudRunIamTokenProvider } from '../src/lib/api/cloud-run-auth';

test('Preview BFF binds writes to the active deployment origin, not a stale static origin', async () => {
  const environment = {
    VERCEL_ENV: 'preview',
    VERCEL_URL: 'unique-preview.vercel.app',
    WEB_ORIGIN: 'https://production.example',
  };
  const originResolver = () => resolveWebOrigin(environment);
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
  assert.equal(resolveWebOrigin({
    VERCEL_ENV: 'production',
    WEB_ORIGIN: 'https://lumiforbrightfuture.io.vn',
  }), 'https://lumiforbrightfuture.io.vn');
  assert.equal(resolveWebOrigin({ VERCEL_ENV: 'production' }), undefined);
  assert.equal(resolveWebOrigin({ VERCEL_ENV: 'preview', VERCEL_URL: 'https://attacker.example' }), undefined);
});
