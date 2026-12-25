import { decodeMutation } from '../api/decoders';
import { ApiError } from '../api/errors';
import type { HttpRequest } from '../api/http';
import { operationPath } from '../api/operations';
import { documentVersionState } from '../document-versions';
import type {
  BookmarkItem, ClassDocumentGrant, ClassSummary, DocumentCapabilityPolicy, DocumentFormat,
  DocumentItem, DocumentReaderModel, DocumentVersion, PersonalNoteItem, ProcessingStatus,
  RouteParams, WorkspaceData,
} from '../domain';
import type { ClassSourcePreview } from '../document-preview';
import type { LiveIdentitySession } from './live-identity';
import type { DataAdapter } from './port';

type ClassReads = {
  list(signal?: AbortSignal): Promise<ClassSummary[]>;
  detail(classId: string, signal?: AbortSignal): Promise<ClassSummary>;
};

function invalid(): never {
  throw new ApiError('CONTRACT_MISMATCH', 'Dữ liệu tài liệu trả về chưa hợp lệ.', 502);
}

function record(value: unknown): Record<string, unknown> {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return invalid();
  return value as Record<string, unknown>;
}

function text(value: unknown): string {
  return typeof value === 'string' ? value : invalid();
}

function identifier(value: unknown): string {
  const id = text(value);
  return /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(id) ? id.toLowerCase() : invalid();
}

function timestamp(value: unknown): string {
  const date = text(value);
  return /^\d{4}-\d{2}-\d{2}T.+(?:Z|\+00:00)$/.test(date) && Number.isFinite(Date.parse(date)) ? date : invalid();
}

function integer(value: unknown, minimum = 1): number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= minimum ? value : invalid();
}

function bool(value: unknown): boolean {
  return typeof value === 'boolean' ? value : invalid();
}

function optional<T>(value: unknown, decode: (value: unknown) => T): T | undefined {
  return value == null ? undefined : decode(value);
}

function list<T>(value: unknown, decode: (item: unknown) => T): T[] {
  return Array.isArray(value) ? value.map(item => decode(item)) : invalid();
}

export function decodeDocumentFormat(value: unknown): DocumentFormat {
  switch (value) {
    case 'MARKDOWN': return 'MD';
    case 'PDF': case 'PPTX': case 'DOCX': case 'TXT': case 'UNKNOWN': return value;
    default: return invalid();
  }
}

export function decodeProcessingStatus(value: unknown): ProcessingStatus {
  switch (value) {
    case 'SUCCESS': return 'READY';
    case 'PENDING': case 'PROCESSING': case 'NEEDS_REVIEW': case 'FAILED': return value;
    default: return invalid();
  }
}

export function decodeDocumentPolicy(value: unknown): DocumentCapabilityPolicy {
  const dto = record(value);
  if (dto.allowed_formats !== undefined) list(dto.allowed_formats, decodeDocumentFormat);
  return {
    maxSizeBytes: integer(dto.max_size_bytes),
    maxPages: integer(dto.max_pages),
    allowedExtensions: list(dto.allowed_extensions, text),
    allowedMimeTypes: list(dto.allowed_mime_types, text),
  };
}

const DEFAULT_DOCUMENT_POLICY: DocumentCapabilityPolicy = {
  maxSizeBytes: 50_000_000,
  maxPages: 300,
  allowedExtensions: ['.pdf', '.pptx', '.docx', '.txt', '.md', '.markdown'],
  allowedMimeTypes: [
    'application/pdf',
    'application/vnd.openxmlformats-officedocument.presentationml.presentation',
    'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    'text/plain',
    'text/markdown',
  ],
};

async function loadDocumentPolicy(
  request: HttpRequest,
  signal?: AbortSignal,
): Promise<DocumentCapabilityPolicy> {
  try {
    return decodeDocumentPolicy(await request('documentPolicy', { signal }));
  } catch (error) {
    if (error instanceof ApiError && (error.status === 404 || error.status === 422)) {
      return DEFAULT_DOCUMENT_POLICY;
    }
    throw error;
  }
}

export function decodeDocumentVersion(value: unknown): DocumentVersion {
  const dto = record(value);
  const size = integer(dto.file_size_bytes);
  return {
    id: identifier(dto.id),
    versionNumber: integer(dto.version_number),
    filename: text(dto.original_filename),
    fileSizeFormatted: size < 1024 * 1024 ? `${(size / 1024).toFixed(1)} KB` : `${(size / (1024 * 1024)).toFixed(1)} MB`,
    uploadedAt: timestamp(dto.created_at),
    status: decodeProcessingStatus(dto.processing_status),
    errorMessage: optional(dto.error_message, text),
    isServing: bool(dto.is_serving),
    isSuperseded: bool(dto.is_superseded),
    reviewSummary: optional(dto.review_summary, value => {
      const summary = record(value);
      return {
        reviewItemCount: integer(summary.review_item_count, 0),
        flagCodes: list(summary.flag_codes, text),
        flaggedPages: list(summary.flagged_pages, integer),
      };
    }),
  };
}

