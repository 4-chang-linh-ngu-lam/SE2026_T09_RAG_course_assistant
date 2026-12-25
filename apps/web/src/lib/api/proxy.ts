import { findOperation, operationQueryParameters, operationTimeoutMs, operationUpstream } from './operations';
import { findLearningOperation, learningOperationTimeoutMs } from './learning-operations';
import { aiCellRegenerateTimeoutMs, aiProposalTimeoutMs, aiStreamTimeoutMs, findAiOperation } from './ai-operations';
import { cloudRunIamTokenProvider, type CloudRunIamTokenProvider } from './cloud-run-auth';

type OriginResolver = (request?: Request) => string | undefined;
type UpstreamResolvers = { core: OriginResolver; document?: OriginResolver };
export type DocumentApiContract = 'current' | 'legacy';

function failure(code: string, message: string, status: number) {
  return Response.json({ error: { code, message } }, {
    status, headers: { 'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff' },
  });
}
export function createCoreProxy(resolver: OriginResolver | UpstreamResolvers, fetcher: typeof fetch = fetch, getWebOrigin?: OriginResolver, iamTokens: CloudRunIamTokenProvider = cloudRunIamTokenProvider, documentApiContract: DocumentApiContract = 'current', getUpstreamOrigin?: () => string | undefined) {
  const origins = typeof resolver === 'function' ? { core: resolver } : resolver;
  return async function proxy(request: Request, parts: string[]) {
    const path = '/' + parts.join('/');
    const operation = findOperation(request.method, path);
    if (parts.some(p => !p || p.includes('/') || p.includes('\\') || p === '.' || p === '..') || !operation) {
      return failure('NOT_FOUND', 'Không tìm thấy nội dung.', 404);
    }
    const method = request.method;
    let publicOrigin: string;
    try {
      const configured = getWebOrigin ? getWebOrigin(request) : new URL(request.url).origin;
      if (!configured) throw new Error();
      const origin = new URL(configured);
      if (!['http:', 'https:'].includes(origin.protocol) || origin.username || origin.password || origin.pathname !== '/' || origin.search || origin.hash) throw new Error();
      publicOrigin = origin.origin;
    } catch { return failure('CONFIGURATION_ERROR', 'Dịch vụ chưa sẵn sàng.', 503); }
    const hasRequestBody = method !== 'GET' && method !== 'HEAD';
    const originMatches = request.headers.get('Origin') === publicOrigin;
    const browserSameOrigin = request.headers.get('Sec-Fetch-Site') === 'same-origin';
    if (hasRequestBody && !originMatches && !browserSameOrigin) {
      return failure('FORBIDDEN', 'Yêu cầu không hợp lệ.', 403);
    }
    const service = operationUpstream(operation);
    const incoming = new URL(request.url);
    let legacyPreview = false;
    let legacyDownloadFallbackPath: string | undefined;
    let servicePath = path;
    if (service === 'document' && operation === 'classDocumentDownload') {
      const match = path.match(/^\/classes\/([0-9a-f-]{36})\/documents\/([0-9a-f-]{36})\/download$/i);
      const versionId = incoming.searchParams.get('version_id');
      const wantsOriginal = incoming.searchParams.get('original') === '1';
      if (match && versionId && /^[0-9a-f-]{36}$/i.test(versionId)) {
        legacyDownloadFallbackPath = `/documents/${match[2]}/versions/${versionId}/download`;
        if (documentApiContract === 'legacy') {
          servicePath = wantsOriginal
            ? legacyDownloadFallbackPath
            : `/classrooms/${match[1]}/documents/${match[2]}/versions/${versionId}/preview`;
          legacyPreview = true;
        }
      } else if (documentApiContract === 'legacy') {
        return failure('VALIDATION_ERROR', 'Phiên bản tài liệu chưa sẵn sàng để tải.', 422);
      }
    } else if (documentApiContract === 'legacy' && service === 'document' && operation === 'classDocuments') {
      servicePath = path.replace(/^\/classes\/([^/]+)\/documents$/, '/classrooms/$1/documents');
    }
    let origin: URL;
    try {
      const configured = origins[service]?.(); if (!configured) throw new Error();
      origin = new URL(configured);
      if (!['http:', 'https:'].includes(origin.protocol) || origin.username || origin.password || origin.search || origin.hash || origin.pathname !== '/') throw new Error();
    } catch {
      return failure('CONFIGURATION_ERROR', service === 'document' ? 'Dịch vụ tài liệu chưa sẵn sàng.' : 'Dịch vụ chưa sẵn sàng.', 503);
    }
    const target = new URL('/api/v1' + servicePath, origin);
    // Forward only query parameters explicitly documented for the matched operation.
    for (const key of legacyPreview ? [] : operationQueryParameters[operation] ?? []) {
      if (incoming.searchParams.has(key)) target.searchParams.set(key, incoming.searchParams.get(key)!);
    }
    // Binary pass-through: original files and question figures (PNG) from Document.
    const download = operation === 'classDocumentDownload' || operation === 'documentVersionDownload' || operation === 'classDocumentFigure';
    const headers = new Headers({ Accept: download ? '*/*' : 'application/json' });
    if (download) headers.set('Accept-Encoding', 'identity');
    const requestHeaders = ['authorization', 'content-type', 'origin', 'referer', 'x-correlation-id'];
    if (service === 'core') requestHeaders.push('cookie', 'x-admin-reason', 'idempotency-key');
    for (const name of requestHeaders) {
      const value = request.headers.get(name); if (value) headers.set(name, value);
    }
    if (getUpstreamOrigin && hasRequestBody) {
      try { headers.set('Origin', serviceOrigin(getUpstreamOrigin()).origin); }
      catch { return failure('CONFIGURATION_ERROR', 'Dịch vụ chưa sẵn sàng.', 503); }
    }
    try {
      const iamAuthorization = await iamTokens.authorizationHeader(origin.origin);
      if (iamAuthorization) headers.set('X-Serverless-Authorization', iamAuthorization);
      const body = hasRequestBody ? await request.arrayBuffer() : undefined;
      let upstream = await fetcher(target, {
        method, headers, body: body?.byteLength ? body : undefined, cache: 'no-store', redirect: 'manual',
        signal: AbortSignal.timeout(operationTimeoutMs(operation)),
      });
      if (legacyDownloadFallbackPath && upstream.status === 415) {
        // Class-scoped authorization succeeded on /preview, which only renders PDF and returns 415 for non-PDFs.
        await upstream.body?.cancel().catch(() => {});
        upstream = await fetcher(new URL('/api/v1' + legacyDownloadFallbackPath, origin), {
          method, headers, cache: 'no-store', redirect: 'manual',
          signal: AbortSignal.timeout(operationTimeoutMs(operation)),
        });
      }
      if (upstream.status >= 300 && upstream.status < 400) return failure('UPSTREAM_ERROR', 'Dịch vụ chưa sẵn sàng.', 502);
      const responseHeaders = new Headers({ 'Cache-Control': 'no-store' });
      const allowedHeaders = ['content-type', 'x-correlation-id', 'retry-after', 'x-token-delivery-status'];
      if (download) {
        if (operation === 'classDocumentDownload' || operation === 'documentVersionDownload') allowedHeaders.push('content-disposition');
        const encoding = upstream.headers.get('content-encoding');
        if (!encoding || encoding === 'identity') allowedHeaders.push('content-length');
      }
      for (const name of allowedHeaders) { const value = upstream.headers.get(name); if (value) responseHeaders.set(name, value); }
      if (service === 'core') {
        for (const cookie of upstream.headers.getSetCookie()) responseHeaders.append('Set-Cookie', cookie);
        const secureAttr = publicOrigin.startsWith('https://') ? '; Secure' : '';
        if ((operation === 'login' || operation === 'refresh') && upstream.ok) {
          responseHeaders.append('Set-Cookie', `lumi_session=1; Path=/; HttpOnly; SameSite=Lax; Max-Age=2592000${secureAttr}`);
        } else if (operation === 'logout' || operation === 'logoutAll' || (operation === 'refresh' && upstream.status === 401)) {
          responseHeaders.append('Set-Cookie', `lumi_session=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0${secureAttr}`);
        }
      }
      const responseBody = upstream.status === 204 ? null : download && upstream.ok ? upstream.body : await upstream.arrayBuffer();
      return new Response(responseBody, { status: upstream.status, headers: responseHeaders });
    } catch { return failure('UPSTREAM_UNAVAILABLE', 'Chưa kết nối được máy chủ. Vui lòng thử lại sau.', 503); }
  };
}

