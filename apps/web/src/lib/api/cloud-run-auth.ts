type TokenEntry = { token?: string; expiresAt: number; pending?: Promise<string> };

const TOKEN_CACHE_MS = 240_000;
const TOKEN_MAX_LENGTH = 16_384;

export class CloudRunIamTokenProvider {
  private readonly tokens = new Map<string, TokenEntry>();

  constructor(
    private readonly enabled: boolean,
    private readonly fetcher: typeof fetch = fetch,
    private readonly now: () => number = Date.now,
    private readonly cacheMilliseconds = TOKEN_CACHE_MS,
  ) {}

  async authorizationHeader(serviceOrigin: string): Promise<string | undefined> {
    if (!this.enabled) return undefined;

    let audience: string;
    try {
      const parsed = new URL(serviceOrigin);
      if (
        parsed.protocol !== 'https:' ||
        !parsed.hostname.endsWith('.run.app') ||
        parsed.username ||
        parsed.password ||
        parsed.pathname !== '/' ||
        parsed.search ||
        parsed.hash
      ) throw new Error('Invalid Cloud Run audience');
      audience = parsed.origin;
    } catch {
      throw new Error('Cloud Run IAM requires an allow-listed HTTPS service origin');
    }

    const current = this.tokens.get(audience);
    if (current?.token && current.expiresAt > this.now()) {
      return `Bearer ${current.token}`;
    }

    let pending = current?.pending;
    if (!pending) {
      pending = this.fetchToken(audience);
      this.tokens.set(audience, { expiresAt: 0, pending });
    }

    try {
      const token = await pending;
      this.tokens.set(audience, {
        token,
        expiresAt: this.now() + this.cacheMilliseconds,
      });
      return `Bearer ${token}`;
    } catch {
      if (this.tokens.get(audience)?.pending === pending) this.tokens.delete(audience);
      throw new Error('Cloud Run IAM identity is unavailable');
    }
  }

  private async fetchToken(audience: string): Promise<string> {
    const metadataUrl = new URL(
      '/computeMetadata/v1/instance/service-accounts/default/identity',
      'http://metadata.google.internal',
    );
    metadataUrl.searchParams.set('audience', audience);
    metadataUrl.searchParams.set('format', 'full');
    const response = await this.fetcher(metadataUrl, {
      headers: { 'Metadata-Flavor': 'Google' },
      cache: 'no-store',
      redirect: 'error',
      signal: AbortSignal.timeout(2_000),
    });
    if (!response.ok) throw new Error('Metadata token request failed');
    const contentLength = Number(response.headers.get('content-length'));
    if (Number.isFinite(contentLength) && contentLength > TOKEN_MAX_LENGTH) {
      throw new Error('Metadata token response is too large');
    }
    const token = (await response.text()).trim();
    if (token.length > TOKEN_MAX_LENGTH || token.split('.').length !== 3) {
      throw new Error('Metadata token response is invalid');
    }
    return token;
  }
}

export const cloudRunIamTokenProvider = new CloudRunIamTokenProvider(
  process.env.CLOUD_RUN_IAM_AUTH_ENABLED === 'true',
);
