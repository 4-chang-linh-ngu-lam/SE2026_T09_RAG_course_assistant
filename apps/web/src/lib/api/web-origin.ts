export function resolveWebOrigin(
  environment: Record<string, string | undefined> = process.env,
): string | undefined {
  if (environment.VERCEL_ENV === 'preview') {
    try {
      const host = environment.VERCEL_URL;
      if (!host || /[/?#@\\\s]/.test(host)) return undefined;
      const origin = new URL(`https://${host}`);
      if (origin.protocol !== 'https:' || origin.username || origin.password || origin.pathname !== '/' || origin.search || origin.hash) {
        return undefined;
      }
      return origin.origin;
    } catch {
      return undefined;
    }
  }
  return environment.WEB_ORIGIN;
}