function documentMetadata(dto: Record<string, unknown>, id: unknown) {
  const pageCount = optional(dto.page_count, value => integer(value, 0));
  return {
    id: identifier(id),
    title: text(dto.title),
    description: optional(dto.description, text),
    format: decodeDocumentFormat(dto.format),
    ownerId: identifier(dto.owner_user_id),
    ownerName: optional(dto.owner_display_name, text) ?? 'Giáo viên',
    createdAt: timestamp(dto.created_at),
    updatedAt: timestamp(dto.updated_at),
    pageCount,
    locatorCountLabel: pageCount ? `${pageCount} ${dto.format === 'PPTX' ? 'slide' : 'trang'}` : undefined,
    isBookmarked: optional(dto.is_bookmarked, bool),
  };
}

export function decodeDocumentItem(value: unknown): DocumentItem {
  const dto = record(value);
  return {
    ...documentMetadata(dto, dto.id),
    currentVersion: integer(dto.current_version ?? dto.latest_version_number),
    processingStatus: decodeProcessingStatus(dto.processing_status),
    processingError: optional(dto.error_message, text),
    sharedClassCount: optional(dto.active_grant_count, value => integer(value, 0)),
  };
}

function decodeClassDocument(value: unknown): DocumentItem {
  const dto = record(value);
  return {
    ...documentMetadata(dto, dto.document_id ?? dto.id),
    currentVersion: integer(dto.serving_version ?? dto.serving_version_number),
    processingStatus: 'READY',
  };
}

export function decodeClassDocumentGrant(value: unknown, classes?: ReadonlyMap<string, ClassSummary>): ClassDocumentGrant {
  const dto = record(value);
  const classId = identifier(dto.class_id);
  const klass = classes?.get(classId);
  return {
    classId,
    className: klass?.name ?? optional(dto.class_name, text) ?? 'Lớp học',
    classCode: klass?.code || optional(dto.class_code, text) || '',
    classStatus: klass?.status,
    isShared: bool(dto.is_active),
    grantedAt: optional(dto.granted_at, timestamp),
    servingVersion: integer(dto.serving_version ?? dto.serving_version_number),
    canRevoke: klass?.status === 'ACTIVE' && klass.teachingRole !== undefined,
  };
}

function decodeDocumentDetail(value: unknown, classes?: ReadonlyMap<string, ClassSummary>) {
  const dto = record(value);
  return {
    document: { ...decodeDocumentItem(dto.document), canManageSource: true },
    versions: list(dto.versions, decodeDocumentVersion),
    grants: list(dto.grants, grant => decodeClassDocumentGrant(grant, classes)),
  };
}

function personalSource(dto: Record<string, unknown>, klass?: ClassSummary) {
  const classId = identifier(dto.class_id);
  if (klass && klass.id.toLowerCase() !== classId) return invalid();
  return {
    id: identifier(dto.id),
    userId: optional(dto.user_id, identifier),
    documentId: identifier(dto.document_id),
    documentTitle: text(dto.document_title),
    documentFormat: decodeDocumentFormat(dto.document_format),
    version: optional(dto.version_number, integer),
    classId,
    className: klass?.name ?? optional(dto.class_name, text) ?? 'Lớp học',
    classStatus: klass?.status,
    pageNumber: optional(dto.page_number, integer),
    isSourceAccessible: bool(dto.is_source_accessible),
  };
}

export function decodePersonalNote(value: unknown, klass?: ClassSummary, readerAccessible = true): PersonalNoteItem {
  const dto = record(value);
  const source = personalSource(dto, klass);
  const isSourceAccessible = source.isSourceAccessible && readerAccessible;
  const sourceQuote = optional(dto.source_quote, text);
  return {
    ...source,
    isSourceAccessible,
    locator: text(dto.locator),
    sourceQuote: isSourceAccessible ? sourceQuote : undefined,
    noteText: text(dto.note_text),
    updatedAt: timestamp(dto.updated_at),
  };
}

export function decodeBookmark(value: unknown, klass?: ClassSummary): BookmarkItem {
  const dto = record(value);
  return {
    ...personalSource(dto, klass),
    locator: optional(dto.locator, text) ?? 'Tài liệu',
    createdAt: timestamp(dto.created_at),
  };
}

