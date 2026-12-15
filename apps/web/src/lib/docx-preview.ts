/**
 * Minimal, dependency-free browser & Node DOCX text extractor.
 * Parses ZIP central directory (methods 0=stored, 8=deflate-raw via Web DecompressionStream)
 * and extracts readable paragraph text from word/document.xml without any HTML injection.
 */

const EOCD_SIG = 0x06054b50;
const CD_SIG = 0x02014b50;
const LFH_SIG = 0x04034b50;

function readUint16(view: DataView, offset: number): number {
  return view.getUint16(offset, true);
}

function readUint32(view: DataView, offset: number): number {
  return view.getUint32(offset, true);
}

async function inflateRaw(bytes: Uint8Array): Promise<Uint8Array> {
  if (typeof DecompressionStream === 'undefined') {
    throw new Error('Trình duyệt không hỗ trợ giải nén DOCX trực tiếp.');
  }
  const stream = new DecompressionStream('deflate-raw');
  const writer = stream.writable.getWriter();
  const copy = new Uint8Array(bytes.byteLength);
  copy.set(bytes);
  await writer.write(copy);
  await writer.close();
  const reader = stream.readable.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    chunks.push(value);
    total += value.byteLength;
  }
  const out = new Uint8Array(total);
  let pos = 0;
  for (const chunk of chunks) {
    out.set(chunk, pos);
    pos += chunk.byteLength;
  }
  return out;
}

async function readZipEntry(buffer: ArrayBuffer, targetName: string): Promise<Uint8Array | null> {
  const bytes = new Uint8Array(buffer);
  const view = new DataView(buffer);
  const minOffset = Math.max(0, bytes.length - 65557);
  let eocd = -1;
  for (let i = bytes.length - 22; i >= minOffset; i--) {
    if (readUint32(view, i) === EOCD_SIG) {
      eocd = i;
      break;
    }
  }
  if (eocd < 0) return null;

  const cdCount = readUint16(view, eocd + 10);
  let offset = readUint32(view, eocd + 16);
  const decoder = new TextDecoder('utf-8');

  for (let i = 0; i < cdCount && offset + 46 <= bytes.length; i++) {
    if (readUint32(view, offset) !== CD_SIG) break;
    const method = readUint16(view, offset + 10);
    const compressedSize = readUint32(view, offset + 20);
    const nameLen = readUint16(view, offset + 28);
    const extraLen = readUint16(view, offset + 30);
    const commentLen = readUint16(view, offset + 32);
    const localOffset = readUint32(view, offset + 42);
    const name = decoder.decode(bytes.subarray(offset + 46, offset + 46 + nameLen));
    offset += 46 + nameLen + extraLen + commentLen;

    if (name !== targetName) continue;
    if (localOffset + 30 > bytes.length || readUint32(view, localOffset) !== LFH_SIG) return null;
    const localNameLen = readUint16(view, localOffset + 26);
    const localExtraLen = readUint16(view, localOffset + 28);
    const dataStart = localOffset + 30 + localNameLen + localExtraLen;
    const slice = bytes.subarray(dataStart, dataStart + compressedSize);
    if (method === 0) return slice;
    if (method === 8) return inflateRaw(slice);
    return null;
  }
  return null;
}

function decodeXmlEntities(text: string): string {
  return text
    .replace(/&amp;/g, '&')
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>')
    .replace(/&quot;/g, '"')
    .replace(/&apos;/g, "'")
    .replace(/&#x([0-9a-fA-F]+);/g, (_, hex: string) => String.fromCodePoint(parseInt(hex, 16)))
    .replace(/&#(\d+);/g, (_, dec: string) => String.fromCodePoint(parseInt(dec, 10)));
}

export function parseDocumentXmlParagraphs(xml: string): string[] {
  const paragraphs: string[] = [];
  const paraRe = /<w:p(?:\s[^>]*)?>([\s\S]*?)<\/w:p>/g;
  let match: RegExpExecArray | null;
  while ((match = paraRe.exec(xml)) !== null) {
    const inner = match[1];
    const parts: string[] = [];
    const tokenRe = /<w:t(?:\s[^>]*)?>([\s\S]*?)<\/w:t>|<w:tab(?:\s[^>]*)?\/>|<w:br(?:\s[^>]*)?\/>/g;
    let tok: RegExpExecArray | null;
    while ((tok = tokenRe.exec(inner)) !== null) {
      if (tok[1] !== undefined) {
        parts.push(decodeXmlEntities(tok[1]));
      } else if (tok[0].startsWith('<w:tab')) {
        parts.push('   ');
      } else {
        parts.push('\n');
      }
    }
    const line = parts.join('').replace(/[ \t]+\n/g, '\n').replace(/\n[ \t]+/g, '\n').trim();
    if (line) paragraphs.push(line);
  }
  return paragraphs;
}

export async function extractDocxParagraphs(source: Blob | ArrayBuffer): Promise<string[]> {
  const buffer = source instanceof ArrayBuffer ? source : await source.arrayBuffer();
  const entry = await readZipEntry(buffer, 'word/document.xml');
  if (!entry) return [];
  const xml = new TextDecoder('utf-8').decode(entry);
  return parseDocumentXmlParagraphs(xml);
}
