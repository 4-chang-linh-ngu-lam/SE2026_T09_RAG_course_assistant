import { createLearningProxy } from '@/lib/api/proxy';

export const dynamic = 'force-dynamic';
export const runtime = 'nodejs';

const gatewayUrl = process.env.CLOUD_RUN_GATEWAY_URL;
const proxy = createLearningProxy(
  () => gatewayUrl || process.env.LEARNING_API_URL,
  fetch,
  () => process.env.WEB_ORIGIN,
  undefined,
  Boolean(gatewayUrl),
);

async function handler(request: Request, context: { params: Promise<{ path: string[] }> }) {
  return proxy(request, (await context.params).path);
}

export { handler as GET, handler as POST, handler as PUT };