export function decodeDocumentReader(value: unknown): DocumentReaderModel {
  const dto = record(value);
  const accessible = bool(dto.is_source_accessible);
  const notes = list(dto.notes, note => decodePersonalNote(note, undefined, accessible));
  const document = decodeDocumentItem(dto.document);
  const servingVersion = optional(dto.serving_version, integer);
  const viewingVersion = optional(dto.viewing_version, integer);
  const outline = list(dto.outline, value => {
    const item = record(value);
    return { id: text(item.id), label: text(item.label), pageNumber: integer(item.page_number) };
  });
  const pages = list(dto.pages, value => {
    const page = record(value);
    return {
      pageNumber: integer(page.page_number),
      title: text(page.title),
      paragraphs: list(page.paragraphs, text),
      formulas: optional(page.formulas, formulas => list(formulas, text)),
    };
  });
  const totalPages = optional(dto.total_pages, value => integer(value, 0));
  if (accessible && (!servingVersion || !viewingVersion || (totalPages !== undefined && !totalPages))) return invalid();
  return {
    document: { ...document, isBookmarked: accessible && (optional(dto.is_bookmarked, bool) ?? document.isBookmarked) },
    isSourceAccessible: accessible,
    servingVersion: servingVersion ?? document.currentVersion,
    viewingVersion,
    revokedReason: optional(dto.revoked_reason, text),
    currentPage: 1,
    totalPages: accessible ? totalPages ?? pages.reduce((last, page) => Math.max(last, page.pageNumber), 0) : 0,
    pageContents: accessible ? pages : [],
    outline: accessible ? outline : [],
    notes,
  };
}

function decodeClassSourcePreview(value: unknown, classId: string, documentId: string, version?: number): ClassSourcePreview {
  const reader = decodeDocumentReader(value);
  if (!reader.isSourceAccessible) throw new ApiError('FORBIDDEN', 'Bạn hiện không có quyền đọc nguồn tài liệu này.', 403);
  if (reader.document.id !== documentId.toLowerCase() || (version !== undefined && reader.viewingVersion !== version)) return invalid();
  if (!reader.pageContents?.length) throw new ApiError('UNAVAILABLE', 'Nội dung đọc của phiên bản này chưa sẵn sàng.', 503);
  return {
    classId,
    documentId,
    version: reader.viewingVersion ?? reader.servingVersion,
    versionId: reader.document.activeVersionId,
    format: reader.document.format,
    title: reader.document.title,
    totalPages: reader.totalPages,
    pages: reader.pageContents,
  };
}

async function legacyPdfReader(
  request: HttpRequest,
  classId: string,
  documentId: string,
  version: number | undefined,
  requestedPage: number | undefined,
  loadNotes: (classId: string, signal?: AbortSignal) => Promise<PersonalNoteItem[]>,
  signal?: AbortSignal,
): Promise<DocumentReaderModel> {
  const targetId = documentId.toLowerCase();
  const safeNotes = async (): Promise<PersonalNoteItem[]> => {
    try {
      return await loadNotes(classId, signal);
    } catch (error) {
      if (error instanceof ApiError && [404, 503].includes(error.status)) return [];
      throw error;
    }
  };
  const [documents, notes] = await Promise.all([
    readPages(request, 'classDocuments', record, signal, { classId }),
    safeNotes(),
  ]);
  const rawMatch = documents.find(row => identifier(row.id) === targetId);
  const document = rawMatch ? await loadDocumentItem(request, rawMatch, signal, classId) : undefined;
  if (
    !document?.activeVersionId
    || document.format === 'UNKNOWN'
    || (version !== undefined && version !== document.currentVersion)
  ) {
    throw new ApiError('NOT_FOUND', 'Không tìm thấy phiên bản tài liệu đang được chia sẻ.', 404);
  }
  return {
    document,
    isSourceAccessible: true,
    servingVersion: document.currentVersion,
    viewingVersion: document.currentVersion,
    outline: [],
    currentPage: Math.max(requestedPage ?? 1, 1),
    totalPages: Math.max(document.pageCount ?? 1, 1),
    pageContents: [],
    notes: notes.filter(note => note.documentId === targetId),
  };
}

async function readPages<T>(
  request: HttpRequest,
  id: 'documents' | 'documentVersions' | 'documentGrants' | 'classDocuments' | 'myNotes' | 'myBookmarks',
  decode: (value: unknown) => T, signal?: AbortSignal, pathParams?: Record<string, string>,
  extraQuery: Record<string, string | number | undefined> = {},
): Promise<T[]> {
  const items: T[] = [];
  let cursor: string | undefined;
  for (let index = 0; index < 20; index++) {
    const dto = record(await request(id, { cursor, query: { ...extraQuery, limit: 100 }, signal, pathParams }));
    items.push(...list(dto.items, decode));
    if (dto.next_cursor === null) return items;
    const next = text(dto.next_cursor);
    if (!next || next === cursor) return invalid();
    cursor = next;
  }
  throw new ApiError('PAGE_LIMIT', 'Dữ liệu tài liệu có quá nhiều trang để tải an toàn.', 413);
}

