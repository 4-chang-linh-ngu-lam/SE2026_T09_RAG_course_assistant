'use client';
import { useEffect, useRef, useState, useTransition } from 'react';
import Link from 'next/link';
import {useGuardedRouter as useRouter} from '@/components/unsaved-changes';
import type { RouteDefinition } from '@/config/routes';
import type { ClassDocumentGrant, WorkspaceData } from '@/lib/domain';
import { adapter, type DocumentVersionPreview } from '@/lib/data';
import { RichReaderText } from '../reader-content';
import { StatePanel, Icon, Dialog, ErrorNotice } from '@/components/ui';
import { useDocumentGrantAction } from '../use-document-grant-action';
import { documentFileError, documentFileSelection, documentUploadLimits } from '@/lib/document-upload';
import { errorMessage } from '@/lib/api/errors';
import { documentVersionState } from '@/lib/document-versions';
import { newShareTargets } from '@/lib/document-sharing';
import { GrantMutationNotice } from '../components/grant-mutation-notice';
import { ClassSourcePreviewDialog, type SourcePreviewRequest } from '../class-source-preview';
import { SourceDocumentSummary, SourceFailureNotice, SourceGrantsPanel, SourceVersionHistory } from '../components/source-management-ui';

type Props = {
  route: RouteDefinition;
  data: WorkspaceData | null;
  reload(): void;
};

