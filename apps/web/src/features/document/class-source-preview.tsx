'use client';
import { useEffect, useState } from 'react';
import { adapter } from '@/lib/data';
import type { ClassSourcePreview } from '@/lib/document-preview';
import { Dialog, StatePanel } from '@/components/ui';
import './class-source-preview.css';
export type SourcePreviewRequest = { classId: string; documentId: string; version?: number; versionId?: string; page?: number };
export function ClassSourcePreviewDialog({ request, onClose }: { request: SourcePreviewRequest | null; onClose(): void }) {
  const [snapshot, setSnapshot] = useState<{ key: string; data?: ClassSourcePreview; error?: string } | null>(null);
  const [pdf, setPdf] = useState<{ key: string; url?: string; error?: string } | null>(null);
  const [page, setPage] = useState(1);
  const [retry, setRetry] = useState(0);
  const key = request ? JSON.stringify(request) : '';
  useEffect(() => {
    let active = true;
    let objectUrl: string | undefined;
    if (!request) { setSnapshot(null); return; }
    setSnapshot(null);
    setPdf(null);
    setPage(request.page ?? 1);
    void adapter.document.previewClassSource(request).then(data => {
      if (!active) return;
      setSnapshot({ key, data });
      if (data.format === 'PDF' && !data.pages.length) {
        const download = adapter.document.downloadClassDocument;
        if (!download) { setPdf({ key, error: 'Chưa có quyền tải bản xem trước PDF.' }); return; }
        void download(request.classId, request.documentId, data.version, request.versionId ?? data.versionId).then(({ blob }) => {
          objectUrl = URL.createObjectURL(blob);
          if (active) setPdf({ key, url: objectUrl });
          else URL.revokeObjectURL(objectUrl);
        }).catch(error => {
          if (active) setPdf({ key, error: error instanceof Error ? error.message : 'Chưa thể mở PDF.' });
        });
      }
    }).catch(error => { if (active) setSnapshot({ key, error: error instanceof Error ? error.message : 'Chưa thể mở nguồn tài liệu.' }); });
    return () => { active = false; if (objectUrl) URL.revokeObjectURL(objectUrl); };
  }, [key, retry]);
  const current = snapshot?.key === key ? snapshot : null;
  const content = current?.data?.pages.find(p => p.pageNumber === page);
  return <Dialog open={Boolean(request)} title="Đọc nguồn tài liệu của lớp" onClose={onClose} className="class-source-preview">
    {!current ? <StatePanel busy title="Đang kiểm tra quyền đọc và phiên bản…"/> : current.error ? <StatePanel title="Nguồn tài liệu chưa khả dụng" message={current.error}><button className="button" onClick={() => setRetry(r => r + 1)}>Kiểm tra lại</button></StatePanel> : current.data ? <>
      <p><strong>{current.data.title}</strong> · Phiên bản {current.data.version}</p>
      {current.data.pages.length > 0 && <label>Trang <select className="input" value={page} onChange={e => setPage(Number(e.target.value))}>{current.data.pages.map(p => <option key={p.pageNumber} value={p.pageNumber}>{p.pageNumber} · {p.title}</option>)}</select></label>}
      {current.data.format === 'PDF' && !current.data.pages.length ? (
        pdf?.key === key && pdf.url
          ? <iframe title={`${current.data.title} · trang ${page}`} src={`${pdf.url}#page=${page}`} style={{ width: '100%', minHeight: '65vh', border: 0 }} />
          : <StatePanel busy={!pdf?.error} title={pdf?.error ? 'PDF chưa khả dụng' : 'Đang tải bản PDF được cấp quyền…'} message={pdf?.error} />
      ) : content ? <article className="card source-reading-page"><h3>{content.title}</h3>{content.paragraphs.map((text, i) => <p key={i}>{text}</p>)}{content.formulas?.map((text, i) => <p className="source-formula" key={i}>{text}</p>)}</article> : <StatePanel title="Không có nội dung ở vị trí này" message="Chọn một trang có trong phiên bản tài liệu."/>}
      <p className="muted">Nguồn được chia sẻ để đọc trong lớp. Việc quản lý tài liệu thuộc thư viện của chủ sở hữu.</p>
    </> : null}
  </Dialog>;
}
