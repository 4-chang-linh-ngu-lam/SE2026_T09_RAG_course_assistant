import { findOperation, operationQueryParameters } from './operations';
import { findServiceRoute } from './service-routes';

const CLOUD_RUN_TOKEN_CACHE_MS = 4 * 60 * 1000;
const cloudRunTokenCache = new Map<string, { token: string; expiresAt: number }>();

async function cloudRunIdTokenHeader(value: string): Promise<string> {
  const target = new URL(value);
  if (target.protocol !== 'https:' || !target.hostname.endsWith('.run.app') || target.username || target.password || target.pathname !== '/' || target.search || target.hash) {
    throw new Error('Cloud Run IAM requires a run.app HTTPS origin');
  }
  const audience = target.origin;
  const now = Date.now();
  const cached = cloudRunTokenCache.get(audience);
  if (cached && cached.expiresAt > now) return `Bearer ${cached.token}`;
  const metadata = new URL('http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/identity');
  metadata.searchParams.set('audience', audience);
  let response: Response;
  try {
    response = await fetch(metadata, {
      headers: { 'Metadata-Flavor': 'Google' },
      cache: 'no-store',
      signal: AbortSignal.timeout(2000),
    });
  } catch {
    throw new Error('Cloud Run IAM identity token is unavailable');
  }
  if (!response.ok) throw new Error('Cloud Run IAM identity token is unavailable');
  const token = (await response.text()).trim();
  if (!token || token.length > 16_384 || token.split('.').length !== 3) {
    throw new Error('Cloud Run IAM identity token response is invalid');
  }
  cloudRunTokenCache.set(audience, { token, expiresAt: now + CLOUD_RUN_TOKEN_CACHE_MS });
  return `Bearer ${token}`;
}

function failure(code: string, message: string, status: number) {
  return Response.json({ error: { code, message } }, { status, headers: { 'Cache-Control': 'no-store' } });
}
export function createCoreProxy(getOrigin: () => string | undefined, fetcher: typeof fetch = fetch, getWebOrigin?: () => string | undefined, getServiceOrigin?: (service: 'document' | 'learning' | 'notification' | 'ai') => string | undefined, getCloudRunIdToken?: (origin: string) => Promise<string>) {
  return async function proxy(request: Request, parts: string[]) {
    const path = '/' + parts.join('/');
    // Dedicated service contracts own their public paths, including Notification's
    // /notifications routes which used to be forwarded to Core.
    const serviceRoute = findServiceRoute(request.method, path);
    const operation = serviceRoute ? undefined : findOperation(request.method, path);
    if (parts.some(p => !p || p.includes('/') || p.includes('\\') || p === '.' || p === '..') || (!operation && !serviceRoute)) {
      return failure('NOT_FOUND', 'Không tìm thấy nội dung.', 404);
    }
    const method = request.method;
    let publicOrigin: string;
    try {
      const configured = getWebOrigin ? getWebOrigin() : new URL(request.url).origin;
      if (!configured) throw new Error();
      const origin = new URL(configured);
      if (!['http:', 'https:'].includes(origin.protocol) || origin.username || origin.password || origin.pathname !== '/' || origin.search || origin.hash) throw new Error();
      publicOrigin = origin.origin;
    } catch { return failure('CONFIGURATION_ERROR', 'Dịch vụ chưa sẵn sàng.', 503); }
    if (!['GET', 'HEAD'].includes(method) && request.headers.get('Origin') !== publicOrigin) {
      return failure('FORBIDDEN', 'Yêu cầu không hợp lệ.', 403);
    }
    let origin: URL;
    try {
      const configured = serviceRoute ? getServiceOrigin?.(serviceRoute.service) : getOrigin(); if (!configured) throw new Error();
      origin = new URL(configured);
      if (!['http:', 'https:'].includes(origin.protocol) || origin.username || origin.password || origin.search || origin.hash || origin.pathname !== '/') throw new Error();
    } catch { return failure('CONFIGURATION_ERROR', 'Dịch vụ chưa sẵn sàng.', 503); }
    const target = new URL('/api/v1' + path, origin);
    const incoming = new URL(request.url);
    // Forward only query parameters explicitly documented for the matched operation.
    for (const key of (operation ? operationQueryParameters[operation] : serviceRoute?.query) ?? []) {
      if (incoming.searchParams.has(key)) target.searchParams.set(key, incoming.searchParams.get(key)!);
    }
    const headers = new Headers({ Accept: serviceRoute?.streaming ? 'text/event-stream' : 'application/json' });
    for (const name of ['authorization', 'content-type', 'origin', 'referer', 'x-correlation-id', 'x-admin-reason', 'idempotency-key']) {
      const value = request.headers.get(name); if (value) headers.set(name, value);
    }
    if (process.env.CLOUD_RUN_IAM_AUTH_ENABLED === 'true') {
      try {
        headers.set(
          'X-Serverless-Authorization',
          await (getCloudRunIdToken ?? cloudRunIdTokenHeader)(origin.origin),
        );
      } catch {
        return failure('UPSTREAM_UNAVAILABLE', 'Chưa thể xác thực với dịch vụ nội bộ.', 503);
      }
    }
    // HttpOnly refresh cookies belong to Core and are never forwarded to microservices.
    if (!serviceRoute) {
      const cookie = request.headers.get('cookie'); if (cookie) headers.set('cookie', cookie);
    }
    try {
      const init: RequestInit & { duplex?: 'half' } = {
        method,
        headers,
        body: ['GET', 'HEAD'].includes(method) ? undefined : request.body,
        cache: 'no-store',
        redirect: 'manual',
        signal: AbortSignal.timeout((serviceRoute?.timeoutSeconds ?? 15) * 1000),
      };
      if (!['GET', 'HEAD'].includes(method) && request.body) init.duplex = 'half';
      const upstream = await fetcher(target, init);
      if (upstream.status >= 300 && upstream.status < 400) return failure('UPSTREAM_ERROR', 'Dịch vụ chưa sẵn sàng.', 502);
      const responseHeaders = new Headers({ 'Cache-Control': 'no-store' });
      for (const name of ['content-type', 'content-disposition', 'content-length', 'cache-control', 'x-accel-buffering', 'x-content-sha256', 'x-content-type-options', 'x-document-id', 'x-document-version-id', 'x-correlation-id', 'retry-after', 'x-token-delivery-status']) { const value = upstream.headers.get(name); if (value) responseHeaders.set(name, value); }
      for (const cookie of upstream.headers.getSetCookie()) responseHeaders.append('Set-Cookie', cookie);
      const body = upstream.status === 204 ? null : serviceRoute?.streaming ? upstream.body : await upstream.arrayBuffer();
      return new Response(body, { status: upstream.status, headers: responseHeaders });
    } catch { return failure('UPSTREAM_UNAVAILABLE', 'Chưa kết nối được máy chủ. Vui lòng thử lại sau.', 503); }
  };
}
