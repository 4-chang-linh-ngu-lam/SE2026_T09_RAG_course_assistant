import { createCoreProxy } from '@/lib/api/proxy';
import { resolveWebOrigin } from '@/lib/api/web-origin';
export const dynamic = 'force-dynamic';
export const runtime = 'nodejs';
const proxy = createCoreProxy({
  core: () => process.env.CORE_API_URL,
  document: () => process.env.DOCUMENT_API_URL,
}, fetch, request => request ? resolveWebOrigin(request) : undefined, undefined, process.env.DOCUMENT_API_CONTRACT === 'legacy' ? 'legacy' : 'current', () => process.env.WEB_ORIGIN);
async function handler(request: Request, context: { params: Promise<{ path: string[] }> }) { return proxy(request, (await context.params).path); }
export { handler as GET, handler as POST, handler as PATCH, handler as PUT, handler as DELETE };
