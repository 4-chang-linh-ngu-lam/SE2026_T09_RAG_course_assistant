export function resolveWebOrigin(
  request: Request,
  environment: Record<string, string | undefined> = process.env,
): string | undefined {
  const originHeader = request.headers.get('origin');
  if (originHeader && request.headers.get('sec-fetch-site') === 'same-origin') {
    try {
      const origin = new URL(originHeader);
      if (origin.protocol === 'https:' && origin.hostname.endsWith('.vercel.app') && origin.origin === originHeader) {
        return origin.origin;
      }
    } catch {
      // Use the configured public origin when the browser origin is malformed.
    }
  }
  return environment.WEB_ORIGIN;
}
