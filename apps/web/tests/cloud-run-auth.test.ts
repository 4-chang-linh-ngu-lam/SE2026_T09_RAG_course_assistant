import test from 'node:test';
import assert from 'node:assert/strict';
import { CloudRunIamTokenProvider } from '../src/lib/api/cloud-run-auth';
import { createAiProxy, createCoreProxy, createLearningProxy } from '../src/lib/api/proxy';

const webOrigin = 'https://web.example';
const coreOrigin = 'https://core-123456789.asia-southeast1.run.app';

test('Cloud Run IAM requests a token for the exact origin and caches it per service', async () => {
  const metadataRequests: Array<{ url: URL; headers: Headers }> = [];
  const tokens = new CloudRunIamTokenProvider(true, async (input, init) => {
    metadataRequests.push({ url: new URL(String(input)), headers: new Headers(init?.headers) });
    return new Response('header.payload.signature');
  });

  assert.equal(await tokens.authorizationHeader(coreOrigin), 'Bearer header.payload.signature');
  assert.equal(await tokens.authorizationHeader(`${coreOrigin}/`), 'Bearer header.payload.signature');

  assert.equal(metadataRequests.length, 1);
  assert.equal(metadataRequests[0].url.origin, 'http://metadata.google.internal');
  assert.equal(metadataRequests[0].url.searchParams.get('audience'), coreOrigin);
  assert.equal(metadataRequests[0].url.searchParams.get('format'), 'full');
  assert.equal(metadataRequests[0].headers.get('Metadata-Flavor'), 'Google');
});

test('Core BFF keeps the User JWT and adds Cloud Run IAM in its separate header', async () => {
  const tokens = new CloudRunIamTokenProvider(
    true,
    async () => new Response('google.header.signature'),
  );
  let upstreamHeaders: Headers | undefined;
  const proxy = createCoreProxy(
    () => coreOrigin,
    async (_input, init) => {
      upstreamHeaders = new Headers(init?.headers);
      return Response.json({ id: 'student-1' });
    },
    () => webOrigin,
    tokens,
  );

  const response = await proxy(
    new Request(`${webOrigin}/api/v1/users/me`, {
      headers: {
        Authorization: 'Bearer user-access-jwt',
        Origin: webOrigin,
        'X-Serverless-Authorization': 'Bearer browser-supplied-value',
      },
    }),
    ['users', 'me'],
  );

  assert.equal(response.status, 200);
  assert.equal(upstreamHeaders?.get('Authorization'), 'Bearer user-access-jwt');
  assert.equal(upstreamHeaders?.get('X-Serverless-Authorization'), 'Bearer google.header.signature');
});

test('Cloud Run IAM is fail-closed and disabled local proxy never forwards caller tokens', async () => {
  const failingProvider = new CloudRunIamTokenProvider(true, async () => new Response('denied', { status: 403 }));
  let upstreamCalls = 0;
  const failingProxy = createCoreProxy(
    () => coreOrigin,
    async () => { upstreamCalls += 1; return Response.json({}); },
    () => webOrigin,
    failingProvider,
  );
  const request = () => new Request(`${webOrigin}/api/v1/users/me`, {
    headers: { Authorization: 'Bearer user-access-jwt', Origin: webOrigin },
  });

  assert.equal((await failingProxy(request(), ['users', 'me'])).status, 503);
  assert.equal(upstreamCalls, 0);
  await assert.rejects(
    () => failingProvider.authorizationHeader('https://core.example.test'),
    /allow-listed HTTPS service origin/,
  );

  let localHeaders: Headers | undefined;
  const localProxy = createCoreProxy(
    () => 'http://core:8000',
    async (_input, init) => {
      localHeaders = new Headers(init?.headers);
      return Response.json({});
    },
    () => 'http://localhost:3000',
    new CloudRunIamTokenProvider(false, async () => { throw new Error('must not fetch metadata'); }),
  );
  await localProxy(
    new Request('http://localhost:3000/api/v1/users/me', {
      headers: {
        Authorization: 'Bearer user-access-jwt',
        'X-Serverless-Authorization': 'Bearer browser-supplied-value',
      },
    }),
    ['users', 'me'],
  );
  assert.equal(localHeaders?.get('X-Serverless-Authorization'), null);
});

test('Learning and AI BFFs attach IAM tokens without replacing application JWTs', async () => {
  const classId = '00000000-0000-4000-8000-000000000001';
  const cases = [
    {
      origin: 'https://learning-123456789.asia-southeast1.run.app',
      path: `/classes/${classId}/practices`,
      proxy: (upstream: typeof fetch, tokens: CloudRunIamTokenProvider) =>
        createLearningProxy(() => 'https://learning-123456789.asia-southeast1.run.app', upstream, () => webOrigin, tokens),
      route: (path: string) => path.slice(1).split('/'),
      requestPath: (path: string) => `/api/learning/v1${path}`,
      upstreamPath: (path: string) => `/api/v1${path}`,
    },
    {
      origin: 'https://ai-123456789.asia-southeast1.run.app',
      path: `/classes/${classId}/tutor/config`,
      proxy: (upstream: typeof fetch, tokens: CloudRunIamTokenProvider) =>
        createAiProxy(() => 'https://ai-123456789.asia-southeast1.run.app', upstream, () => webOrigin, tokens),
      route: (path: string) => path.slice(1).split('/'),
      requestPath: (path: string) => `/api/ai/v1${path}`,
      upstreamPath: (path: string) => `/api/v1${path}`,
    },
  ];

  for (const item of cases) {
    const tokens = new CloudRunIamTokenProvider(true, async (input) => {
      const metadataUrl = new URL(String(input));
      assert.equal(metadataUrl.searchParams.get('audience'), item.origin);
      return new Response('header.payload.signature');
    });
    let upstreamHeaders: Headers | undefined;
    const upstream = async (input: URL | RequestInfo, init?: RequestInit) => {
      assert.equal(new URL(String(input)).pathname, item.upstreamPath(item.path));
      upstreamHeaders = new Headers(init?.headers);
      return Response.json({ items: [] });
    };
    const proxy = item.proxy(upstream as typeof fetch, tokens);
    const response = await proxy(
      new Request(`${webOrigin}${item.requestPath(item.path)}`, {
        headers: { Authorization: 'Bearer application-user-jwt' },
      }),
      item.route(item.path),
    );

    assert.equal(response.status, 200, `IAM-protected upstream failed: ${item.origin}`);
    assert.equal(upstreamHeaders?.get('Authorization'), 'Bearer application-user-jwt');
    assert.equal(upstreamHeaders?.get('X-Serverless-Authorization'), 'Bearer header.payload.signature');
  }
});
