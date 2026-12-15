export function resolveWebOrigin(
  request: Request,
  environment: Record<string, string | undefined> = process.env,
): string | undefined {
  try {
    const requestUrl = new URL(request.url);
    if (requestUrl.protocol === 'https:' && requestUrl.hostname.endsWith('.vercel.app')) {
      return requestUrl.origin;
    }
  } catch {
    return undefined;
  }
  return environment.WEB_ORIGIN;
}
