import { createAiProxy } from '@/lib/api/proxy';
import { resolveWebOrigin } from '@/lib/api/web-origin';

export const dynamic = 'force-dynamic';
export const runtime = 'nodejs';

const gatewayUrl = process.env.CLOUD_RUN_GATEWAY_URL;
const proxy = createAiProxy(
  () => gatewayUrl || process.env.AI_API_URL,
  fetch,
  request => request ? resolveWebOrigin(request) : undefined,
  undefined,
  Boolean(gatewayUrl),
  () => process.env.WEB_ORIGIN,
);

async function handler(request: Request, context: { params: Promise<{ path: string[] }> }) {
  return proxy(request, (await context.params).path);
}

export { handler as GET, handler as POST, handler as PUT, handler as DELETE };
