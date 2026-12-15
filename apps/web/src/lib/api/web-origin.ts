export function resolveWebOrigin(
  request: Request,
  environment: Record<string, string | undefined> = process.env,
): string | undefined {
  const originHeader = request.headers.get('origin');
  if (originHeader) {
    try {
      const origin = new URL(originHeader);
      const forwardedHost = request.headers.get('x-forwarded-host')?.split(',')[0]?.trim();
      const requestHost = request.headers.get('host')?.split(',')[0]?.trim();
      if (
        origin.protocol === 'https:' &&
        origin.hostname.endsWith('.vercel.app') &&
        [forwardedHost, requestHost].some(host => host === origin.host)
      ) {
        return origin.origin;
      }
    } catch {
      // Use the configured public origin when proxy headers are malformed.
    }
  }

  try {
    const requestUrl = new URL(request.url);
    if (
      requestUrl.protocol === 'https:' &&
      requestUrl.hostname.endsWith('.vercel.app') &&
      (!originHeader || originHeader === requestUrl.origin)
    ) {
      return requestUrl.origin;
    }
  } catch {
    return undefined;
  }
  return environment.WEB_ORIGIN;
}