function runtimeDocumentFormat(filename: unknown, mimeType: unknown): DocumentFormat {
  const name = typeof filename === 'string' ? filename.toLowerCase() : '';
  const mime = typeof mimeType === 'string' ? mimeType.toLowerCase() : '';
  if (name.endsWith('.pdf') || mime === 'application/pdf') return 'PDF';
  if (name.endsWith('.pptx') || mime === 'application/vnd.openxmlformats-officedocument.presentationml.presentation') return 'PPTX';
  if (name.endsWith('.docx') || mime === 'application/vnd.openxmlformats-officedocument.wordprocessingml.document') return 'DOCX';
  if (name.endsWith('.txt') || mime === 'text/plain') return 'TXT';
  if (name.endsWith('.md') || name.endsWith('.markdown') || mime === 'text/markdown') return 'MD';
  return invalid();
}

function runtimeIngestionStatus(value: unknown, fileStatus: unknown): ProcessingStatus {
  switch (value) {
    case 'SUCCEEDED': return 'READY';
    case 'PENDING': case 'PROCESSING': case 'FAILED': return value;
    case null: case undefined:
      return fileStatus === 'FAILED' ? 'FAILED' : 'PENDING';
    default: return invalid();
  }
}

function runtimeDocumentItem(
  value: unknown,
  versionRows: Record<string, unknown>[],
  classScoped = false,
): DocumentItem {
  const dto = record(value);
  const documentId = identifier(dto.id);
  const latest = dto.latest_version === null ? null : record(dto.latest_version);
  const selected = classScoped
    ? dto.active_rag_version === null ? null : record(dto.active_rag_version)
    : latest;
  const selectedId = selected === null ? undefined : identifier(selected.id);
  const version = selectedId ? versionRows.find(row => identifier(row.id) === selectedId) : undefined;
  const format = version
    ? runtimeDocumentFormat(version.original_filename, version.mime_type)
    : classScoped ? 'UNKNOWN' : invalid();
  return {
    id: documentId,
    title: text(dto.title),
    format,
    currentVersion: latest ? integer(latest.version_number) : 0,
    ...(classScoped && selectedId ? { activeVersionId: selectedId } : {}),
    processingStatus: runtimeIngestionStatus(dto.ingestion_status, version?.file_status ?? latest?.file_status),
    ownerId: identifier(dto.owner_id),
    ownerName: 'Giáo viên',
    createdAt: timestamp(dto.created_at),
    updatedAt: timestamp(dto.updated_at),
  };
}

async function loadDocumentItem(
  request: HttpRequest,
  value: unknown,
  signal?: AbortSignal,
  classId?: string,
): Promise<DocumentItem> {
  const dto = record(value);
  if (dto.owner_id === undefined) return classId ? decodeClassDocument(dto) : decodeDocumentItem(dto);
  const documentId = identifier(dto.id);
  if (classId) {
    const active = dto.active_rag_version === null ? null : record(dto.active_rag_version);
    if (active && ((typeof active.original_filename === 'string' && active.original_filename.length > 0) || (typeof active.mime_type === 'string' && active.mime_type.length > 0))) {
      return runtimeDocumentItem(dto, [active], true);
    }
    const versions = active
      ? [record(await request('documentVersion', {
          pathParams: { documentId, versionId: identifier(active.id) }, signal,
        }))]
      : [];
    return runtimeDocumentItem(dto, versions, true);
  }
  const versions = await readPages(request, 'documentVersions', record, signal, { documentId });
  return runtimeDocumentItem(dto, versions);
}

