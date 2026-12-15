'use client';
import { useEffect, useRef, useState, type CSSProperties } from 'react';
import { adapter } from '@/lib/data';
import type { ClassSourcePreview } from '@/lib/document-preview';
import type { DocumentFormat } from '@/lib/domain';
import { Icon, StatePanel } from '@/components/ui';
import { MathFormula, ReaderDiagram, RichReaderText } from '@/features/document/reader-content';
import { extractDocxParagraphs } from '@/lib/docx-preview';
import { buildCitationReaderHref, type GroupedCitation } from '../tutor-state';

export type TutorPreviewTarget = {
  classId: string;
  documentId: string;
  documentTitle: string;
  version?: number;
  versionId?: string;
  pageNumber?: number;
  quote?: string;
  quotes?: string[];
  readerHref: string;
  format?: DocumentFormat;
  siblings?: GroupedCitation[];
};

type Props = {
  target: TutorPreviewTarget;
  previewCache: Map<string, ClassSourcePreview>;
  pdfUrlCache: Map<string, string>;
  isWide: boolean;
  isCompact?: boolean;
  onToggleWide(): void;
  onSelectSibling(group: GroupedCitation): void;
  onAskAboutPage(prompt: string): void;
  onBackToList?(): void;
  onClose(): void;
};

const docxParagraphCache = new Map<string, string[]>();

