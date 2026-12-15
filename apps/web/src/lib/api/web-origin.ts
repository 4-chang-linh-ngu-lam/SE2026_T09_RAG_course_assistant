export function resolveWebOrigin(
  request: Request,
  environment: Record<string, string | undefined> = process.env,
): string | undefined {
  if (environment.VERCEL_ENV === 'preview') {
    const host = environment.VERCEL_URL;
    if (host && !/[/?#@\\\s]/.test(host)) {
      try {
        const origin = new URL(`https://${host}`);
        if (origin.hostname.endsWith('.vercel.app') && origin.origin === `https://${host}`) return origin.origin;
      } catch {
        // Fall through to the browser's same-origin metadata.
      }
    }
  }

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