async function loadDocumentDetail(
  request: HttpRequest,
  documentId: string,
  signal?: AbortSignal,
  classes?: ReadonlyMap<string, ClassSummary>,
) {
  const dto = record(await request('documentDetail', { pathParams: { documentId }, signal }));
  if (dto.document !== undefined) return decodeDocumentDetail(dto, classes);
  const [versions, grants] = await Promise.all([
    readPages(request, 'documentVersions', record, signal, { documentId }),
    readPages(request, 'documentGrants', record, signal, { documentId }),
  ]);
  const document = runtimeDocumentItem(dto, versions);
  const latest = record(dto.latest_version);
  const servingVersion = dto.active_rag_version === null
    ? undefined
    : integer(record(dto.active_rag_version).version_number);
  const decodedVersions: DocumentVersion[] = versions.map(version => {
    const versionId = identifier(version.id);
    const number = integer(version.version_number);
    runtimeDocumentFormat(version.original_filename, version.mime_type);
    const size = integer(version.size_bytes, 0);
    const isServing = dto.active_rag_version !== null
      && identifier(record(dto.active_rag_version).id) === versionId;
    return {
      id: versionId,
      versionNumber: number,
      filename: optional(version.original_filename, text) ?? document.title,
      fileSizeFormatted: size < 1024 * 1024 ? `${(size / 1024).toFixed(1)} KB` : `${(size / (1024 * 1024)).toFixed(1)} MB`,
      uploadedAt: timestamp(version.created_at),
      status: isServing ? 'READY' : version.file_status === 'FAILED' ? 'FAILED' : 'PENDING',
      isServing,
      isSuperseded: number < integer(latest.version_number),
    };
  });
  const decodedGrants = grants.map(grant => {
    const classId = identifier(grant.classroom_id ?? grant.class_id);
    const klass = classes?.get(classId);
    return {
      grantId: identifier(grant.id),
      classId,
      className: klass?.name ?? optional(grant.class_name, text) ?? 'Lớp học',
      classCode: klass?.code ?? optional(grant.class_code, text) ?? '',
      classStatus: klass?.status,
      isShared: grant.revoked_at == null,
      grantedAt: optional(grant.granted_at, timestamp),
      servingVersion: servingVersion ?? document.currentVersion,
      canRevoke: klass?.status === 'ACTIVE' && klass.teachingRole !== undefined,
    } satisfies ClassDocumentGrant;
  });
  return { document: { ...document, canManageSource: true }, versions: decodedVersions, grants: decodedGrants };
}

function uploadBody(input: { name: string; file?: Blob }): FormData {
  if (!(input.file instanceof Blob) || !input.file.size) {
    throw new ApiError('VALIDATION_ERROR', 'Vui lòng chọn tệp tải lên có nội dung.', 422);
  }
  const body = new FormData();
  body.append('file', input.file, input.name);
  return body;
}

function downloadFilename(disposition: string | null): string | undefined {
  const encoded = disposition?.match(/(?:^|;)\s*filename\*=utf-8'[^']*'([^;]+)/i)?.[1];
  const plain = disposition?.match(/(?:^|;)\s*filename=(?:"([^"]*)"|([^;]*))/i);
  let filename = plain?.[1] ?? plain?.[2]?.trim();
  if (encoded) {
    try { filename = decodeURIComponent(encoded.trim()); } catch { /* Use the plain filename if present. */ }
  }
  return filename?.split(/[/\\]/).pop()?.replace(/[\u0000-\u001f\u007f]/g, '') || undefined;
}

function routeVersion(value: string | undefined): number | undefined {
  if (!value || !/^\d+$/.test(value)) return undefined;
  const version = Number(value);
  return Number.isSafeInteger(version) && version > 0 ? version : undefined;
}

