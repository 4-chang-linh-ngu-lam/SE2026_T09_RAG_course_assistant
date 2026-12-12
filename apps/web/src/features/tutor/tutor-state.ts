import type { CitationItem, TutorConversation, TutorMessage } from '@/lib/domain';

export type GroupedCitation = {
  key: string;
  primary: CitationItem;
  items: CitationItem[];
  quotes: string[];
  count: number;
};

export function isPreviewableCitation(citation: CitationItem): boolean {
  return (
    citation.isAccessible &&
    Boolean(citation.documentId) &&
    Boolean(citation.sourceVersionId) &&
    citation.readerHref !== '#' &&
    /\/documents\/[^/?#]+/.test(citation.readerHref)
  );
}

export function groupMessageCitations(citations: readonly CitationItem[] | undefined): GroupedCitation[] {
  if (!citations?.length) return [];
  const groups: GroupedCitation[] = [];
  const byKey = new Map<string, GroupedCitation>();

  for (const cite of citations) {
    const key = JSON.stringify([
      cite.isAccessible,
      cite.documentId || cite.documentTitle,
      cite.sourceVersionId ?? null,
      cite.locator,
    ]);
    const quote = cite.excerpt.trim();
    const existing = byKey.get(key);
    if (existing) {
      existing.items.push(cite);
      existing.count += 1;
      if (quote && !existing.quotes.includes(quote)) {
        existing.quotes.push(quote);
      }
      if (!existing.primary.version && cite.version) {
        existing.primary = { ...existing.primary, version: cite.version };
      }
      if (!existing.primary.pageNumber && cite.pageNumber) {
        existing.primary = { ...existing.primary, pageNumber: cite.pageNumber };
      }
      continue;
    }

    const group: GroupedCitation = {
      key,
      primary: cite,
      items: [cite],
      quotes: quote ? [quote] : [],
      count: 1,
    };
    byKey.set(key, group);
    groups.push(group);
  }

  return groups;
}

export function buildCitationReaderHref(
  baseHref: string,
  options: { pageNumber?: number; quote?: string; version?: number },
): string {
  if (!baseHref || baseHref === '#') return '#';
  const [rawPath, rawSearch = ''] = baseHref.split('?');
  const query = new URLSearchParams(rawSearch);
  if (options.pageNumber !== undefined && Number.isInteger(options.pageNumber) && options.pageNumber > 0) {
    query.set('page', String(options.pageNumber));
  }
  if (options.version !== undefined && Number.isInteger(options.version) && options.version > 0) {
    query.set('version', String(options.version));
  }
  if (options.quote?.trim()) {
    query.set('quote', options.quote.trim().slice(0, 140));
  }
  const qs = query.toString();
  return qs ? `${rawPath}?${qs}` : rawPath;
}

const DEFAULT_CONVERSATION_TITLE = 'Hướng dẫn từng bước';
const MAX_TITLE_CHARS = 56;
const MAX_PREVIEW_CHARS = 120;

export function collapseWhitespace(value: string): string {
  return value.replace(/\s+/g, ' ').trim();
}

export function makeConversationTitle(text: string): string {
  const clean = collapseWhitespace(text);
  if (!clean) return DEFAULT_CONVERSATION_TITLE;
  const chars = [...clean];
  if (chars.length <= MAX_TITLE_CHARS) return clean;
  const slice = chars.slice(0, MAX_TITLE_CHARS + 1).join('');
  const lastSpace = slice.lastIndexOf(' ');
  const cutoff = lastSpace >= Math.floor(MAX_TITLE_CHARS * 0.55) ? lastSpace : MAX_TITLE_CHARS;
  return `${chars.slice(0, cutoff).join('').trim()}…`;
}

export function formatConversationPreview(text: string): string {
  const clean = collapseWhitespace(text);
  if (!clean) return '';
  const chars = [...clean];
  if (chars.length <= MAX_PREVIEW_CHARS) return clean;
  return `${chars.slice(0, MAX_PREVIEW_CHARS - 1).join('').trim()}…`;
}

export function mergeServerConversations(
  previous: TutorConversation[],
  incoming: TutorConversation[],
  loadedIds: ReadonlySet<string>,
  activeStreamConvId: string | null,
): TutorConversation[] {
  const prevById = new Map(previous.map(conv => [conv.id, conv]));
  const incomingIds = new Set<string>();

  const merged = incoming.map(serverConv => {
    incomingIds.add(serverConv.id);
    const prev = prevById.get(serverConv.id);
    const serverHasMessages = serverConv.messages.length > 0;
    const keepPrevMessages = !serverHasMessages && prev && (loadedIds.has(serverConv.id) || prev.messages.length > 0);
    const messages = keepPrevMessages ? prev.messages : serverConv.messages;
    const rawPreview = serverConv.preview.trim() || prev?.preview || messages.at(-1)?.content || '';
    return {
      ...serverConv,
      preview: formatConversationPreview(rawPreview),
      messages,
    };
  });

  if (activeStreamConvId && !incomingIds.has(activeStreamConvId)) {
    const inFlight = prevById.get(activeStreamConvId);
    if (inFlight) return [inFlight, ...merged];
  }

  return merged;
}

export function applyCompletedTurn(
  conversations: TutorConversation[],
  options: {
    conversationId: string;
    userMessage?: TutorMessage | null;
    assistantMessage: TutorMessage;
  },
): TutorConversation[] {
  const { conversationId, userMessage, assistantMessage } = options;
  const preview = formatConversationPreview(assistantMessage.content || userMessage?.content || '');
  const updatedAt = assistantMessage.timestamp || userMessage?.timestamp || new Date().toISOString();

  let updatedTarget: TutorConversation | null = null;
  const rest: TutorConversation[] = [];

  for (const conv of conversations) {
    if (conv.id !== conversationId) {
      rest.push(conv);
      continue;
    }
    const nextMessages = [...conv.messages];
    if (userMessage) {
      const normalizedUser: TutorMessage = { ...userMessage, conversationId };
      const existingIdx = nextMessages.findIndex(m => m.id === normalizedUser.id);
      if (existingIdx >= 0) nextMessages[existingIdx] = normalizedUser;
      else nextMessages.push(normalizedUser);
    }
    const existingAssistantIdx = nextMessages.findIndex(m => m.id === assistantMessage.id);
    if (existingAssistantIdx >= 0) nextMessages[existingAssistantIdx] = assistantMessage;
    else nextMessages.push(assistantMessage);

    updatedTarget = {
      ...conv,
      updatedAt,
      preview,
      messages: nextMessages,
    };
  }

  if (!updatedTarget) return conversations;
  return [updatedTarget, ...rest];
}

export function replaceConversationMessages(
  conversations: TutorConversation[],
  conversationId: string,
  messages: TutorMessage[],
): TutorConversation[] {
  return conversations.map(conv => {
    if (conv.id !== conversationId) return conv;
    const last = messages.at(-1);
    return {
      ...conv,
      messages,
      ...(last ? { preview: formatConversationPreview(last.content) } : {}),
    };
  });
}
