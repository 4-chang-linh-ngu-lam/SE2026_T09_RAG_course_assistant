import type { QuestionBlock } from './domain';

const isText = (value: unknown): value is string => typeof value === 'string';

/**
 * Lenient reading of ``item.blocks`` from an AI draft (raw JSON the review screen
 * shows as is): malformed entries are dropped instead of failing the whole list.
 */
export function asQuestionBlocks(value: unknown): QuestionBlock[] {
  if (!Array.isArray(value)) return [];
  const blocks: QuestionBlock[] = [];
  for (const entry of value) {
    if (!entry || typeof entry !== 'object') continue;
    const row = entry as Record<string, unknown>;
    const caption = isText(row.caption) ? row.caption : '';
    if (row.kind === 'table' && Array.isArray(row.headers) && Array.isArray(row.rows)) {
      const headers = row.headers.filter(isText);
      const rows = row.rows
        .filter((cells): cells is unknown[] => Array.isArray(cells))
        .map(cells => cells.map(cell => (isText(cell) ? cell : '')));
      if (headers.length) blocks.push({ kind: 'table', caption, headers, rows });
    } else if (row.kind === 'note' && isText(row.text)) {
      blocks.push({ kind: 'note', caption, text: row.text });
    } else if (row.kind === 'image' && isText(row.document_id) && isText(row.document_version_id) && isText(row.block_id)) {
      const page = typeof row.page === 'number' && Number.isInteger(row.page) && row.page >= 1 ? row.page : undefined;
      blocks.push({
        kind: 'image', caption, documentId: row.document_id, documentVersionId: row.document_version_id,
        blockId: row.block_id, ...(page ? { page } : {}),
      });
    }
  }
  return blocks;
}