export function createLiveDocument(session: LiveIdentitySession, classes: ClassReads) {
  const DOCS_TTL_MS = 45_000;
  const docsCache = new Map<string, { expiresAt: number; value: DocumentItem[] }>();
  const docsInflight = new Map<string, Promise<DocumentItem[]>>();
  const recentDocsCache = new Map<string, { expiresAt: number; value: DocumentItem[] }>();
  const recentDocsInflight = new Map<string, Promise<DocumentItem[]>>();

  function invalidateDocs(classId?: string) {
    if (!classId) {
      docsCache.clear();
      docsInflight.clear();
      recentDocsCache.clear();
      recentDocsInflight.clear();
      return;
    }
    const suffix = `:${classId}`;
    for (const key of docsCache.keys()) {
      if (key.endsWith(suffix)) docsCache.delete(key);
    }
    for (const key of docsInflight.keys()) {
      if (key.endsWith(suffix)) docsInflight.delete(key);
    }
    for (const key of recentDocsCache.keys()) {
      if (key.includes(`${suffix}:`)) recentDocsCache.delete(key);
    }
    for (const key of recentDocsInflight.keys()) {
      if (key.includes(`${suffix}:`)) recentDocsInflight.delete(key);
    }
  }

  const document: DataAdapter['document'] = {
    async listClassDocuments(classId, signal) {
      return listClassDocuments(classId, signal);
    },
    async uploadDocument(input) {
      const body = uploadBody(input);
      body.set('title', input.title);
      if (input.description !== undefined) body.set('description', input.description);
      return session.authenticated(async request => {
        const created = await request('createDocument', { body });
        const dto = record(created);
        if (dto.owner_id !== undefined) {
          try {
            return await loadDocumentItem(request, dto);
          } catch (error) {
            if (error instanceof ApiError) error.outcome = 'unknown';
            throw error;
          }
        }
        return decodeMutation(decodeDocumentItem, created);
      }, true);
    },
    async uploadVersion(documentId, input) {
      const body = uploadBody(input);
      return session.authenticated(async request => {
        const uploaded = await request('uploadDocumentVersion', { pathParams: { documentId }, body });
        const dto = record(uploaded);
        if (dto.file_status !== undefined) {
          try {
            const detail = await loadDocumentDetail(request, documentId);
            const versionId = identifier(dto.id);
            const version = detail.versions.find(item => item.id === versionId);
            if (!version) return invalid();
            return version;
          } catch (error) {
            if (error instanceof ApiError) error.outcome = 'unknown';
            throw error;
          }
        }
        return decodeMutation(decodeDocumentVersion, uploaded);
      }, true);
    },
    async acceptVersion(documentId, versionId) {
      return session.authenticated(async request => decodeMutation(
        decodeDocumentVersion, await request('acceptDocumentVersion', { pathParams: { documentId, versionId } }),
      ), true);
    },
    async retryProcessing(documentId, versionNumber, versionId) {
      return session.authenticated(async request => {
        if (!versionId) {
          const detail = await loadDocumentDetail(request, documentId);
          const { latest, ordered } = documentVersionState(detail.versions);
          const target = versionNumber === undefined ? latest : ordered.find(version => version.versionNumber === versionNumber);
          if (!target?.id) throw new ApiError('NOT_FOUND', 'Không tìm thấy phiên bản tài liệu.', 404);
          versionId = target.id;
        }
        decodeMutation(decodeDocumentVersion, await request('retryDocumentVersion', { pathParams: { documentId, versionId } }));
        try {
          return (await loadDocumentDetail(request, documentId)).document;
        } catch (error) {
          if (error instanceof ApiError) error.outcome = 'unknown';
          throw error;
        }
      }, true);
    },
    async shareDocument(documentId, classIds) {
      const targets = [...new Set(classIds)];
      if (!targets.length) throw new ApiError('VALIDATION_ERROR', 'Vui lòng chọn ít nhất một lớp để chia sẻ.', 422);
      operationPath('documentDetail', { documentId });
      operationPath('grantDocument', { documentId });
      await session.authenticated(async request => {
        const results = await Promise.allSettled(targets.map(async classId => {
          try {
            await request('grantDocument', { pathParams: { documentId }, body: { classroom_id: classId } });
          } catch (error) {
            if (!(error instanceof ApiError) || (error.status !== 404 && error.status !== 422)) throw error;
            operationPath('grantClassDocument', { classId });
            await request('grantClassDocument', { pathParams: { classId }, body: { document_id: documentId } });
          }
        }));
        const rejected = results.filter(result => result.status === 'rejected');
        const uncertain = rejected.find(({ reason }) => !(reason instanceof ApiError) || reason.outcome === 'unknown');
        const failure = uncertain ?? rejected[0];
        if (failure) throw failure.reason;
      }, true);
      targets.forEach(classId => invalidateDocs(classId));
    },
    async revokeShare(documentId, classId) {
      await session.authenticated(async request => {
        try {
          const grants = await readPages(request, 'documentGrants', record, undefined, { documentId });
          const grant = grants.find(item =>
            identifier(item.classroom_id ?? item.class_id) === classId.toLowerCase()
            && item.revoked_at == null
            && item.is_active !== false,
          );
          if (!grant) return;
          await request('deleteDocumentGrant', {
            pathParams: { documentId, grantId: identifier(grant.id) },
          });
        } catch (error) {
          if (!(error instanceof ApiError) || (error.status !== 404 && error.status !== 422)) throw error;
          await request('revokeClassDocument', { pathParams: { documentId, classId } });
        }
      }, true);
      invalidateDocs(classId);
    },
    async deleteDocument(documentId, options) {
      const query = options?.confirmMultiClass ? { confirm_multi_class: 'true' } : undefined;
      await session.authenticated(request => request('deleteDocument', { pathParams: { documentId }, query }), true);
      invalidateDocs();
    },
    async saveNote(input) {
      return session.authenticated(async request => {
        const response = input.id
          ? await request('updateNote', { pathParams: { noteId: input.id }, body: { note_text: input.noteText } })
          : await request('createClassNote', { pathParams: { classId: input.classId }, body: {
              document_id: input.documentId, version_number: input.version, locator: input.locator,
              page_number: input.pageNumber, note_text: input.noteText, source_quote: input.sourceQuote,
            } });
        return decodeMutation(decodePersonalNote, response);
      }, true);
    },
    async deleteNote(noteId) {
      await session.authenticated(request => request('deleteNote', { pathParams: { noteId } }), true);
    },
    async toggleBookmark(documentId, classId, locator, version, pageNumber) {
      return session.authenticated(async request => decodeMutation(value => {
        const dto = record(value);
        const bookmarked = bool(dto.bookmarked);
        if (bookmarked) decodeBookmark(dto.bookmark);
        else if (dto.bookmark !== null) return invalid();
        return { bookmarked };
      }, await request('toggleClassBookmark', {
        pathParams: { classId }, body: { document_id: documentId, version_number: version, locator, page_number: pageNumber },
      })), true);
    },
    async previewClassSource({ classId, documentId, version }) {
      return session.authenticated(async request => {
        try {
          return decodeClassSourcePreview(await request('classDocumentReader', {
            pathParams: { classId, documentId }, query: version !== undefined ? { version } : undefined,
          }), classId, documentId, version);
        } catch (error) {
          if (!(error instanceof ApiError && error.status === 404)) throw error;
          const rows = await readPages(request, 'classDocuments', record, undefined, { classId });
          const rawMatch = rows.find(row => identifier(row.id) === documentId.toLowerCase());
          const document = rawMatch ? await loadDocumentItem(request, rawMatch, undefined, classId) : undefined;
          if (!document?.activeVersionId || document.format === 'UNKNOWN' ||
              (version !== undefined && version !== document.currentVersion)) {
            throw error;
          }
          return {
            classId, documentId, version: document.currentVersion, versionId: document.activeVersionId,
            format: document.format, title: document.title, totalPages: Math.max(document.pageCount ?? 1, 1), pages: [],
          };
        }
      });
    },
    async loadClassFigure(classId, figure) {
      return session.authenticated(request => request('classDocumentFigure', {
        pathParams: { classId, documentId: figure.documentId, versionId: figure.documentVersionId, blockId: figure.blockId },
      }));
    },
    async downloadClassDocument(classId, documentId, version, versionId, original) {
      return session.authenticated(async request => {
        let filename: string | undefined;
        const blob = await request('classDocumentDownload', {
          pathParams: { classId, documentId }, query: { version, version_id: versionId, ...(original ? { original: '1' } : {}) },
          onResponse: response => { filename = downloadFilename(response.headers.get('content-disposition')); },
        });
        return { blob, filename };
      });
    },
  };

  function listClassDocuments(classId: string, _signal?: AbortSignal): Promise<DocumentItem[]> {
    const actorId = session.currentUser()?.id ?? 'anon';
    const key = `${actorId}:${classId}`;
    const hit = docsCache.get(key);
    if (hit && hit.expiresAt > Date.now()) return Promise.resolve(hit.value);
    const pending = docsInflight.get(key);
    if (pending) return pending;
    const promise = session.authenticated(async request => {
      const rows = await readPages(request, 'classDocuments', record, undefined, { classId });
      return Promise.all(rows.map(row => loadDocumentItem(request, row, undefined, classId)));
    }).then(items => {
      docsCache.set(key, { expiresAt: Date.now() + DOCS_TTL_MS, value: items });
      return items;
    }).finally(() => {
      if (docsInflight.get(key) === promise) docsInflight.delete(key);
    });
    docsInflight.set(key, promise);
    return promise;
  }

  function listRecentClassDocuments(classId: string, limit = 4, _signal?: AbortSignal): Promise<DocumentItem[]> {
    const actorId = session.currentUser()?.id ?? 'anon';
    const fullHit = docsCache.get(`${actorId}:${classId}`);
    if (fullHit && fullHit.expiresAt > Date.now()) {
      return Promise.resolve(
        [...fullHit.value].sort((a, b) => b.updatedAt.localeCompare(a.updatedAt)).slice(0, limit),
      );
    }
    const key = `${actorId}:${classId}:${limit}`;
    const hit = recentDocsCache.get(key);
    if (hit && hit.expiresAt > Date.now()) return Promise.resolve(hit.value);
    const pending = recentDocsInflight.get(key);
    if (pending) return pending;
    const promise = session.authenticated(async request => {
      const rows = await readPages(request, 'classDocuments', record, undefined, { classId });
      const topRows = [...rows]
        .sort((a, b) => String(b.updated_at ?? '').localeCompare(String(a.updated_at ?? '')))
        .slice(0, limit);
      return Promise.all(topRows.map(row => loadDocumentItem(request, row, undefined, classId)));
    }).then(items => {
      recentDocsCache.set(key, { expiresAt: Date.now() + DOCS_TTL_MS, value: items });
      return items;
    }).finally(() => {
      if (recentDocsInflight.get(key) === promise) recentDocsInflight.delete(key);
    });
    recentDocsInflight.set(key, promise);
    return promise;
  }

  async function listClassNotes(classId: string, signal?: AbortSignal): Promise<PersonalNoteItem[]> {
    const expectedClass = classId.toLowerCase();
    return session.authenticated(async request => {
      const notes = await readPages(request, 'myNotes', record, signal, undefined, { class_id: expectedClass });
      return notes
        .filter(note => identifier(note.class_id) === expectedClass)
        .map(note => decodePersonalNote(note));
    });
  }

  function loadWorkspace(routeId: string, params: RouteParams, signal?: AbortSignal): Promise<WorkspaceData> | undefined {
    const { classId, documentId } = params;
    switch (routeId) {
      case 't.library':
        return session.authenticated(async request => {
          const [capabilityPolicy, libraryDocuments] = await Promise.all([
            loadDocumentPolicy(request, signal),
            readPages(request, 'documents', record, signal).then(rows =>
              Promise.all(rows.map(row => loadDocumentItem(request, row, signal))),
            ),
          ]);
          return { kind: 'ready', capabilityPolicy, libraryDocuments };
        });
      case 't.libraryDocument':
        return session.authenticated(async request => {
          const [capabilityPolicy, classList] = await Promise.all([
            loadDocumentPolicy(request, signal),
            classes.list(signal),
          ]);
          const byId = new Map(classList.map(klass => [klass.id.toLowerCase(), klass]));
          const shareableClasses = classList.filter(klass => klass.status === 'ACTIVE' && klass.teachingRole !== undefined);
          const sourceDocumentDetail = await loadDocumentDetail(request, documentId, signal, byId);
          if (sourceDocumentDetail.document.id !== documentId.toLowerCase()) return invalid();
          return { kind: 'ready', capabilityPolicy, sourceDocumentDetail: { ...sourceDocumentDetail, shareableClasses } };
        });
      case 't.documents':
      case 's.documents':
        return session.authenticated(async request => {
          const [classSummary, rows] = await Promise.all([
            classes.detail(classId, signal),
            readPages(request, 'classDocuments', record, signal, { classId }),
          ]);
          const documents = await Promise.all(rows.map(row => loadDocumentItem(request, row, signal, classId)));
          if (classSummary.id.toLowerCase() !== classId.toLowerCase()) return invalid();
          const viewer = session.currentUser();
          const teacher = routeId === 't.documents' && viewer?.roles.includes('LECTURER') === true;
          const classDocuments = documents.map(item => ({
            ...item,
            canManageSource: teacher && viewer?.id.toLowerCase() === item.ownerId,
            canRevokeGrant: teacher && classSummary.status === 'ACTIVE' && classSummary.teachingRole !== undefined,
          }));
          return { kind: 'ready', classSummary, classDocuments };
        });
      case 's.reader':
        return session.authenticated(async request => {
          let readerModel: DocumentReaderModel;
          const requestedVersion = routeVersion(params.version);
          try {
            readerModel = decodeDocumentReader(await request('classDocumentReader', {
              pathParams: { classId, documentId }, query: { version: requestedVersion }, signal,
            }));
          } catch (error) {
            if (!(error instanceof ApiError && error.status === 404)) throw error;
            if (params.version !== undefined && requestedVersion === undefined) throw error;
            readerModel = await legacyPdfReader(
              request,
              classId,
              documentId,
              requestedVersion,
              routeVersion(params.page),
              listClassNotes,
              signal,
            );
          }
          const requestedDocument = documentId.toLowerCase(), requestedClass = classId.toLowerCase();
          if (readerModel.document.id !== requestedDocument || readerModel.notes.some(note => note.documentId !== requestedDocument || note.classId !== requestedClass)) return invalid();
          return { kind: 'ready', readerModel };
        });
      case 's.notes':
        return session.authenticated(async request => {
          const readOptional = async (id: 'myNotes' | 'myBookmarks') => {
            try {
              return await readPages(request, id, record, signal);
            } catch (error) {
              if (error instanceof ApiError && error.status === 404) return [];
              throw error;
            }
          };
          const [notes, bookmarks, classList] = await Promise.all([
            readOptional('myNotes'),
            readOptional('myBookmarks'),
            classes.list(signal),
          ]);
          const byId = new Map(classList.map(klass => [klass.id.toLowerCase(), klass]));
          return {
            kind: 'ready',
            studentNotes: notes.map(note => decodePersonalNote(note, byId.get(identifier(note.class_id)))),
            studentBookmarks: bookmarks.map(bookmark => decodeBookmark(bookmark, byId.get(identifier(bookmark.class_id)))),
          };
        });
      default:
        return undefined;
    }
  }

  return { document, loadWorkspace, listClassDocuments, listRecentClassDocuments, listClassNotes };
}

export type LiveDocumentContext = Pick<ReturnType<typeof createLiveDocument>, 'listClassDocuments' | 'listClassNotes'> & {
  listRecentClassDocuments?: ReturnType<typeof createLiveDocument>['listRecentClassDocuments'];
};