function serviceOrigin(configured: string | undefined): URL {
  if (!configured) throw new Error('Missing origin');
  const url = new URL(configured);
  if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password ||
      url.pathname !== '/' || url.search || url.hash) throw new Error('Invalid origin');
  return url;
}

export function createLearningProxy(
  getOrigin: () => string | undefined,
  fetcher: typeof fetch = fetch,
  getWebOrigin?: OriginResolver,
  iamTokens: CloudRunIamTokenProvider = cloudRunIamTokenProvider,
  gatewayBff = false,
  getUpstreamOrigin?: () => string | undefined,
) {
  return async function proxy(request: Request, parts: string[]) {
    const operation = findLearningOperation(request.method, parts);
    if (!operation) return failure('NOT_FOUND', 'Không tìm thấy nội dung.', 404);

    if (operation.method !== 'GET') {
      let webOrigin: string;
      try { webOrigin = serviceOrigin(getWebOrigin ? getWebOrigin(request) : new URL(request.url).origin).origin; }
      catch { return failure('CONFIGURATION_ERROR', 'Dịch vụ học tập chưa sẵn sàng.', 503); }
      const originMatches = request.headers.get('Origin') === webOrigin;
      const browserSameOrigin = request.headers.get('Sec-Fetch-Site') === 'same-origin';
      if (!originMatches && !browserSameOrigin) {
        return failure('FORBIDDEN', 'Yêu cầu không hợp lệ.', 403);
      }
    }

    let target: URL;
    try {
      const apiPrefix = gatewayBff ? '/api/learning/v1/' : '/api/v1/';
      target = new URL(apiPrefix + parts.map(encodeURIComponent).join('/'), serviceOrigin(getOrigin()));
    } catch {
      return failure('CONFIGURATION_ERROR', 'Dịch vụ học tập chưa sẵn sàng.', 503);
    }

    const incoming = new URL(request.url);
    for (const key of operation.query) {
      const value = incoming.searchParams.get(key);
      if (value !== null) target.searchParams.set(key, value);
    }

    const headers = new Headers({ Accept: operation.mode === 'binary' ? 'application/octet-stream' : 'application/json' });
    const forwardedHeaders = ['authorization', 'content-type', 'x-correlation-id', 'idempotency-key', 'x-admin-reason', 'accept'];
    if (gatewayBff) forwardedHeaders.push('origin');
    for (const name of forwardedHeaders) {
      const value = request.headers.get(name);
      if (value) headers.set(name, value);
    }
    if (gatewayBff && getUpstreamOrigin && operation.method !== 'GET') {
      try { headers.set('Origin', serviceOrigin(getUpstreamOrigin()).origin); }
      catch { return failure('CONFIGURATION_ERROR', 'Dịch vụ học tập chưa sẵn sàng.', 503); }
    }

    try {
      const iamAuthorization = await iamTokens.authorizationHeader(target.origin);
      if (iamAuthorization) headers.set('X-Serverless-Authorization', iamAuthorization);
      const body = operation.method === 'GET' ? undefined : await request.arrayBuffer();
      const upstream = await fetcher(target, {
        method: operation.method, headers, body, cache: 'no-store', redirect: 'manual',
        signal: AbortSignal.any([request.signal, AbortSignal.timeout(learningOperationTimeoutMs(operation))]),
      });
      if (upstream.status >= 300 && upstream.status < 400) {
        await upstream.body?.cancel();
        return failure('UPSTREAM_ERROR', 'Phản hồi dịch vụ học tập không hợp lệ.', 502);
      }
      const responseHeaders = new Headers({
        'Cache-Control': 'no-store',
        'Content-Security-Policy': "default-src 'none'; sandbox",
        'X-Content-Type-Options': 'nosniff',
      });
      const forwarded = ['content-type', 'x-correlation-id', 'retry-after'];
      if (operation.mode === 'binary') forwarded.push('content-disposition', 'content-length', 'x-content-type-options');
      for (const name of forwarded) {
        const value = upstream.headers.get(name);
        if (value) responseHeaders.set(name, value);
      }
      return new Response(upstream.body, { status: upstream.status, headers: responseHeaders });
    } catch {
      return failure('UPSTREAM_UNAVAILABLE', 'Dịch vụ học tập đang tạm thời gián đoạn.', 503);
    }
  };
}

