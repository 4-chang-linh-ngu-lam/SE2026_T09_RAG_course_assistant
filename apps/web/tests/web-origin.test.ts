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
  let forwardedOrigin: string | null = null;
  const proxy = createCoreProxy(
    () => 'https://core.example',
    (async (_url, init) => {
      forwarded++;
      forwardedOrigin = new Headers(init?.headers).get('Origin');
      return Response.json({ ok: true });
    }) as typeof fetch,
    originResolver,
    new CloudRunIamTokenProvider(false),
    'current',
    () => environment.WEB_ORIGIN,
  );
  const previewOrigin = 'https://unique-preview.vercel.app';
  const allowed = await proxy(new Request(`${previewOrigin}/api/v1/auth/login`, {
    method: 'POST', headers: { Origin: previewOrigin, 'Sec-Fetch-Site': 'same-origin' }, body: '{}',
  }), ['auth', 'login']);
  assert.equal(allowed.status, 200);
  assert.equal(forwardedOrigin, environment.WEB_ORIGIN);

  const denied = await proxy(new Request(`${previewOrigin}/api/v1/auth/login`, {
    method: 'POST', headers: { Origin: 'https://attacker.vercel.app', 'Sec-Fetch-Site': 'cross-site' }, body: '{}',
  }), ['auth', 'login']);
  assert.equal(denied.status, 403);
  assert.equal(forwarded, 1);
});

test('Production BFF continues to require its explicitly configured public origin', () => {
  const preview = new Request('http://internal-next:3000/api/v1/auth/login', {
    method: 'POST', headers: { Origin: 'https://candidate.vercel.app', 'Sec-Fetch-Site': 'same-origin' }, body: '{}',
  });
  assert.equal(resolveWebOrigin(preview, { WEB_ORIGIN: 'https://old-preview.vercel.app' }), 'https://candidate.vercel.app');
  const production = new Request('https://lumiforbrightfuture.io.vn/api/v1/auth/login', {
    method: 'POST', headers: { Origin: 'https://lumiforbrightfuture.io.vn', 'Sec-Fetch-Site': 'same-origin' },
  });
  assert.equal(resolveWebOrigin(production, { WEB_ORIGIN: 'https://lumiforbrightfuture.io.vn' }), 'https://lumiforbrightfuture.io.vn');
  assert.equal(resolveWebOrigin(production, {}), undefined);
});

test('Vercel Preview uses its deployment URL while Production ignores that system URL', () => {
  const request = new Request('http://internal-next:3000/api/v1/auth/login', { method: 'POST', body: '{}' });
  assert.equal(resolveWebOrigin(request, {
    VERCEL_ENV: 'preview',
    VERCEL_URL: 'unique-preview.vercel.app',
    WEB_ORIGIN: 'https://old-preview.vercel.app',
  }), 'https://unique-preview.vercel.app');
  assert.equal(resolveWebOrigin(request, {
    VERCEL_ENV: 'production',
    VERCEL_URL: 'unique-preview.vercel.app',
    WEB_ORIGIN: 'https://lumiforbrightfuture.io.vn',
  }), 'https://lumiforbrightfuture.io.vn');
});

test('cross-site Vercel origins cannot override the configured public origin', () => {
  const previewOrigin = 'https://se-2026-t09-rag-course-assistant-unique.vercel.app';
  const request = new Request('http://internal-next:3000/api/v1/auth/login', {
    method: 'POST',
    headers: {
      Origin: 'https://attacker.vercel.app',
      'Sec-Fetch-Site': 'cross-site',
    },
    body: '{}',
  });
  assert.equal(resolveWebOrigin(request, { WEB_ORIGIN: 'https://old-preview.vercel.app' }), 'https://old-preview.vercel.app');
});

test('same-origin Fetch Metadata keeps Preview writes working behind an internal Next host', async () => {
  let forwarded = 0;
  const proxy = createCoreProxy(
    () => 'https://core.example',
    (async () => { forwarded++; return Response.json({ ok: true }); }) as typeof fetch,
    () => 'https://production.example',
    new CloudRunIamTokenProvider(false),
  );
  const preview = await proxy(new Request('http://internal-next:3000/api/v1/auth/login', {
    method: 'POST',
    headers: {
      Origin: 'https://deployment.vercel.app',
      'Sec-Fetch-Site': 'same-origin',
    },
    body: '{}',
  }), ['auth', 'login']);
  assert.equal(preview.status, 200);

  const crossSite = await proxy(new Request('http://internal-next:3000/api/v1/auth/login', {
    method: 'POST',
    headers: {
      Origin: 'https://attacker.vercel.app',
      'Sec-Fetch-Site': 'cross-site',
    },
    body: '{}',
  }), ['auth', 'login']);
  assert.equal(crossSite.status, 403);
  assert.equal(forwarded, 1);
});
