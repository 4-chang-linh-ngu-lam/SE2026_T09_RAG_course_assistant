'use client';
import 'katex/dist/katex.min.css';
import { useEffect, useRef, useState } from 'react';
import { adapter } from '@/lib/data';
import type { ClassSourcePreview } from '@/lib/document-preview';
import type { EvidenceQuote } from '@/lib/domain';
import { MathText } from '@/components/math-text';
import { Dialog, StatePanel } from '@/components/ui';
import { filterStandaloneFormulas, ReaderPageBlocks } from './reader-content';
import './class-source-preview.css';

export type SourcePreviewRequest = {
  classId: string;
  documentId: string;
  version: number;
  page?: number;
  format?: string;
  accessScope?: 'CLASS_GRANT' | 'TEACHER_LIBRARY';
  highlightQuote?: string;
};

export function QuestionEvidenceBox({
  title,
  version,
  locator,
  pageNumber,
  quotes,
  accessScope,
  onPreview,
}: {
  title?: string;
  version?: number;
  locator?: string;
  pageNumber?: number;
  quotes?: EvidenceQuote[];
  accessScope?: 'CLASS_GRANT' | 'TEACHER_LIBRARY';
  onPreview: (page?: number, highlightQuote?: string) => void;
}) {
  const firstQuote = quotes?.[0];
  const targetPage = pageNumber ?? firstQuote?.pageNumber;
  const summaryParts = [
    title || 'Nguồn tài liệu',
    version !== undefined ? `Phiên bản ${version}` : '',
    locator || (targetPage ? `Trang ${targetPage}` : ''),
  ].filter(Boolean);
  return (
    <div className="question-evidence-box">
      <div className="question-evidence-head">
        <div className="question-evidence-meta">
          <strong>Bằng chứng nguồn:</strong>
          <span>{summaryParts.join(' · ')}</span>
          {accessScope === 'TEACHER_LIBRARY' && (
            <span className="badge info">Thư viện cá nhân (ẩn với học sinh)</span>
          )}
        </div>
        <button
          type="button"
          className="button small"
          onClick={() => onPreview(targetPage, firstQuote?.quote)}
        >
          Xem trang nguồn
        </button>
      </div>
      {quotes && quotes.length > 0 && (
        <ul className="question-evidence-quotes">
          {quotes.map((entry, idx) => (
            <li key={`${entry.statementLabel ?? ''}:${idx}`} className="question-evidence-item">
              <blockquote>
                {entry.statementLabel && <strong>Ý {entry.statementLabel}: </strong>}
                “{entry.quote}”
              </blockquote>
              <button
                type="button"
                className="button small"
                onClick={() => onPreview(entry.pageNumber ?? targetPage, entry.quote)}
              >
                {entry.pageNumber ? `Mở trang ${entry.pageNumber}` : 'Đối chiếu'}
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export function ClassSourcePreviewDialog({ request, onClose }: { request: SourcePreviewRequest | null; onClose(): void }) {
  const [snapshot, setSnapshot] = useState<{ key: string; data?: ClassSourcePreview; error?: string } | null>(null);
  const [page, setPage] = useState(1);
  const [retry, setRetry] = useState(0);
  const [viewMode, setViewMode] = useState<'extracted' | 'pdf'>('extracted');
  const [pdfState, setPdfState] = useState<{ key: string; url?: string; loading?: boolean; error?: string }>({ key: '' });
  const pdfUrlRef = useRef<string | null>(null);
  const key = request ? JSON.stringify(request) : '';

  useEffect(() => {
    let active = true;
    if (!request) { setSnapshot(null); setViewMode('extracted'); return; }
    setSnapshot(null);
    setViewMode('extracted');
    setPage(request.page ?? 1);
    void adapter.document.previewClassSource(request).then(data => {
      if (active) {
        setSnapshot({ key, data });
        if (data.format === 'PDF' && data.pages.length === 0) setViewMode('pdf');
      }
    }).catch(error => { if (active) setSnapshot({ key, error: error instanceof Error ? error.message : 'Chưa thể mở nguồn tài liệu.' }); });
    return () => { active = false; };
  }, [key, retry]);

  useEffect(() => {
    if (!request || viewMode !== 'pdf') return;
    const pdfKey = JSON.stringify([request.classId, request.documentId, request.version]);
    if (pdfState.key === pdfKey && (pdfState.url || pdfState.loading)) return;
    let active = true;
    setPdfState({ key: pdfKey, loading: true });
    const versionId = snapshot?.key === key ? snapshot.data?.versionId : undefined;
    void adapter.document.downloadClassDocument(request.classId, request.documentId, request.version, versionId)
      .then(({ blob }) => {
        const url = URL.createObjectURL(new Blob([blob], { type: 'application/pdf' }));
        if (!active) { URL.revokeObjectURL(url); return; }
        if (pdfUrlRef.current && pdfUrlRef.current !== url) URL.revokeObjectURL(pdfUrlRef.current);
        pdfUrlRef.current = url;
        setPdfState({ key: pdfKey, url });
      })
      .catch(err => {
        if (active) setPdfState({ key: pdfKey, error: err instanceof Error ? err.message : 'Chưa thể tải bản PDF gốc.' });
      });
    return () => { active = false; };
  }, [key, viewMode, snapshot]);

  useEffect(() => () => { if (pdfUrlRef.current) { URL.revokeObjectURL(pdfUrlRef.current); pdfUrlRef.current = null; } }, []);

  const current = snapshot?.key === key ? snapshot : null;
  const content = current?.data?.pages.find(p => p.pageNumber === page);
  const standaloneFormulas = content ? filterStandaloneFormulas(content.formulas, content.paragraphs) : [];
  const isPdf = !request?.format || request.format === 'PDF';
  return <Dialog open={Boolean(request)} title={request?.accessScope === 'TEACHER_LIBRARY' ? 'Đọc nguồn từ Thư viện cá nhân' : 'Đọc nguồn tài liệu của lớp'} onClose={onClose} className="class-source-preview">
    {!current ? <StatePanel busy title="Đang kiểm tra quyền đọc và phiên bản…"/> : current.error ? <StatePanel title="Nguồn tài liệu chưa khả dụng" message={current.error}><button className="button" onClick={() => setRetry(r => r + 1)}>Kiểm tra lại</button></StatePanel> : current.data ? <>
      <div className="source-preview-bar">
        <p><strong>{current.data.title}</strong> · Phiên bản {current.data.version}</p>
        {isPdf && (
          <div className="source-view-switch" role="group" aria-label="Chế độ xem tài liệu">
            <button type="button" className={`button small ${viewMode === 'extracted' ? 'primary' : 'secondary'}`} aria-pressed={viewMode === 'extracted'} onClick={() => setViewMode('extracted')}>Bản trích xuất</button>
            <button type="button" className={`button small ${viewMode === 'pdf' ? 'primary' : 'secondary'}`} aria-pressed={viewMode === 'pdf'} onClick={() => setViewMode('pdf')}>PDF gốc</button>
          </div>
        )}
      </div>
      {request?.highlightQuote && (
        <aside className="source-highlight-quote">
          <strong>Đoạn trích dẫn AI dùng làm bằng chứng:</strong>
          <blockquote>“{request.highlightQuote}”</blockquote>
        </aside>
      )}
      <label>Trang <select className="input" value={page} onChange={e => setPage(Number(e.target.value))}>{current.data.pages.map(p => <option key={p.pageNumber} value={p.pageNumber}>{p.pageNumber} · {p.title}</option>)}</select></label>
      {viewMode === 'pdf' && isPdf ? (
        pdfState.loading ? <StatePanel busy title="Đang tải tệp PDF gốc…"/> :
        pdfState.error ? <StatePanel title="Chưa thể hiển thị PDF gốc" message={pdfState.error}><button type="button" className="button" onClick={() => setViewMode('extracted')}>Quay lại bản trích xuất</button></StatePanel> :
        pdfState.url ? <iframe key={`${pdfState.url}#page=${page}`} src={`${pdfState.url}#page=${page}`} className="source-pdf-frame" title={`PDF gốc: ${current.data.title} (Trang ${page})`}/> : null
      ) : content ? <article className="card source-reading-page"><h3>{content.title}</h3><ReaderPageBlocks paragraphs={content.paragraphs} highlight={request?.highlightQuote}/>{standaloneFormulas.map((text, i) => <div className="source-formula" key={i}><MathText text={`$$${text}$$`}/></div>)}</article> : <StatePanel title="Không có nội dung ở vị trí này" message="Chọn một trang có trong phiên bản tài liệu."/>}
      <p className="muted">
        {request?.accessScope === 'TEACHER_LIBRARY'
          ? 'Tài liệu thuộc Thư viện cá nhân của bạn; chỉ bạn xem được để đối chiếu câu hỏi, học sinh không thấy.'
          : 'Nguồn được chia sẻ để đọc trong lớp. Việc quản lý tài liệu thuộc thư viện của chủ sở hữu.'}
      </p>
    </> : null}
  </Dialog>;
}