export function createAiProxy(
  getOrigin: () => string | undefined,
  fetcher: typeof fetch = fetch,
  getWebOrigin: OriginResolver = () => undefined,
  iamTokens: CloudRunIamTokenProvider = cloudRunIamTokenProvider,
  gatewayBff = false,
  getUpstreamOrigin?: () => string | undefined,
) {
  return async function proxy(request: Request, parts: string[]) {
    const match = findAiOperation(request.method, parts);
    if (!match) return failure('NOT_FOUND', 'Không tìm thấy nội dung.', 404);
    const [id, operation] = match;
    const { method, mode } = operation;

    let target: URL;
    try {
      const configured = getOrigin();
      if (!configured || !/^https?:\/\/[^/?#\\\s@]+\/?$/i.test(configured)) throw new Error('Invalid AI origin');
      const apiPrefix = gatewayBff ? '/api/ai/v1/' : '/api/v1/';
      target = new URL(apiPrefix + parts.map(encodeURIComponent).join('/'), serviceOrigin(configured));
      if (method !== 'GET') {
        const webOrigin = serviceOrigin(getWebOrigin(request)).origin;
        const originMatches = request.headers.get('Origin') === webOrigin;
        const browserSameOrigin = request.headers.get('Sec-Fetch-Site') === 'same-origin';
        if (!originMatches && !browserSameOrigin) {
          return failure('FORBIDDEN', 'Yêu cầu không hợp lệ.', 403);
        }
      }
    } catch {
      return failure('CONFIGURATION_ERROR', 'Dịch vụ AI chưa sẵn sàng.', 503);
    }

    const incoming = new URL(request.url);
    for (const key of operation.query) {
      const value = incoming.searchParams.get(key);
      if (value !== null) target.searchParams.set(key, value);
    }
    const headers = new Headers({ Accept: 'application/json' });
    const forwardedHeaders = ['authorization', 'content-type', 'x-correlation-id', 'accept'];
    if (gatewayBff) forwardedHeaders.push('origin');
    for (const name of forwardedHeaders) {
      const value = request.headers.get(name);
      if (value) headers.set(name, value);
    }
    if (gatewayBff && getUpstreamOrigin && method !== 'GET') {
      try { headers.set('Origin', serviceOrigin(getUpstreamOrigin()).origin); }
      catch { return failure('CONFIGURATION_ERROR', 'Dịch vụ AI chưa sẵn sàng.', 503); }
    }
    if (mode === 'sse') headers.set('Accept', 'text/event-stream');

    try {
      const iamAuthorization = await iamTokens.authorizationHeader(target.origin);
      if (iamAuthorization) headers.set('X-Serverless-Authorization', iamAuthorization);
      const extendedAiTimeout =
        id === 'proposeQuiz' ||
        id === 'regenerateQuizItem' ||
        id === 'exportQuizBatch' ||
        id === 'preflightQuiz' ||
        id === 'exportExamPaper';
      const timeout = mode === 'sse' ? aiStreamTimeoutMs
        : id === 'regenerateQuizCell' ? aiCellRegenerateTimeoutMs
          : extendedAiTimeout ? aiProposalTimeoutMs : 15_000;
      const upstream = await fetcher(target, {
        method, headers, body: method === 'GET' || method === 'DELETE' ? undefined : await request.arrayBuffer(),
        cache: 'no-store', redirect: 'manual',
        signal: AbortSignal.any([request.signal, AbortSignal.timeout(timeout)]),
      });
      if (upstream.status >= 300 && upstream.status < 400) {
        void upstream.body?.cancel().catch(() => undefined);
        return failure('UPSTREAM_ERROR', 'Phản hồi dịch vụ AI không hợp lệ.', 502);
      }
      const responseHeaders = new Headers({
        'Cache-Control': 'no-store',
        'Content-Security-Policy': "default-src 'none'; sandbox",
        'X-Content-Type-Options': 'nosniff',
      });
      for (const name of ['content-type', 'x-correlation-id', 'retry-after']) {
        const value = upstream.headers.get(name);
        if (value) responseHeaders.set(name, value);
      }
      if (mode === 'sse' && upstream.ok) responseHeaders.set('X-Accel-Buffering', 'no');
      return new Response(upstream.body, { status: upstream.status, headers: responseHeaders });
    } catch {
      return failure('UPSTREAM_UNAVAILABLE', 'Dịch vụ AI đang tạm thời gián đoạn.', 503);
    }
  };
}
