import { createCoreProxy } from '@/lib/api/proxy';
export const dynamic = 'force-dynamic';
export const runtime = 'nodejs';
const proxy = createCoreProxy(() => process.env.CORE_API_URL, fetch, () => process.env.WEB_ORIGIN, service => ({
  document: process.env.DOCUMENT_API_URL,
  learning: process.env.LEARNING_API_URL,
  notification: process.env.NOTIFICATION_API_URL,
  ai: process.env.AI_API_URL,
})[service]);
async function handler(request: Request, context: { params: Promise<{ path: string[] }> }) { return proxy(request, (await context.params).path); }
export { handler as GET, handler as POST, handler as PATCH, handler as PUT, handler as DELETE };
