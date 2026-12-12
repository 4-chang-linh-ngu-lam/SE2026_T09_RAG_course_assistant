import { ApiError } from '../api/errors';
import type { HttpRequest } from '../api/http';
import type { ClassDocumentGrant, ClassSummary, DocumentCapabilityPolicy, DocumentFormat, DocumentItem, DocumentVersion, ProcessingStatus, RouteParams, WorkspaceData } from '../domain';
import type { DataAdapter } from './port';
import type { LiveIdentitySession } from './live-identity';

type Row = Record<string, unknown>;
const policy: DocumentCapabilityPolicy = {
  // Mirrors the public OpenAPI default; Document validates the actual configured limit and file bytes.
  maxSizeBytes: 50_000_000,
  allowedExtensions: ['.pdf', '.pptx', '.docx', '.txt', '.md', '.markdown'],
  allowedMimeTypes: ['application/pdf', 'application/vnd.openxmlformats-officedocument.presentationml.presentation', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', 'text/plain', 'text/markdown'],
};
const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

function invalid(): never { throw new ApiError('CONTRACT_MISMATCH', 'Dữ liệu tài liệu từ máy chủ chưa đúng hợp đồng.', 502); }
function row(value: unknown): Row { return typeof value === 'object' && value !== null && !Array.isArray(value) ? value as Row : invalid(); }
function text(value: unknown): string { return typeof value === 'string' ? value : invalid(); }
function maybeText(value: unknown): string | undefined { return value == null ? undefined : text(value); }
function date(value: unknown): string { const result = new Date(text(value)); return Number.isFinite(result.getTime()) ? result.toISOString() : invalid(); }
function positiveInt(value: unknown, fallback = 0): number { return value == null ? fallback : typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : invalid(); }
function page(value: unknown): { items: Row[]; next: string | null } {
  const source = row(value);
  if (!Array.isArray(source.items)) return invalid();
  return { items: source.items.map(row), next: maybeText(source.next_cursor) ?? null };
}
function extension(name?: string | null): string | undefined { return name?.split('.').pop()?.toUpperCase(); }
function formatOf(version: Row | null | undefined): DocumentFormat {
  const ext = extension(maybeText(version?.original_filename));
  if (ext === 'PDF' || ext === 'PPTX' || ext === 'DOCX' || ext === 'TXT') return ext;
  if (ext === 'MD' || ext === 'MARKDOWN') return 'MD';
  const mime = maybeText(version?.mime_type);
  if (mime === 'application/pdf') return 'PDF';
  if (mime === 'application/vnd.openxmlformats-officedocument.presentationml.presentation') return 'PPTX';
  if (mime === 'application/vnd.openxmlformats-officedocument.wordprocessingml.document') return 'DOCX';
  if (mime === 'text/plain') return 'TXT';
  if (mime === 'text/markdown') return 'MD';
  return invalid();
}
function processingStatus(doc: Row): ProcessingStatus {
  if (doc.rag_ready === true) return 'READY';
  if (doc.rag_ready !== false) return invalid();
  if (doc.ingestion_status === 'FAILED') return 'FAILED';
  if (doc.ingestion_status === 'PROCESSING') return 'PROCESSING';
  return 'PENDING';
}
function documentItem(value: unknown, actorId: string, actorName: string, grants?: ClassDocumentGrant[], metadata?: Row | null): DocumentItem {
  const source = row(value), latest = source.latest_version == null ? null : row(source.latest_version);
  const active = source.active_rag_version == null ? null : row(source.active_rag_version);
  const status = text(source.status);
  if (!['ACTIVE', 'DELETING', 'DELETED'].includes(status) || typeof source.rag_ready !== 'boolean') return invalid();
  if (status !== 'ACTIVE') throw new ApiError('CONFLICT', 'Tài liệu đang được đóng hoặc xóa nên hiện không khả dụng.', 409);
  return {
    id: text(source.id), title: text(source.title), format: formatOf(metadata), currentVersion: positiveInt(source.owner_id === actorId ? latest?.version_number : active?.version_number),
    processingStatus: processingStatus(source), ownerId: text(source.owner_id), ownerName: source.owner_id === actorId ? actorName : 'Giáo viên',
    createdAt: date(source.created_at), updatedAt: date(source.updated_at),
    ...(grants ? { sharedClassCount: grants.filter(grant => grant.isShared).length, sharedClasses: grants.filter(grant => grant.isShared).map(grant => ({ classId: grant.classId, className: grant.className, grantedAt: grant.grantedAt ?? '' })) } : {}),
    canManageSource: source.owner_id === actorId,
  };
}
async function mapDocumentRead(request: HttpRequest, value: unknown, actorId: string, actorName: string, signal?: AbortSignal): Promise<DocumentItem> {
  const source = row(value);
  const summary = source.owner_id === actorId ? source.latest_version : source.active_rag_version;
  if (summary == null) return invalid();
  const metadata = await request('documentVersionRead', { pathParams: { documentId: text(source.id), versionId: text(row(summary).id) }, signal });
  return documentItem(source, actorId, actorName, undefined, row(metadata));
}
function versionStatus(job: Row | undefined, serving: boolean): ProcessingStatus {
  if (serving) return 'READY';
  if (job?.status === 'FAILED') return 'FAILED';
  if (job?.status === 'PROCESSING') return 'PROCESSING';
  return 'PENDING';
}
function ingestionMessage(job: Row | undefined): string | undefined {
  if (job?.error_code === 'AI_IDEMPOTENCY_CONFLICT_REVIEW') return 'Chưa xác minh được trạng thái xử lý phía AI. Cần đối soát; không gửi lại yêu cầu lúc này.';
  if (job?.status === 'FAILED') return 'Xử lý tài liệu đã thất bại. Chỉ có thể thử lại sau khi trạng thái FAILED được xác nhận.';
  return undefined;
}
function formatBytes(value: unknown): string {
  const bytes = positiveInt(value);
  if (bytes < 1_000_000) return `${Math.max(1, Math.round(bytes / 1000))} KB`;
  return `${(bytes / 1_000_000).toFixed(1)} MB`;
}

export function createLiveDocument(session: LiveIdentitySession, loadCore: (routeId: string, params: RouteParams, signal?: AbortSignal) => Promise<WorkspaceData>): DataAdapter['document'] & { loadWorkspace(routeId: string, params: RouteParams, signal?: AbortSignal): Promise<WorkspaceData> } {
  async function actor() {
    const user = session.currentUser() ?? await session.identity.restore();
    if (!user) throw new ApiError('UNAUTHENTICATED', 'Phiên đăng nhập đã hết hạn.', 401);
    return user;
  }
  async function pages(request: HttpRequest, id: 'documentList' | 'documentVersions' | 'documentGrants' | 'documentJobs' | 'classroomDocuments', pathParams?: Record<string, string>, signal?: AbortSignal): Promise<Row[]> {
    const items: Row[] = [];
    let cursor: string | undefined;
    for (let index = 0; index < 20; index++) {
      const current = page(await request(id, { pathParams, query: { limit: 100, cursor }, signal }));
      items.push(...current.items);
      if (!current.next) return items;
      cursor = current.next;
    }
    throw new ApiError('PAGE_LIMIT', 'Danh sách quá dài để tải an toàn. Hãy thu hẹp phạm vi.', 413);
  }
  async function versionsAndJobs(request: HttpRequest, documentId: string, signal?: AbortSignal) {
    const versions = await pages(request, 'documentVersions', { documentId }, signal);
    const jobPages = await Promise.all(versions.map(async version => [text(version.id), await pages(request, 'documentJobs', { documentId, versionId: text(version.id) }, signal)] as const));
    const jobs = new Map<string, Row[]>();
    for (const [versionId, values] of jobPages) jobs.set(versionId, values.sort((a, b) => date(b.created_at).localeCompare(date(a.created_at))));
    return { versions, jobs };
  }
  async function activeClassPdf(
    request: HttpRequest,
    classId: string,
    documentId: string,
    versionNumber?: number,
    expectedVersionId?: string,
    signal?: AbortSignal,
  ) {
    const documents = await pages(request, 'classroomDocuments', { classId }, signal);
    const document = documents.find(item => item.id === documentId);
    if (!document || document.status !== 'ACTIVE' || !document.active_rag_version) {
      throw new ApiError('NOT_FOUND', 'Nguồn tài liệu không còn được chia sẻ trong lớp.', 404);
    }
    const active = row(document.active_rag_version);
    const activeNumber = positiveInt(active.version_number);
    const versionId = text(active.id);
    if ((expectedVersionId !== undefined && (!UUID_RE.test(expectedVersionId) || versionId !== expectedVersionId))
      || (versionNumber !== undefined && activeNumber !== versionNumber)) {
      throw new ApiError('NOT_FOUND', 'Phiên bản trích dẫn không còn là nguồn đang hoạt động.', 404);
    }
    const metadata = row(await request('documentVersionRead', {
      pathParams: { documentId, versionId },
      signal,
    }));
    if (metadata.document_id !== documentId || metadata.id !== versionId) invalid();
    if (metadata.mime_type !== 'application/pdf') {
      throw new ApiError('UNAVAILABLE', 'Bản xem trước hiện chỉ hỗ trợ PDF.', 503);
    }
    return {
      versionId,
      versionNumber: activeNumber,
      title: text(document.title),
      filename: maybeText(metadata.original_filename),
    };
  }
  async function classes(signal?: AbortSignal): Promise<ClassSummary[]> {
    const data = await loadCore('t.classes', {}, signal);
    return data.kind === 'ready' ? data.classes ?? [] : [];
  }
  async function mappedGrants(request: HttpRequest, documentId: string, document: Row, assigned: ClassSummary[], signal?: AbortSignal): Promise<ClassDocumentGrant[]> {
    const raw = await pages(request, 'documentGrants', { documentId }, signal);
    const byId = new Map(assigned.map(klass => [klass.id, klass]));
    const servingVersion = document.active_rag_version == null ? 0 : positiveInt(row(document.active_rag_version).version_number);
    return raw.map(value => {
      const grant = row(value), classroomId = text(grant.classroom_id), klass = byId.get(classroomId);
      const revoked = grant.revoked_at != null;
      return { classId: classroomId, className: klass?.name ?? 'Lớp không còn được phân công', classCode: klass?.code ?? '', isShared: !revoked, grantedAt: date(grant.granted_at), servingVersion,
        ...(klass ? { classStatus: klass.status } : {}) };
    });
  }
  async function detail(request: HttpRequest, documentId: string, signal?: AbortSignal) {
    const actorValue = await actor();
    const [doc, versionsAndJobRows, assigned] = await Promise.all([
      request('documentRead', { pathParams: { documentId }, signal }),
      versionsAndJobs(request, documentId, signal),
      classes(signal),
    ]);
    const source = row(doc);
    const mapped = await mappedGrants(request, documentId, source, assigned, signal);
    const servingId = source.active_rag_version == null ? undefined : maybeText(row(source.active_rag_version).id);
    const versions: DocumentVersion[] = versionsAndJobRows.versions.map(version => {
      const id = text(version.id), latest = versionsAndJobRows.jobs.get(id)?.[0];
      const serving = id === servingId;
      return { versionNumber: positiveInt(version.version_number), filename: maybeText(version.original_filename) ?? 'Tệp tài liệu', fileSizeFormatted: formatBytes(version.size_bytes), uploadedAt: date(version.created_at), status: versionStatus(latest, serving), ...(ingestionMessage(latest) ? { errorMessage: ingestionMessage(latest) } : {}), isServing: serving };
    });
    const selectedSummary = source.owner_id === actorValue.id ? source.latest_version : source.active_rag_version;
    const selectedMetadata = selectedSummary == null ? undefined : versionsAndJobRows.versions.find(version => version.id === row(selectedSummary).id);
    if (!selectedMetadata) return invalid();
    const latestJob = versionsAndJobRows.jobs.get(text(selectedMetadata.id))?.[0];
    const selectedVersion = versions.find(version => version.versionNumber === positiveInt(row(selectedSummary).version_number));
    if (!selectedVersion) return invalid();
    const current = {
      ...documentItem(source, actorValue.id, actorValue.display_name ?? 'Bạn', mapped, selectedMetadata),
      processingStatus: selectedVersion.status,
    };
    return { current, versions, grants: mapped, latestJob, shareableClasses: assigned.filter(klass => klass.status === 'ACTIVE' && (klass.teachingRole === 'PRIMARY' || klass.teachingRole === 'ASSISTING')) };
  }
  const api: DataAdapter['document'] = {
    async uploadDocument(input) {
      if (!input.file) throw new ApiError('VALIDATION_ERROR', 'Không nhận được nội dung tệp để tải lên.', 422);
      const form = new FormData(); form.append('file', input.file, input.name); form.append('title', input.title);
      return session.authenticated(async request => { const value = await request('documentCreate', { rawBody: form, timeoutMs: 120_000 }); const user = await actor(); return mapDocumentRead(request, value, user.id, user.display_name ?? 'Bạn'); }, true);
    },
    async uploadVersion(documentId, input) {
      if (!input.file) throw new ApiError('VALIDATION_ERROR', 'Không nhận được nội dung tệp để tải lên.', 422);
      const form = new FormData(); form.append('file', input.file, input.name);
      return session.authenticated(async request => {
        const value = row(await request('documentVersionCreate', { pathParams: { documentId }, rawBody: form, timeoutMs: 120_000 }));
        const { jobs } = await versionsAndJobs(request, documentId);
        const latestJob = jobs.get(text(value.id))?.[0];
        return { versionNumber: positiveInt(value.version_number), filename: maybeText(value.original_filename) ?? input.name, fileSizeFormatted: formatBytes(value.size_bytes), uploadedAt: date(value.created_at), status: versionStatus(latestJob, false) };
      }, true);
    },
    async downloadVersion(documentId, versionNumber) {
      return session.authenticated(async request => {
        const user = await actor();
        const source = row(await request('documentRead', { pathParams: { documentId } }));
        const selected = versionNumber !== undefined && source.owner_id === user.id
          ? (await pages(request, 'documentVersions', { documentId })).find(item => positiveInt(item.version_number) === versionNumber)
          : source.owner_id === user.id ? source.latest_version : source.active_rag_version;
        if (selected == null) throw new ApiError('NOT_FOUND', 'Chưa có phiên bản tài liệu đang được phục vụ.', 404);
        const selectedRow = row(selected);
        if (versionNumber !== undefined && positiveInt(selectedRow.version_number) !== versionNumber) throw new ApiError('NOT_FOUND', 'Phiên bản này không khả dụng để tải xuống.', 404);
        if (selectedRow.file_status !== 'STORED') throw new ApiError('UNAVAILABLE', 'Tệp chưa sẵn sàng để tải xuống.', 503);
        const buffer = await request('documentVersionDownload', { pathParams: { documentId, versionId: text(selectedRow.id) }, responseType: 'arrayBuffer', timeoutMs: 120_000 });
        if (!(buffer instanceof ArrayBuffer)) return invalid();
        return { name: maybeText(selectedRow.original_filename) ?? 'tai-lieu', type: maybeText(selectedRow.mime_type) ?? 'application/octet-stream', bytes: new Uint8Array(buffer) };
      });
    },
    async retryProcessing(documentId, versionNumber) {
      return session.authenticated(async request => {
        const { versions, jobs } = await versionsAndJobs(request, documentId);
        const latestVersion = [...versions].sort((a, b) => positiveInt(b.version_number) - positiveInt(a.version_number)).find(version => versionNumber === undefined || positiveInt(version.version_number) === versionNumber);
        if (!latestVersion) throw new ApiError('NOT_FOUND', 'Không tìm thấy phiên bản cần xử lý lại.', 404);
        const latestJob = jobs.get(text(latestVersion.id))?.[0];
        if (latestJob?.status !== 'FAILED') throw new ApiError('RETRY_NOT_ALLOWED', 'Chỉ có thể thử lại khi trạng thái công việc mới nhất đã xác nhận là thất bại. Công việc đang được đối soát sẽ không được gửi lại.', 409);
        await request('documentJobRetry', { pathParams: { documentId, versionId: text(latestVersion.id) }, headers: { 'Idempotency-Key': crypto.randomUUID() } });
        const value = await request('documentRead', { pathParams: { documentId } });
        const user = await actor(); return mapDocumentRead(request, value, user.id, user.display_name ?? 'Bạn');
      }, true);
    },
    async shareDocument(documentId, classIds) {
      await session.authenticated(async request => {
        for (const classroomId of [...new Set(classIds)]) await request('documentGrantCreate', { pathParams: { documentId }, body: { classroom_id: classroomId } });
      }, true);
    },
    async revokeShare(documentId, classId) {
      await session.authenticated(async request => {
        const raw = await pages(request, 'documentGrants', { documentId });
        const grant = raw.find(value => value.classroom_id === classId && value.revoked_at == null);
        if (!grant) return;
        await request('documentGrantRevoke', { pathParams: { documentId, grantId: text(grant.id) } });
      }, true);
    },
    async deleteDocument(documentId) { await session.authenticated(request => request('documentDelete', { pathParams: { documentId } }), true); },
    async previewClassSource({ classId, documentId, version, versionId }) {
      return session.authenticated(async request => {
        const active = await activeClassPdf(request, classId, documentId, version, versionId);
        return {
          documentId,
          classId,
          versionId: active.versionId,
          title: active.title,
          format: 'PDF',
          version: active.versionNumber,
          pages: [],
        };
      });
    },
    async downloadClassDocument(classId, documentId, version, versionId) {
      return session.authenticated(async request => {
        const active = await activeClassPdf(request, classId, documentId, version, versionId);
        const buffer = await request('documentClassVersionPreview', {
          pathParams: {
            classId,
            documentId,
            versionId: active.versionId,
          },
          responseType: 'arrayBuffer',
          timeoutMs: 120_000,
        });
        if (!(buffer instanceof ArrayBuffer)) invalid();
        return {
          blob: new Blob([buffer], { type: 'application/pdf' }),
          filename: active.filename,
        };
      }, true);
    },
    async saveNote() { throw new ApiError('UNAVAILABLE', 'API ghi chú tài liệu chưa được triển khai trong Document Service.', 503); },
    async deleteNote() { throw new ApiError('UNAVAILABLE', 'API ghi chú tài liệu chưa được triển khai trong Document Service.', 503); },
    async toggleBookmark() { throw new ApiError('UNAVAILABLE', 'API dấu trang tài liệu chưa được triển khai trong Document Service.', 503); },
  };
  return {
    ...api,
    async loadWorkspace(routeId: string, params: RouteParams, signal?: AbortSignal): Promise<WorkspaceData> {
      if (routeId === 't.library') return session.authenticated(async request => {
        const [docs, user] = await Promise.all([pages(request, 'documentList', undefined, signal), actor()]);
        const libraryDocuments = await Promise.all(docs.filter(doc => doc.status === 'ACTIVE').map(async doc => {
          const [item, grants] = await Promise.all([
            mapDocumentRead(request, doc, user.id, user.display_name ?? 'Bạn', signal),
            mappedGrants(request, text(doc.id), doc, [], signal),
          ]);
          const activeGrants = grants.filter(grant => grant.isShared);
          return {
            ...item,
            sharedClassCount: activeGrants.length,
            sharedClasses: activeGrants.map(grant => ({ classId: grant.classId, className: grant.className, grantedAt: grant.grantedAt ?? '' })),
          };
        }));
        return { kind: 'ready', libraryDocuments, capabilityPolicy: policy };
      });
      if (routeId === 't.libraryDocument') {
        const documentId = params.documentId;
        if (!documentId) return { kind: 'unavailable', message: 'Thiếu mã tài liệu trong đường dẫn.' };
        return session.authenticated(async request => {
          const loaded = await detail(request, documentId, signal);
          const processingError = ingestionMessage(loaded.latestJob);
          const sourceDocument = { ...loaded.current, ...(processingError ? { processingError } : {}) };
          return { kind: 'ready', sourceDocumentDetail: { document: sourceDocument, versions: loaded.versions, grants: loaded.grants, shareableClasses: loaded.shareableClasses }, capabilityPolicy: policy };
        });
      }
      if (routeId === 't.documents' || routeId === 's.documents') {
        const classId = params.classId;
        if (!classId) return { kind: 'unavailable', message: 'Thiếu mã lớp trong đường dẫn.' };
        const route = routeId === 't.documents' ? 't.overview' : 's.overview';
        const [classData, classDocuments] = await Promise.all([loadCore(route, { classId }, signal), session.authenticated(async request => {
          const [allDocs, user] = await Promise.all([pages(request, 'classroomDocuments', { classId }, signal), actor()]);
          const docs = routeId === 's.documents' ? allDocs.filter(doc => doc.active_rag_version != null) : allDocs;
          return Promise.all(docs.map(doc => mapDocumentRead(request, doc, user.id, user.display_name ?? 'Bạn', signal)));
        })]);
        if (classData.kind !== 'ready' || !classData.classSummary) return classData;
        const canShareInClass = routeId === 't.documents' && classData.classSummary.status === 'ACTIVE' && (classData.classSummary.teachingRole === 'PRIMARY' || classData.classSummary.teachingRole === 'ASSISTING');
        return { kind: 'ready', classSummary: classData.classSummary, classDocuments: classDocuments.map(doc => ({ ...doc, canRevokeGrant: canShareInClass })) };
      }
      if (routeId === 's.reader' || routeId === 's.notes') return { kind: 'unavailable', message: 'Document Service chưa có API bản xem trước có cấu trúc, ghi chú hoặc dấu trang; nội dung chưa được hiển thị.' };
      throw new ApiError('NOT_FOUND', 'Không tìm thấy luồng tài liệu.', 404);
    },
  };
}