export function TutorDocumentPreviewPane({
  target,
  previewCache,
  pdfUrlCache,
  isWide,
  isCompact = false,
  onToggleWide,
  onSelectSibling,
  onAskAboutPage,
  onBackToList,
  onClose,
}: Props) {
  const docIdentity = `${target.classId}:${target.documentId}:${target.version ?? 'serving'}`;
  const targetSelectionKey = JSON.stringify([
    docIdentity,
    target.pageNumber ?? 1,
    target.quote ?? '',
    target.quotes ?? [],
  ]);

  const [snapshot, setSnapshot] = useState<{ key: string; data?: ClassSourcePreview; error?: string } | null>(() => {
    const cached = previewCache.get(docIdentity);
    return cached ? { key: docIdentity, data: cached } : null;
  });
  const [retryCount, setRetryCount] = useState(0);
  const [currentPage, setCurrentPage] = useState<number>(target.pageNumber && target.pageNumber > 0 ? target.pageNumber : 1);
  const [activeQuoteIdx, setActiveQuoteIdx] = useState(0);
  const [zoom, setZoom] = useState(100);
  const [viewMode, setViewMode] = useState<'pdf' | 'extracted'>(() =>
    adapter.source === 'live' && (target.format === undefined || target.format === 'PDF') ? 'pdf' : 'extracted',
  );
  const [pdfFallbackNotice, setPdfFallbackNotice] = useState<string | null>(null);
  const [pdfState, setPdfState] = useState<{ key: string; url?: string; loading?: boolean; error?: string }>(() => {
    const cachedUrl = pdfUrlCache.get(docIdentity);
    return cachedUrl ? { key: docIdentity, url: cachedUrl } : { key: '' };
  });
  const [docxState, setDocxState] = useState<{ key: string; paragraphs?: string[]; loading?: boolean; error?: string }>(() => {
    const cached = docxParagraphCache.get(docIdentity);
    return cached ? { key: docIdentity, paragraphs: cached } : { key: '' };
  });
  const [isDownloading, setIsDownloading] = useState(false);

  const manualViewModeRef = useRef<string | null>(null);
  const bodyScrollRef = useRef<HTMLDivElement | null>(null);

  const quotes = target.quotes && target.quotes.length > 0
    ? target.quotes
    : target.quote?.trim()
    ? [target.quote.trim()]
    : [];
  const activeQuote = quotes[Math.min(activeQuoteIdx, Math.max(0, quotes.length - 1))] ?? target.quote;

  // Reset page & quote selection whenever the target citation changes
  useEffect(() => {
    setCurrentPage(target.pageNumber && target.pageNumber > 0 ? target.pageNumber : 1);
    setActiveQuoteIdx(0);
    setPdfFallbackNotice(null);
  }, [targetSelectionKey, target.pageNumber]);

  // Reset view mode default when switching to a different document/version
  useEffect(() => {
    if (manualViewModeRef.current !== docIdentity) {
      const initialFormat = previewCache.get(docIdentity)?.format ?? target.format;
      const shouldDefaultPdf =
        adapter.source === 'live' && (initialFormat === undefined || initialFormat === 'PDF');
      setViewMode(shouldDefaultPdf ? 'pdf' : 'extracted');
    }
  }, [docIdentity, target.format, previewCache]);

  // Fetch ClassSourcePreview (extracted pages + format + resolved version)
  useEffect(() => {
    const cached = previewCache.get(docIdentity);
    if (cached && retryCount === 0) {
      setSnapshot({ key: docIdentity, data: cached });
      return;
    }

    let active = true;
    setSnapshot(null);

    void adapter.document
      .previewClassSource({
        classId: target.classId,
        documentId: target.documentId,
        version: target.version,
      })
      .then(data => {
        if (!active) return;
        previewCache.set(docIdentity, data);
        previewCache.set(`${target.classId}:${target.documentId}:${data.version}`, data);
        setSnapshot({ key: docIdentity, data });
        if (manualViewModeRef.current !== docIdentity) {
          if (data.format && data.format !== 'PDF') {
            setViewMode('extracted');
          } else if (data.format === 'PDF' && adapter.source === 'live') {
            setViewMode('pdf');
          }
        }
      })
      .catch(error => {
        if (!active) return;
        setSnapshot({
          key: docIdentity,
          error: error instanceof Error ? error.message : 'Chưa thể mở nội dung tài liệu này.',
        });
      });

    return () => {
      active = false;
    };
  }, [docIdentity, target.classId, target.documentId, target.version, previewCache, retryCount]);

  const currentData = snapshot?.key === docIdentity ? snapshot.data : previewCache.get(docIdentity);
  const currentError = snapshot?.key === docIdentity ? snapshot.error : undefined;
  const resolvedVersion = target.version ?? currentData?.version;
  const resolvedVersionId = target.versionId ?? currentData?.versionId;
  const resolvedFormat = currentData?.format ?? target.format;
  const isPdf = resolvedFormat === 'PDF' || (resolvedFormat === undefined && adapter.source === 'live');
  const totalPages = currentData?.totalPages ?? Math.max(currentPage, 1);

  // Clamp currentPage when totalPages loads
  useEffect(() => {
    if (currentData && currentData.totalPages > 0) {
      setCurrentPage(prev => Math.max(1, Math.min(prev, currentData.totalPages)));
    }
  }, [currentData]);

  // Load original PDF blob when viewing PDF mode
  useEffect(() => {
    if (viewMode !== 'pdf' || !isPdf) return;
    if (!resolvedVersionId && !currentData && !currentError) return;
    const versionKey = `${target.classId}:${target.documentId}:${resolvedVersion ?? 'serving'}`;
    const existingUrl = pdfUrlCache.get(docIdentity) ?? pdfUrlCache.get(versionKey);
    if (existingUrl) {
      setPdfState({ key: docIdentity, url: existingUrl });
      return;
    }

    let active = true;
    setPdfState({ key: docIdentity, loading: true });

    void adapter.document
      .downloadClassDocument(target.classId, target.documentId, resolvedVersion, resolvedVersionId)
      .then(({ blob }) => {
        const url = URL.createObjectURL(new Blob([blob], { type: 'application/pdf' }));
        if (!active) {
          URL.revokeObjectURL(url);
          return;
        }
        pdfUrlCache.set(docIdentity, url);
        if (resolvedVersion !== undefined) {
          pdfUrlCache.set(`${target.classId}:${target.documentId}:${resolvedVersion}`, url);
        }
        setPdfState({ key: docIdentity, url });
      })
      .catch(err => {
        if (!active) return;
        const msg = err instanceof Error ? err.message : 'Chưa thể tải bản PDF gốc.';
        setPdfState({ key: docIdentity, error: msg });
        if (currentData?.pages?.length && manualViewModeRef.current !== docIdentity) {
          setPdfFallbackNotice('Không tải được PDF gốc, đang hiển thị bản trích xuất.');
          setViewMode('extracted');
        }
      });

    return () => {
      active = false;
    };
  }, [viewMode, isPdf, docIdentity, target.classId, target.documentId, resolvedVersion, resolvedVersionId, pdfUrlCache, currentData, currentError]);

  // Load client-side DOCX paragraphs in parallel as soon as versionId is known
  useEffect(() => {
    if (resolvedFormat !== 'DOCX' || currentData?.pages?.length) return;
    if (!resolvedVersionId && !currentData && !currentError) return;
    const cached = docxParagraphCache.get(docIdentity);
    if (cached) {
      setDocxState({ key: docIdentity, paragraphs: cached });
      return;
    }
    if (docxState.key === docIdentity && (docxState.paragraphs || docxState.loading)) return;

    let active = true;
    setDocxState({ key: docIdentity, loading: true });

    void adapter.document
      .downloadClassDocument(target.classId, target.documentId, resolvedVersion, resolvedVersionId)
      .then(({ blob }) => extractDocxParagraphs(blob))
      .then(paragraphs => {
        docxParagraphCache.set(docIdentity, paragraphs);
        if (active) setDocxState({ key: docIdentity, paragraphs });
      })
      .catch(err => {
        if (active) {
          setDocxState({
            key: docIdentity,
            error: err instanceof Error ? err.message : 'Chưa thể hiển thị nội dung DOCX.',
          });
        }
      });

    return () => {
      active = false;
    };
  }, [resolvedFormat, currentData, currentError, resolvedVersionId, docIdentity, target.classId, target.documentId, resolvedVersion]);

  // Scroll highlighted quote into view in extracted mode
  useEffect(() => {
    if (viewMode !== 'extracted' || !activeQuote) return;
    const timer = window.requestAnimationFrame(() => {
      const mark = bodyScrollRef.current?.querySelector('[data-citation-highlight="true"]');
      if (mark && typeof (mark as HTMLElement).scrollIntoView === 'function') {
        (mark as HTMLElement).scrollIntoView({ behavior: 'smooth', block: 'center' });
      }
    });
    return () => window.cancelAnimationFrame(timer);
  }, [viewMode, currentPage, activeQuote, currentData]);

  const handleSelectViewMode = (nextMode: 'pdf' | 'extracted') => {
    manualViewModeRef.current = docIdentity;
    setPdfFallbackNotice(null);
    setViewMode(nextMode);
  };

  const handleDownloadOriginal = async () => {
    if (isDownloading) return;
    setIsDownloading(true);
    try {
      const { blob, filename } = await adapter.document.downloadClassDocument(
        target.classId,
        target.documentId,
        resolvedVersion,
        resolvedVersionId,
      );
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download =
        filename ?? `${target.documentTitle}.${(resolvedFormat ?? 'pdf').toLowerCase()}`;
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (err) {
      setPdfFallbackNotice(err instanceof Error ? err.message : 'Không thể tải tệp gốc.');
    } finally {
      setIsDownloading(false);
    }
  };

  const pageObj = currentData?.pages.find(p => p.pageNumber === currentPage);
  const fullReaderHref = buildCitationReaderHref(target.readerHref, {
    pageNumber: currentPage,
    quote: activeQuote,
    version: resolvedVersion,
  });

  const siblings = target.siblings ?? [];
  const multipleSiblingDocs = new Set(siblings.map(s => s.primary.documentId)).size > 1;
  const activeSiblingKey = siblings.find(
    s =>
      s.primary.documentId === target.documentId &&
      (s.primary.pageNumber ?? 1) === currentPage,
  )?.key;

  return (
    <section className="tutor-preview-shell" aria-label={`Xem tài liệu ${currentData?.title ?? target.documentTitle}`}>
      {/* Header Toolbar */}
      <header className="tutor-preview-header">
        <div className="tutor-preview-title-group">
          {onBackToList && (
            <button
              type="button"
              className="tutor-preview-icon-btn"
              onClick={onBackToList}
              aria-label="Quay lại danh sách căn cứ"
              title="Quay lại danh sách căn cứ"
            >
              <Icon name="chevronLeft" />
            </button>
          )}
          <span className="tutor-preview-doc-icon" aria-hidden="true">
            <Icon name="file" />
          </span>
          <div className="tutor-preview-title-meta">
            <h3 className="tutor-preview-title" title={currentData?.title ?? target.documentTitle}>
              {currentData?.title ?? target.documentTitle}
            </h3>
            <span className="tutor-preview-submeta">
              Trang {currentPage}/{totalPages}
              {resolvedVersion ? ` · v${resolvedVersion}` : ''}
            </span>
          </div>
        </div>

        <div className="tutor-preview-controls">
          {siblings.length > 1 && (
            <select
              className="tutor-preview-sibling-select"
              aria-label="Chuyển nhanh vị trí trích dẫn"
              value={activeSiblingKey ?? ''}
              onChange={e => {
                const chosen = siblings.find(s => s.key === e.target.value);
                if (chosen) onSelectSibling(chosen);
              }}
            >
              {!activeSiblingKey && (
                <option value="" disabled>
                  Trang {currentPage}
                </option>
              )}
              {siblings.map(group => {
                const label = multipleSiblingDocs
                  ? `${group.primary.documentTitle} · ${group.primary.locator || 'Trang 1'}`
                  : group.primary.locator || `Trang ${group.primary.pageNumber ?? 1}`;
                return (
                  <option key={group.key} value={group.key}>
                    {label}
                  </option>
                );
              })}
            </select>
          )}

          {isPdf && (
            <div className="tutor-preview-mode-switch" role="group" aria-label="Chế độ xem tài liệu">
              <button
                type="button"
                className={`tutor-preview-mode-btn ${viewMode === 'pdf' ? 'active' : ''}`}
                aria-pressed={viewMode === 'pdf'}
                onClick={() => handleSelectViewMode('pdf')}
              >
                PDF gốc
              </button>
              <button
                type="button"
                className={`tutor-preview-mode-btn ${viewMode === 'extracted' ? 'active' : ''}`}
                aria-pressed={viewMode === 'extracted'}
                onClick={() => handleSelectViewMode('extracted')}
              >
                Bản trích xuất
              </button>
            </div>
          )}

          {viewMode === 'extracted' && (
            <div className="tutor-preview-zoom" role="group" aria-label="Thu phóng chữ">
              <button
                type="button"
                className="tutor-preview-icon-btn"
                aria-label="Thu nhỏ"
                disabled={zoom <= 80}
                onClick={() => setZoom(z => Math.max(80, z - 10))}
              >
                <Icon name="zoomOut" />
              </button>
              <span className="tutor-preview-zoom-val">{zoom}%</span>
              <button
                type="button"
                className="tutor-preview-icon-btn"
                aria-label="Phóng to"
                disabled={zoom >= 150}
                onClick={() => setZoom(z => Math.min(150, z + 10))}
              >
                <Icon name="zoomIn" />
              </button>
            </div>
          )}

          {!isCompact && (
            <button
              type="button"
              className={`tutor-preview-icon-btn ${isWide ? 'active' : ''}`}
              onClick={onToggleWide}
              aria-pressed={isWide}
              aria-label={isWide ? 'Thu gọn khung tài liệu' : 'Mở rộng khung tài liệu'}
              title={isWide ? 'Thu gọn khung tài liệu' : 'Mở rộng khung tài liệu'}
            >
              <Icon name={isWide ? 'minimize' : 'maximize'} />
            </button>
          )}

          <button
            type="button"
            className="tutor-preview-icon-btn"
            onClick={() => void handleDownloadOriginal()}
            disabled={isDownloading}
            aria-label="Tải tệp gốc"
            title="Tải tệp gốc"
          >
            <Icon name="download" />
          </button>

          {fullReaderHref !== '#' && (
            <a
              href={fullReaderHref}
              target="_blank"
              rel="noopener noreferrer"
              className="tutor-preview-icon-btn"
              aria-label="Mở toàn trang ở tab mới"
              title="Mở toàn trang ở tab mới"
            >
              <Icon name="external" />
            </a>
          )}

          <button
            type="button"
            className="tutor-preview-icon-btn tutor-preview-close-btn"
            onClick={onClose}
            aria-label="Đóng khung xem tài liệu"
            title="Đóng khung xem tài liệu"
          >
            <Icon name="close" />
          </button>
        </div>
      </header>

      {/* Cited Quote Strip */}
      {activeQuote && (
        <div className="tutor-preview-quote-bar">
          <div className="tutor-preview-quote-content">
            <span className="tutor-preview-quote-badge">Trích dẫn</span>
            <p className="tutor-preview-quote-text" title={activeQuote}>
              “{activeQuote}”
            </p>
          </div>
          <div className="tutor-preview-quote-actions">
            {quotes.length > 1 && (
              <div className="tutor-preview-quote-pager">
                <button
                  type="button"
                  className="tutor-preview-icon-btn"
                  aria-label="Trích dẫn trước"
                  onClick={() => setActiveQuoteIdx(i => (i - 1 + quotes.length) % quotes.length)}
                >
                  <Icon name="chevronLeft" />
                </button>
                <span>
                  {activeQuoteIdx + 1}/{quotes.length}
                </span>
                <button
                  type="button"
                  className="tutor-preview-icon-btn"
                  aria-label="Trích dẫn sau"
                  onClick={() => setActiveQuoteIdx(i => (i + 1) % quotes.length)}
                >
                  <Icon name="chevronRight" />
                </button>
              </div>
            )}
            {viewMode === 'pdf' && currentData?.pages?.length ? (
              <button
                type="button"
                className="tutor-preview-highlight-jump"
                onClick={() => handleSelectViewMode('extracted')}
              >
                Bôi vàng đoạn này
              </button>
            ) : null}
          </div>
        </div>
      )}

      {pdfFallbackNotice && (
        <div className="tutor-preview-notice" role="status">
          <Icon name="info" />
          <span>{pdfFallbackNotice}</span>
        </div>
      )}

      {/* Main Document Content Body */}
      <div className="tutor-preview-body" ref={bodyScrollRef}>
        {viewMode === 'pdf' && isPdf ? (
          pdfState.loading ? (
            <StatePanel busy title={`Đang tải ${target.documentTitle} (Trang ${currentPage})…`} />
          ) : pdfState.error ? (
            <StatePanel title="Chưa thể hiển thị PDF gốc" message={pdfState.error}>
              {currentData?.pages?.length ? (
                <button
                  type="button"
                  className="button small primary"
                  onClick={() => handleSelectViewMode('extracted')}
                >
                  Xem bản trích xuất
                </button>
              ) : (
                <button
                  type="button"
                  className="button small secondary"
                  onClick={() => {
                    pdfUrlCache.delete(docIdentity);
                    setRetryCount(c => c + 1);
                  }}
                >
                  Thử tải lại
                </button>
              )}
            </StatePanel>
          ) : pdfState.url ? (
            <iframe
              key={`${pdfState.url}#page=${currentPage}`}
              src={`${pdfState.url}#page=${currentPage}&view=FitH`}
              className="tutor-preview-pdf-frame"
              title={`PDF: ${currentData?.title ?? target.documentTitle} (Trang ${currentPage})`}
            />
          ) : (
            <StatePanel busy title="Đang chuẩn bị trình xem PDF…" />
          )
        ) : resolvedFormat === 'DOCX' && docxState.key === docIdentity && docxState.paragraphs?.length && !currentData?.pages?.length ? (
          <article
            className="tutor-preview-extracted card"
            style={{ '--reader-zoom': zoom / 100 } as CSSProperties}
          >
            <header className="tutor-preview-page-header">
              <div>
                <p className="tutor-preview-format-meta">
                  DOCX{resolvedVersion ? ` · Phiên bản ${resolvedVersion}` : ''}
                </p>
                <h4>{currentData?.title ?? target.documentTitle}</h4>
              </div>
              <span className="tutor-preview-page-pill">Tệp gốc</span>
            </header>
            <div className="tutor-preview-paragraphs">
              {docxState.paragraphs.map((text, idx) => (
                <p key={idx} className="tutor-preview-paragraph">
                  <RichReaderText text={text} highlight={activeQuote} />
                </p>
              ))}
            </div>
          </article>
        ) : !currentData && !currentError ? (
          <StatePanel busy title="Đang mở nội dung tài liệu…" />
        ) : currentError ? (
          <StatePanel title="Không thể mở tài liệu" message={currentError}>
            <button
              type="button"
              className="button small secondary"
              onClick={() => setRetryCount(c => c + 1)}
            >
              Thử lại
            </button>
          </StatePanel>
        ) : pageObj ? (
          <article
            className="tutor-preview-extracted card"
            style={{ '--reader-zoom': zoom / 100 } as CSSProperties}
          >
            <header className="tutor-preview-page-header">
              <div>
                <p className="tutor-preview-format-meta">
                  {resolvedFormat ?? 'Tài liệu'}
                  {resolvedVersion ? ` · Phiên bản ${resolvedVersion}` : ''}
                </p>
                <h4>{pageObj.title}</h4>
              </div>
              <span className="tutor-preview-page-pill">Trang {pageObj.pageNumber}</span>
            </header>

            <div className="tutor-preview-paragraphs">
              {pageObj.paragraphs.map((text, idx) => (
                <p key={idx} className="tutor-preview-paragraph">
                  <RichReaderText text={text} highlight={activeQuote} />
                </p>
              ))}
            </div>

            {Boolean(pageObj.formulas?.length) && (
              <div className="page-formula-box" aria-label="Công thức">
                {pageObj.formulas!.map((formula, idx) => (
                  <div key={idx} className="formula-line">
                    <MathFormula value={formula} />
                  </div>
                ))}
              </div>
            )}

            {Boolean(pageObj.diagrams?.length) && (
              <div className="reader-diagrams">
                {pageObj.diagrams!.map((diagram, idx) => (
                  <ReaderDiagram key={idx} diagram={diagram} />
                ))}
              </div>
            )}
          </article>
        ) : !isPdf && !currentData?.pages?.length ? (
          resolvedFormat === 'DOCX' && docxState.key === docIdentity && docxState.loading ? (
            <StatePanel busy title={`Đang tải nội dung ${target.documentTitle}…`} />
          ) : resolvedFormat === 'DOCX' && docxState.key === docIdentity && docxState.paragraphs?.length ? (
            <article
              className="tutor-preview-extracted card"
              style={{ '--reader-zoom': zoom / 100 } as CSSProperties}
            >
              <header className="tutor-preview-page-header">
                <div>
                  <p className="tutor-preview-format-meta">
                    DOCX{resolvedVersion ? ` · Phiên bản ${resolvedVersion}` : ''}
                  </p>
                  <h4>{currentData?.title ?? target.documentTitle}</h4>
                </div>
                <span className="tutor-preview-page-pill">Tệp gốc</span>
              </header>
              <div className="tutor-preview-paragraphs">
                {docxState.paragraphs.map((text, idx) => (
                  <p key={idx} className="tutor-preview-paragraph">
                    <RichReaderText text={text} highlight={activeQuote} />
                  </p>
                ))}
              </div>
            </article>
          ) : (
            <StatePanel
              title={`Chưa có bản xem trước trực tiếp cho tệp ${resolvedFormat ?? 'này'}`}
              message={docxState.key === docIdentity && docxState.error ? docxState.error : 'Bạn có thể xem trích dẫn ở thanh phía trên hoặc tải tệp gốc để đọc đầy đủ nội dung.'}
            >
              <button
                type="button"
                className="button small primary"
                disabled={isDownloading}
                onClick={() => void handleDownloadOriginal()}
              >
                <Icon name="download" />
                <span>{isDownloading ? 'Đang tải tệp…' : `Tải tệp gốc (${resolvedFormat ?? 'Tệp'})`}</span>
              </button>
            </StatePanel>
          )
        ) : (
          <StatePanel
            title={`Chưa có nội dung trang ${currentPage}`}
            message="Bạn có thể chọn trang khác ở thanh điều hướng bên dưới hoặc mở PDF gốc."
          />
        )}
      </div>

      {/* Footer Pagination + Ask Lumi CTA */}
      <footer className="tutor-preview-footer">
        <div className="tutor-preview-pager" role="navigation" aria-label="Chuyển trang tài liệu">
          <button
            type="button"
            className="tutor-preview-icon-btn"
            aria-label="Trang trước"
            disabled={currentPage <= 1}
            onClick={() => setCurrentPage(p => Math.max(1, p - 1))}
          >
            <Icon name="chevronLeft" />
          </button>

          <label className="tutor-preview-page-select-wrap">
            <span>Trang</span>
            <select
              aria-label="Chọn trang"
              value={currentPage}
              onChange={e => setCurrentPage(Number(e.target.value))}
            >
              {Array.from({ length: totalPages }, (_, i) => (
                <option key={i + 1} value={i + 1}>
                  {i + 1}
                </option>
              ))}
            </select>
            <span>/ {totalPages}</span>
          </label>

          <button
            type="button"
            className="tutor-preview-icon-btn"
            aria-label="Trang sau"
            disabled={currentPage >= totalPages}
            onClick={() => setCurrentPage(p => Math.min(totalPages, p + 1))}
          >
            <Icon name="chevronRight" />
          </button>
        </div>

        <button
          type="button"
          className="button small primary tutor-action-primary tutor-preview-ask-btn"
          onClick={() => {
            const docTitle = currentData?.title ?? target.documentTitle;
            const verLabel = resolvedVersion ? ` (phiên bản ${resolvedVersion})` : '';
            onAskAboutPage(
              `Giải thích giúp mình nội dung trong "${docTitle}"${verLabel}, trang ${currentPage}.`,
            );
          }}
        >
          <Icon name="sparkles" />
          <span>Hỏi Lumi trang này</span>
        </button>
      </footer>
    </section>
  );
}