export function TeacherLibraryDocumentView({ data, reload }: Props) {
  const router = useRouter();
  const grantAction = useDocumentGrantAction();
  const mutationScope = useRef(0);
  useEffect(() => { ++mutationScope.current; return () => { ++mutationScope.current; }; }, []);
  const [shareOpen, setShareOpen] = useState(false);
  const [revokeClass, setRevokeClass] = useState<ClassDocumentGrant | null>(null);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [newVersionOpen, setNewVersionOpen] = useState(false);
  const [sourcePreview, setSourcePreview] = useState<SourcePreviewRequest | null>(null);
  const [reviewPreviewOpen, setReviewPreviewOpen] = useState(false);
  const [reviewPreviewLoading, setReviewPreviewLoading] = useState(false);
  const [reviewPreviewError, setReviewPreviewError] = useState<string | null>(null);
  const [reviewPreviewData, setReviewPreviewData] = useState<DocumentVersionPreview | null>(null);
  const [reviewPreviewPage, setReviewPreviewPage] = useState<number>(1);
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [isOtherPending, startTransition] = useTransition();
  const isPending = isOtherPending || grantAction.busy;
  const mutationBlocked = isPending || Boolean(grantAction.unknown);

  // Multi-class share selections
  const [selectedClassesToShare, setSelectedClassesToShare] = useState<string[]>([]);

  if (!data) {
    return <StatePanel busy title="Đang tải thông tin tài liệu nguồn…" />;
  }

  if (data.kind === 'unavailable') {
    return (
      <StatePanel title="Dịch vụ tài liệu chưa sẵn sàng" message={data.message}>
        <button type="button" className="button" onClick={reload}>
          Thử lại
        </button>
      </StatePanel>
    );
  }

  if (data.kind === 'empty' || !data.sourceDocumentDetail) {
    return <StatePanel title="Không tìm thấy tài liệu" message={data.kind === 'empty' ? data.message : 'Tài liệu không tồn tại.'} />;
  }

  const { document: doc, versions, grants, shareableClasses = [] } = data.sourceDocumentDetail;
  const newTargets = newShareTargets(selectedClassesToShare, shareableClasses, grants);
  const versionState = documentVersionState(versions);
  const failedVersion = versionState.failed;
  const servingVersion = versionState.serving;
  const canShare = Boolean(servingVersion);
  const firstSharedGrant = grants.find(g => g.isShared && g.classStatus === 'ACTIVE') ?? grants.find(g => g.isShared);
  const canPreview = Boolean(servingVersion && firstSharedGrant);

  const handleOpenShare = () => {
    setSelectedClassesToShare(grants.filter(g => g.isShared).map(g => g.classId));
    grantAction.clearError();
    setShareOpen(true);
    setActionError(null);
  };

  const handleConfirmShare = () => {
    if (mutationBlocked || !newTargets.length || !canShare) return;
    void grantAction.run({documentId: doc.id, classIds: newTargets, shared: true},
      () => adapter.document.shareDocument(doc.id, newTargets), () => { setShareOpen(false); reload(); });
  };

  const handleConfirmRevoke = () => {
    if (mutationBlocked || !revokeClass || revokeClass.classStatus !== 'ACTIVE' || revokeClass.canRevoke === false) return;
    const classId = revokeClass.classId;
    void grantAction.run({documentId: doc.id, classIds: [classId], shared: false},
      () => adapter.document.revokeShare(doc.id, classId), () => { setRevokeClass(null); reload(); });
  };

  const handleConfirmDelete = () => {
    startTransition(async () => {
      const generation = mutationScope.current;
      try {
        await adapter.document.deleteDocument(doc.id, { confirmMultiClass: grants.some(grant => grant.isShared) });
        if (mutationScope.current !== generation) return;
        setDeleteOpen(false);
        router.push('/teacher/library');
      } catch (err) {
        if (mutationScope.current !== generation) return;
        setActionError(err instanceof Error ? err.message : 'Có lỗi khi xóa tài liệu.');
      }
    });
  };

  const handleUploadVersionSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    const fileError = documentFileError(selectedFile, data.capabilityPolicy);
    if (fileError || !selectedFile) { setActionError(fileError); return; }
    startTransition(async () => {
      const generation = mutationScope.current;
      try {
        await adapter.document.uploadVersion(doc.id, {
          file: selectedFile,
          name: selectedFile.name,
          size: selectedFile.size,
          type: selectedFile.type,
        });
        if (mutationScope.current !== generation) return;
        setNewVersionOpen(false);
        setSelectedFile(null);
        reload();
      } catch (err) {
        if (mutationScope.current !== generation) return;
        setActionError(err instanceof Error ? err.message : 'Có lỗi khi tải lên phiên bản mới.');
      }
    });
  };

  const handleRetryProcessing = (vNum: number) => {
    if (mutationBlocked) return;
    setActionError(null);
    startTransition(async () => {
      const generation = mutationScope.current;
      try {
        await adapter.document.retryProcessing(doc.id, vNum, versions.find(version => version.versionNumber === vNum)?.id);
        if (mutationScope.current !== generation) return;
        reload();
      } catch (err) {
        if (mutationScope.current !== generation) return;
        setActionError(err instanceof Error ? err.message : 'Có lỗi khi thử lại xử lý.');
      }
    });
  };

  const openOwnerVersionPreview = (versionId: string) => {
    const loader = adapter.document.previewVersion;
    if (!loader) return;
    setReviewPreviewOpen(true);
    setReviewPreviewLoading(true);
    setReviewPreviewError(null);
    setReviewPreviewData(null);
    void loader(doc.id, versionId)
      .then(result => {
        setReviewPreviewData(result);
        setReviewPreviewPage(result.flaggedPages[0] ?? result.pages[0]?.pageNumber ?? 1);
      })
      .catch(err => {
        setReviewPreviewError(errorMessage(err));
      })
      .finally(() => {
        setReviewPreviewLoading(false);
      });
  };

  const handleAcceptVersion = (versionId: string) => {
    if (mutationBlocked || doc.canManageSource === false) return;
    setActionError(null);
    startTransition(async () => {
      const generation = mutationScope.current;
      try {
        await adapter.document.acceptVersion(doc.id, versionId);
        if (mutationScope.current === generation) {
          setReviewPreviewOpen(false);
          reload();
        }
      } catch (error) {
        if (mutationScope.current === generation) setActionError(errorMessage(error));
      }
    });
  };

  return (
    <div className="workspace-content">
      {!shareOpen && !revokeClass && (
        <GrantMutationNotice
          busy={grantAction.busy}
          unknown={Boolean(grantAction.unknown)}
          error={grantAction.error}
          message={grantAction.message}
          onReconcile={() => void grantAction.reconcile(() => { setShareOpen(false); setRevokeClass(null); reload(); })}
        />
      )}
      {/* Return link */}
      <div>
        <Link href="/teacher/library" className="lumi-source-back-link">
          <Icon name="arrowLeft" />
          <span>Quay lại Thư viện tài liệu</span>
        </Link>
      </div>

      {(() => {
        const previewableOwnerVersion =
          versionState.ordered.find(v => v.status === 'NEEDS_REVIEW' && v.id) ??
          (servingVersion?.id ? servingVersion : undefined);
        const handleSummaryPreview =
          canPreview && servingVersion && firstSharedGrant
            ? () => setSourcePreview({ classId: firstSharedGrant.classId, documentId: doc.id, version: servingVersion.versionNumber, format: doc.format })
            : previewableOwnerVersion?.id && adapter.document.previewVersion
              ? () => openOwnerVersionPreview(previewableOwnerVersion.id!)
              : undefined;
        return (
          <SourceDocumentSummary
            document={doc}
            servingVersion={servingVersion}
            busy={mutationBlocked}
            canShare={canShare}
            shareUnavailableReason="Cần một phiên bản xử lý thành công trước khi chia sẻ."
            onShare={handleOpenShare}
            onPreview={handleSummaryPreview}
            previewUnavailableReason="Tài liệu chưa có phiên bản đã trích xuất xong để xem trước."
            onUploadVersion={() => { setNewVersionOpen(true); setSelectedFile(null); setActionError(null); }}
            onDelete={() => { setDeleteOpen(true); setActionError(null); }}
          />
        );
      })()}
      {actionError && !shareOpen && !revokeClass && !deleteOpen && !newVersionOpen && (
        <div className="notice error" role="alert">{actionError}</div>
      )}
      {(() => {
        const reviewVersion = versionState.ordered.find(v => v.status === 'NEEDS_REVIEW');
        if (!reviewVersion) return null;
        const flaggedPages = reviewVersion.reviewSummary?.flaggedPages ?? [];
        return (
          <div className="card notice warning" role="region" aria-label="Phiên bản cần rà soát" style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', justifyContent: 'space-between', gap: '12px' }}>
            <div style={{ flex: '1 1 320px' }}>
              <strong>Phiên bản v{reviewVersion.versionNumber} cần giáo viên rà soát trước khi chia sẻ cho lớp</strong>
              <p className="muted" style={{ margin: '4px 0 0' }}>
                Hệ thống phát hiện một số đoạn/công thức scan có độ tin cậy thấp nên tạm giữ an toàn.
                {flaggedPages.length > 0 ? ` Trang cần chú ý: ${flaggedPages.join(', ')}.` : ''}
                {' '}Sau khi kiểm tra, bạn có thể chấp nhận để đưa tài liệu vào sử dụng và chia sẻ cho lớp.
              </p>
            </div>
            {doc.canManageSource !== false && (
              <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap' }}>
                {reviewVersion.id && adapter.document.previewVersion && (
                  <button
                    type="button"
                    className="button secondary"
                    disabled={mutationBlocked}
                    onClick={() => openOwnerVersionPreview(reviewVersion.id!)}
                  >
                    Xem bản trích xuất
                  </button>
                )}
                {reviewVersion.id && (
                  <button
                    type="button"
                    className="button primary"
                    disabled={mutationBlocked}
                    onClick={() => handleAcceptVersion(reviewVersion.id!)}
                  >
                    Chấp nhận &amp; phát hành v{reviewVersion.versionNumber}
                  </button>
                )}
                <button
                  type="button"
                  className="button secondary"
                  disabled={mutationBlocked}
                  onClick={() => handleRetryProcessing(reviewVersion.versionNumber)}
                >
                  Thử xử lý lại
                </button>
              </div>
            )}
          </div>
        );
      })()}
      {failedVersion && (
        <SourceFailureNotice
          version={failedVersion}
          servingVersion={servingVersion}
          busy={mutationBlocked}
          onRetry={handleRetryProcessing}
        />
      )}
      <SourceGrantsPanel
        grants={grants.filter(grant => grant.isShared)}
        busy={mutationBlocked}
        onRevoke={grant => { setRevokeClass(grant); setActionError(null); }}
      />
      <SourceVersionHistory
        versions={versionState.ordered.map(v => ({ ...v, isServing: v.versionNumber === servingVersion?.versionNumber }))}
        busy={mutationBlocked}
        canManageSource={doc.canManageSource}
        onRetry={handleRetryProcessing}
        onAccept={handleAcceptVersion}
      />

      {/* D04: Class Share Dialog */}
      <Dialog
        busy={isPending}
        open={shareOpen}
        title="Cấp thêm quyền chia sẻ cho lớp học"
        className="lumi-source-dialog"
        onClose={() => {
          if (!isPending) setShareOpen(false);
        }}
      >
        <div id="ux-share-dialog" className="lumi-source-dialog-content">
          <GrantMutationNotice
            busy={grantAction.busy}
            unknown={Boolean(grantAction.unknown)}
            error={grantAction.error}
            message={grantAction.message}
            onReconcile={() => void grantAction.reconcile(() => { setShareOpen(false); reload(); })}
          />
          <p className="lumi-source-dialog-desc">Chọn các lớp bạn phụ trách để cấp quyền đọc học liệu và hỏi Lumi:</p>

          <ErrorNotice message={actionError}/>

          {shareableClasses.length === 0 ? (
            <div className="lumi-source-empty-classes">
              Không có lớp học nào khả dụng để chia sẻ tài liệu này.
            </div>
          ) : (
            <>
              {shareableClasses.filter(c => c.status === 'ACTIVE' && !grants.some(g => g.classId === c.id && g.isShared)).length === 0 && (
                <div className="lumi-source-empty-choices-notice" role="status">
                  Tất cả các lớp học hoạt động đã được cấp quyền chia sẻ tài liệu này.
                </div>
              )}
              <div className="lumi-source-share-list" role="group" aria-label="Danh sách lớp để cấp quyền chia sẻ">
                {shareableClasses.map(cls => {
                  const grant = grants.find(g => g.classId === cls.id) ?? {
                    classId: cls.id,
                    className: cls.name,
                    classCode: cls.code,
                    isShared: false,
                    servingVersion: doc.currentVersion,
                    classStatus: cls.status,
                  };
                  const isShared = grant.isShared;
                  const isChecked = isShared || selectedClassesToShare.includes(grant.classId);
                  const isArchived = cls.status !== 'ACTIVE';
                  const isDisabled = mutationBlocked || isShared || isArchived;

                  return (
                    <label
                      key={grant.classId}
                      className={`lumi-source-share-item ${isShared ? 'is-shared' : ''} ${isArchived ? 'is-archived' : ''}`}
                    >
                      <input
                        type="checkbox"
                        disabled={isDisabled}

                        checked={isChecked}
                        onChange={e => {
                          if (isShared || isArchived) return;
                          if (e.target.checked) {
                            setSelectedClassesToShare(prev => [...prev, grant.classId]);
                          } else {
                            setSelectedClassesToShare(prev => prev.filter(id => id !== grant.classId));
                          }
                        }}
                      />
                      <div className="lumi-source-share-item-info">
                        <span className="lumi-source-share-class-name">{grant.className}</span>
                        <span className="lumi-source-share-class-code">({grant.classCode})</span>
                      </div>
                      {isShared ? (
                        <span className="lumi-source-grant-badge-shared">
                          Đang chia sẻ; thu hồi tại danh sách lớp bên dưới
                        </span>
                      ) : isArchived ? (
                        <span className="lumi-source-badge lumi-source-badge-archived">
                          Lớp đã lưu trữ
                        </span>
                      ) : null}
                    </label>
                  );
                })}
              </div>
            </>
          )}

          <div className="lumi-source-dialog-actions">
            <button
              id="ux-doc-cancel-share"
              type="button"
              className="button secondary lumi-source-dialog-btn"
              onClick={() => setShareOpen(false)}
              disabled={isPending}
            >
              Hủy
            </button>
            <button
              id="ux-doc-confirm-share"
              type="button"
              className="button primary lumi-source-dialog-btn"
              onClick={handleConfirmShare}
              disabled={mutationBlocked || !newTargets.length}
            >
              {isPending ? 'Đang cấp quyền…' : 'Cấp quyền cho lớp đã chọn'}
            </button>
          </div>
        </div>
      </Dialog>

      {/* D05: Confirm Revoke Grant Dialog (Rule B6) */}
      <Dialog
        busy={isPending}
        open={Boolean(revokeClass)}
        title="Xác nhận thu hồi quyền chia sẻ"
        className="lumi-source-dialog"
        onClose={() => {
          if (!isPending) setRevokeClass(null);
        }}
      >
        <div id="ux-revoke-dialog" className="lumi-source-dialog-content">
          <GrantMutationNotice
            busy={grantAction.busy}
            unknown={Boolean(grantAction.unknown)}
            error={grantAction.error}
            message={grantAction.message}
            onReconcile={() => void grantAction.reconcile(() => { setRevokeClass(null); reload(); })}
          />
          <ErrorNotice message={actionError}/>
          <p className="lumi-source-dialog-text">
            Bạn có chắc chắn muốn thu hồi quyền truy cập tài liệu <strong>{doc.title}</strong> khỏi lớp{' '}
            <strong>{revokeClass?.className}</strong>?
          </p>
          <div className="lumi-source-impact-notice" role="note">
            <div className="lumi-source-impact-title">⚠️ Ảnh hưởng khi thu hồi quyền chia sẻ:</div>
            <ul className="lumi-source-impact-list">
              <li>Học sinh trong lớp không thể mở tài liệu nguồn.</li>
              <li>Trợ lý Lumi không còn truy xuất hoặc trích dẫn nội dung tài liệu này trong lớp.</li>
              <li>Các đoạn trích dẫn nguyên văn trong ghi chú cá nhân sẽ bị ẩn; nội dung ghi chú riêng của học sinh vẫn được bảo lưu.</li>
              <li>Quyền truy cập của các lớp học khác không bị ảnh hưởng.</li>
            </ul>
          </div>

          <div className="lumi-source-dialog-actions">
            <button
              id="ux-doc-cancel-revoke"
              type="button"
              className="button secondary lumi-source-dialog-btn"
              onClick={() => setRevokeClass(null)}
              disabled={isPending}
            >
              Hủy
            </button>
            <button
              id="ux-doc-revoke"
              type="button"
              className="button danger lumi-source-dialog-btn"
              onClick={handleConfirmRevoke}
              disabled={mutationBlocked || revokeClass?.classStatus !== 'ACTIVE'}
            >
              {isPending ? 'Đang thu hồi…' : 'Xác nhận thu hồi'}
            </button>
          </div>
        </div>
      </Dialog>

      {/* D06: Confirm Delete Source Dialog */}
      <Dialog
        busy={isPending}
        open={deleteOpen}
        title="Xác nhận xóa tài liệu nguồn"
        className="lumi-source-dialog"
        onClose={() => {
          if (!isPending) setDeleteOpen(false);
        }}
      >
        <div id="ux-delete-dialog" className="lumi-source-dialog-content">
          <ErrorNotice message={actionError}/>
          <p className="lumi-source-dialog-text">
            Bạn có chắc chắn muốn xóa tài liệu nguồn <strong>{doc.title}</strong>?
          </p>
          <div className="lumi-source-danger-notice" role="alert">
          Các lớp đang được chia sẻ sẽ mất quyền truy cập tài liệu và mọi phiên bản ngay sau khi xác nhận.
          </div>

          <div className="lumi-source-dialog-actions">
            <button
              id="ux-doc-cancel-delete"
              type="button"
              className="button secondary lumi-source-dialog-btn"
              onClick={() => setDeleteOpen(false)}
              disabled={isPending}
            >
              Hủy
            </button>
            <button
              id="ux-doc-delete"
              type="button"
              className="button danger lumi-source-dialog-btn"
              onClick={handleConfirmDelete}
              disabled={isPending}
            >
              {isPending ? 'Đang xóa…' : 'Xác nhận xóa tài liệu'}
            </button>
          </div>
        </div>
      </Dialog>

      {/* Upload New Version Dialog */}
      <Dialog
        busy={isPending}
        open={newVersionOpen}
        title={`Tải lên phiên bản mới cho ${doc.title}`}
        className="lumi-source-dialog"
        onClose={() => {
          if (!isPending) setNewVersionOpen(false);
        }}
      >
        <form onSubmit={handleUploadVersionSubmit} className="lumi-source-dialog-content">
          <ErrorNotice message={actionError}/>

          <div className="lumi-source-form-group">
            <label htmlFor="ux-doc-version-file-input" className="lumi-source-form-label">
              Chọn tệp phiên bản mới
            </label>
            <input
              id="ux-doc-version-file-input"
              type="file"
              disabled={isPending}
              className="lumi-source-file-input"
              accept={data.capabilityPolicy?.allowedExtensions.join(',')}
              aria-describedby={data.capabilityPolicy ? 'ux-doc-version-file-help' : undefined}
              onChange={e => {
                const selection = documentFileSelection(e.target.files?.[0], data.capabilityPolicy);
                setSelectedFile(selection.file); setActionError(selection.error);
                if (!selection.file) e.target.value = '';
              }}
              required
            />
            {data.capabilityPolicy && (
              <p id="ux-doc-version-file-help" className="lumi-source-dialog-desc">{documentUploadLimits(data.capabilityPolicy)}</p>
            )}
          </div>

          <p className="lumi-source-dialog-desc">
            Phiên bản tiếp theo sẽ là v{Math.max(doc.currentVersion, ...versions.map(v => v.versionNumber)) + 1}. Nếu phiên bản này xử lý thành công, hệ thống sẽ tự động
            phục vụ bản mới nhất cho các lớp được chia sẻ.
          </p>

          <div className="lumi-source-dialog-actions">
            <button
              type="button"
              className="button secondary lumi-source-dialog-btn"
              onClick={() => setNewVersionOpen(false)}
              disabled={isPending}
            >
              Hủy
            </button>
            <button type="submit" className="button primary lumi-source-dialog-btn" disabled={isPending || !selectedFile}>
              {isPending ? 'Đang tải lên…' : 'Tải lên phiên bản'}
            </button>
          </div>
        </form>
      </Dialog>
      <ClassSourcePreviewDialog request={sourcePreview} onClose={() => setSourcePreview(null)} />
      <Dialog
        open={reviewPreviewOpen}
        title={reviewPreviewData ? `Bản trích xuất · ${reviewPreviewData.title} (v${reviewPreviewData.versionNumber})` : 'Bản trích xuất tài liệu'}
        onClose={() => setReviewPreviewOpen(false)}
        className="class-source-preview"
      >
        {reviewPreviewLoading && <StatePanel busy title="Đang tải nội dung đã trích xuất…" />}
        {reviewPreviewError && <ErrorNotice message={reviewPreviewError} />}
        {reviewPreviewData && (() => {
          const activePage =
            reviewPreviewData.pages.find(p => p.pageNumber === reviewPreviewPage) ??
            reviewPreviewData.pages[0];
          return (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: '8px' }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
                  <label htmlFor="review-preview-page-select" className="muted">Chọn trang:</label>
                  <select
                    id="review-preview-page-select"
                    value={activePage?.pageNumber ?? 1}
                    onChange={e => setReviewPreviewPage(Number(e.target.value))}
                  >
                    {reviewPreviewData.pages.map(page => (
                      <option key={page.pageNumber} value={page.pageNumber}>
                        Trang {page.pageNumber}{page.flagged ? ' (Cần chú ý)' : ''}
                      </option>
                    ))}
                  </select>
                  <span className="muted">Tổng {reviewPreviewData.totalPages} trang</span>
                </div>
                {reviewPreviewData.processingStatus === 'NEEDS_REVIEW' && doc.canManageSource !== false && (
                  <button
                    type="button"
                    className="button small primary"
                    disabled={mutationBlocked}
                    onClick={() => handleAcceptVersion(reviewPreviewData.versionId)}
                  >
                    Chấp nhận &amp; phát hành v{reviewPreviewData.versionNumber}
                  </button>
                )}
              </div>
              {activePage && activePage.blocks.length > 0 ? (
                <div style={{ display: 'flex', flexDirection: 'column', gap: '8px', maxHeight: '55vh', overflowY: 'auto', paddingRight: '4px' }}>
                  {activePage.blocks.map(block => (
                    <div
                      key={block.blockId}
                      style={{
                        padding: '10px 12px',
                        borderRadius: '8px',
                        border: block.held && !block.reviewApproved ? '1px solid #f59e0b' : '1px solid var(--border, #e2e8f0)',
                        background: block.held && !block.reviewApproved ? '#fffbeb' : 'var(--surface-subtle, #f8fafc)',
                      }}
                    >
                      {(block.held || block.confidence !== null) && (
                        <div style={{ display: 'flex', alignItems: 'center', gap: '8px', marginBottom: '4px', fontSize: '12px' }}>
                          {block.held && !block.reviewApproved && (
                            <span className="badge warning">Cần kiểm tra</span>
                          )}
                          {block.confidence !== null && (
                            <span className="muted">Độ tin cậy: {Math.round(block.confidence * 100)}%</span>
                          )}
                          {block.reviewReason && (
                            <span className="muted">· {block.reviewReason}</span>
                          )}
                        </div>
                      )}
                      <div style={{ whiteSpace: 'pre-wrap', lineHeight: 1.55 }}>
                        {block.text ? <RichReaderText text={block.text} /> : <span className="muted">(Đoạn trống hoặc ảnh chưa đọc được chữ)</span>}
                      </div>
                    </div>
                  ))}
                </div>
              ) : (
                <p className="muted">Trang này chưa có văn bản trích xuất.</p>
              )}
            </div>
          );
        })()}
      </Dialog>
    </div>
  );
}
