'use client';

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import '../exam-studio.css';
import { errorMessage } from '@/lib/api/errors';
import { adapter } from '@/lib/data';
import {
  defaultSchoolYearLabel,
  type ExamExportArtifactKind,
  type ExamExportAudienceMode,
  type ExamExportJob,
  type ExamLatexLintResult,
  type ExamPaperHeader,
} from '@/lib/exam-studio';
import { ErrorNotice } from '@/components/ui';

type Props = {
  classId: string;
  activityId: string;
  versionId?: string;
  questionsForLint: Record<string, unknown>[];
  questionGroupsForLint?: Record<string, unknown>[];
  defaultHeader?: ExamPaperHeader;
  disabled?: boolean;
  disabledReason?: string;
};

const ARTIFACT_OPTIONS: { kind: ExamExportArtifactKind; label: string; note: string }[] = [
  { kind: 'exam_pdfs', label: 'Đề thi PDF theo từng mã đề', note: 'Mỗi mã đề một file De_101.pdf, De_102.pdf…' },
  { kind: 'merged_exam_pdf', label: 'File PDF gộp tất cả mã đề', note: 'Tiện gửi in một lượt toàn bộ mã đề.' },
  { kind: 'answer_table_pdf', label: 'Bảng đáp án tổng hợp', note: 'Đáp án A/B/C/D, Đúng/Sai và Trả lời ngắn.' },
  { kind: 'solutions_pdf', label: 'Hướng dẫn giải chi tiết', note: 'Kèm trích dẫn nguồn theo chế độ bảo mật đã chọn.' },
  { kind: 'bubble_sheet_pdf', label: 'Phiếu tô THPT 2025 (TikZ)', note: '3 phần chuẩn: A/B/C/D, Đúng/Sai a–d, ô 4 ký tự.' },
  { kind: 'matrix_pdf', label: 'Ma trận & Đặc tả đề thi', note: 'Bảng phân bổ mức độ Biết / Hiểu / Vận dụng.' },
  { kind: 'tex_source_zip', label: 'Mã nguồn LaTeX (.tex.zip)', note: 'Chỉnh sửa thêm hoặc biên dịch lại trên Overleaf.' },
];

const STATUS_LABELS: Record<ExamExportJob['status'], string> = {
  QUEUED: 'Đang chờ biên dịch',
  RUNNING: 'Đang chạy XeLaTeX',
  COMPLETED: 'Hoàn tất',
  FAILED: 'Biên dịch lỗi',
};

function formatBytes(size: number): string {
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / (1024 * 1024)).toFixed(1)} MB`;
}

export function ExamPdfExportPanel({
  classId,
  activityId,
  versionId,
  questionsForLint,
  questionGroupsForLint = [],
  defaultHeader,
  disabled = false,
  disabledReason,
}: Props) {
  const [formPreset, setFormPreset] = useState<'1' | '2' | '4' | 'custom'>('4');
  const [customCodes, setCustomCodes] = useState('101, 102, 103, 104');
  const [seedText, setSeedText] = useState('');
  const [audienceMode, setAudienceMode] = useState<ExamExportAudienceMode>('STUDENT_SAFE');
  const [sortByDifficulty, setSortByDifficulty] = useState(false);
  const [artifacts, setArtifacts] = useState<ExamExportArtifactKind[]>([
    'exam_pdfs',
    'merged_exam_pdf',
    'answer_table_pdf',
    'solutions_pdf',
    'bubble_sheet_pdf',
    'matrix_pdf',
    'tex_source_zip',
  ]);
  const [headerOverride, setHeaderOverride] = useState<ExamPaperHeader>(() => ({
    departmentName: defaultHeader?.departmentName ?? '',
    schoolName: defaultHeader?.schoolName ?? '',
    examName: defaultHeader?.examName ?? '',
    subjectName: defaultHeader?.subjectName ?? '',
    schoolYear: defaultHeader?.schoolYear ?? defaultSchoolYearLabel(),
    durationMinutes: defaultHeader?.durationMinutes,
  }));
  const [jobs, setJobs] = useState<ExamExportJob[]>([]);
  const [loadingJobs, setLoadingJobs] = useState(false);
  const [lintResult, setLintResult] = useState<ExamLatexLintResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [downloadingId, setDownloadingId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const alive = useRef(true);

  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; };
  }, []);

  const formCodes = useMemo(() => {
    if (formPreset === '1') return ['101'];
    if (formPreset === '2') return ['101', '102'];
    if (formPreset === '4') return ['101', '102', '103', '104'];
    return customCodes
      .split(/[,\s;]+/)
      .map(c => c.trim())
      .filter(Boolean)
      .slice(0, 8);
  }, [formPreset, customCodes]);

  const invalidFormCodes = useMemo(() => {
    if (!formCodes.length || new Set(formCodes).size !== formCodes.length) return true;
    return formCodes.some(c => !/^[A-Za-z0-9_-]{1,12}$/.test(c));
  }, [formCodes]);

  const loadExports = useCallback(async (signal?: AbortSignal) => {
    if (!adapter.examExport || !activityId || !versionId) return;
    setLoadingJobs(true);
    try {
      const items = await adapter.examExport.listExports({ classId, activityId, versionId, signal });
      if (alive.current && !signal?.aborted) setJobs(items);
    } catch (err) {
      if (alive.current && !signal?.aborted) setError(errorMessage(err));
    } finally {
      if (alive.current && !signal?.aborted) setLoadingJobs(false);
    }
  }, [classId, activityId, versionId]);

  useEffect(() => {
    const controller = new AbortController();
    void loadExports(controller.signal);
    return () => controller.abort();
  }, [loadExports]);

  const pendingJobIds = useMemo(
    () => jobs.filter(j => j.status === 'QUEUED' || j.status === 'RUNNING').map(j => j.id),
    [jobs],
  );

  useEffect(() => {
    if (!pendingJobIds.length || !adapter.examExport) return;
    const exportPort = adapter.examExport;
    const controller = new AbortController();
    const timer = setTimeout(() => {
      void Promise.all(
        pendingJobIds.map(exportId => exportPort.getExport({ classId, exportId, signal: controller.signal })),
      ).then(updated => {
        if (!alive.current || controller.signal.aborted) return;
        const map = new Map(updated.map(j => [j.id, j]));
        setJobs(prev => prev.map(item => map.get(item.id) ?? item));
      }).catch(() => undefined);
    }, 2500);
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [classId, pendingJobIds]);

  if (!adapter.examExport) {
    return <p className="notice warning">Chức năng xuất đề LaTeX / PDF hiện chưa khả dụng trong bộ chuyển đổi dữ liệu này.</p>;
  }

  const exportPort = adapter.examExport;

  function toggleArtifact(kind: ExamExportArtifactKind) {
    setArtifacts(prev =>
      prev.includes(kind)
        ? (prev.length > 1 ? prev.filter(k => k !== kind) : prev)
        : [...prev, kind],
    );
  }

  async function runLint() {
    if (busy || !questionsForLint.length) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const result = await exportPort.lintLatex({
        classId,
        questions: questionsForLint,
        questionGroups: questionGroupsForLint,
      });
      if (!alive.current) return;
      setLintResult(result);
      if (result.valid) setNotice('Cú pháp LaTeX hợp lệ trên toàn bộ câu hỏi.');
    } catch (err) {
      if (alive.current) setError(errorMessage(err));
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  async function startExport() {
    if (busy || disabled || !versionId || invalidFormCodes || !artifacts.length) return;
    const parsedSeed = seedText.trim() ? Number(seedText.trim()) : undefined;
    if (parsedSeed !== undefined && (!Number.isInteger(parsedSeed) || parsedSeed < 0 || parsedSeed > 2147483647)) {
      setError('Seed trộn đề phải là số nguyên không âm.');
      return;
    }
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const created = await exportPort.createExport({
        classId,
        activityId,
        versionId,
        formCodes,
        ...(parsedSeed !== undefined ? { seed: parsedSeed } : {}),
        audienceMode,
        artifacts,
        sortByDifficulty,
        headerOverride,
      });
      if (!alive.current) return;
      setJobs(prev => [created, ...prev.filter(j => j.id !== created.id)]);
      setNotice('Đã đưa yêu cầu xuất đề PDF LaTeX vào hàng đợi biên dịch.');
    } catch (err) {
      if (alive.current) setError(errorMessage(err));
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  async function openOrDownloadFile(exportId: string, fileId: string, previewPdf: boolean) {
    if (downloadingId) return;
    setDownloadingId(`${exportId}:${fileId}`);
    setError(null);
    try {
      const { blob, filename, mimeType } = await exportPort.downloadExportFile({ classId, exportId, fileId });
      const url = URL.createObjectURL(blob);
      if (previewPdf && mimeType === 'application/pdf') {
        window.open(url, '_blank', 'noopener,noreferrer');
        setTimeout(() => URL.revokeObjectURL(url), 60_000);
      } else {
        const anchor = document.createElement('a');
        anchor.href = url;
        anchor.download = filename;
        document.body.appendChild(anchor);
        anchor.click();
        anchor.remove();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      }
    } catch (err) {
      if (alive.current) setError(errorMessage(err));
    } finally {
      if (alive.current) setDownloadingId(null);
    }
  }

  return (
    <section className="exam-export-panel">
      <div className="section-heading">
        <div>
          <h3>Xuất đề thi PDF chuẩn THPT &amp; Mã nguồn LaTeX (XeLaTeX)</h3>
          <p className="muted">Sinh tối đa 8 mã đề đảo tự động từ một nguồn chân lý duy nhất, kèm đáp án, lời giải và phiếu tô TikZ.</p>
        </div>
        <div className="actions">
          <button
            type="button"
            className="button"
            disabled={busy || !questionsForLint.length}
            onClick={() => void runLint()}
          >
            Kiểm tra cú pháp LaTeX
          </button>
          <button
            type="button"
            className="button"
            disabled={loadingJobs}
            onClick={() => void loadExports()}
          >
            Làm mới trạng thái
          </button>
        </div>
      </div>

      {!versionId && (
        <p className="notice warning">Chưa xác định phiên bản đề (`versionId`). Hãy lưu hoặc xuất đề sang Learning trước khi biên dịch PDF.</p>
      )}
      {disabled && disabledReason && <p className="notice warning">{disabledReason}</p>}
      <ErrorNotice message={error} />
      {notice && <p className="notice" role="status">{notice}</p>}

      {lintResult && !lintResult.valid && (
        <div className="notice warning" role="alert">
          <strong>Phát hiện {lintResult.errors.length} lỗi cú pháp LaTeX / lệnh bị chặn:</strong>
          <ul>
            {lintResult.errors.map((err, idx) => (
              <li key={`${err.questionId}:${err.field}:${idx}`}>
                {err.questionId ? `Câu ${err.questionId} (${err.field}): ` : `${err.field}: `}
                {err.detail}
                {err.offendingToken ? ` [${err.offendingToken}]` : ''}
              </li>
            ))}
          </ul>
        </div>
      )}

      <div className="exam-fields-grid">
        <label>
          Số mã đề trộn tự động
          <select className="input" value={formPreset} onChange={e => setFormPreset(e.target.value as '1' | '2' | '4' | 'custom')}>
            <option value="1">1 mã đề (101)</option>
            <option value="2">2 mã đề (101, 102)</option>
            <option value="4">4 mã đề chuẩn THPT (101–104)</option>
            <option value="custom">Tùy chỉnh mã đề…</option>
          </select>
        </label>
        {formPreset === 'custom' && (
          <label>
            Danh sách mã đề (tối đa 8 mã)
            <input
              className="input"
              value={customCodes}
              placeholder="Ví dụ: 101, 102, 103, 104"
              onChange={e => setCustomCodes(e.target.value)}
            />
          </label>
        )}
        <label>
          Seed trộn đề (tùy chọn)
          <input
            className="input"
            type="number"
            min={0}
            value={seedText}
            placeholder="Để trống = tạo ngẫu nhiên"
            onChange={e => setSeedText(e.target.value)}
          />
        </label>
        <label>
          Chế độ nguồn trích dẫn (Quy tắc B6/B7)
          <select className="input" value={audienceMode} onChange={e => setAudienceMode(e.target.value as ExamExportAudienceMode)}>
            <option value="STUDENT_SAFE">An toàn cho Học sinh (STUDENT_SAFE — ẩn nguồn Thư viện riêng)</option>
            <option value="TEACHER_FULL">Bản Giáo viên (TEACHER_FULL — giữ đủ nguồn tham khảo)</option>
          </select>
        </label>
      </div>

      <label className="exam-artifact-check">
        <input
          type="checkbox"
          checked={sortByDifficulty}
          onChange={e => setSortByDifficulty(e.target.checked)}
        />
        <span>Sắp xếp câu hỏi từ Biết → Hiểu → Vận dụng trong từng phần thi trước khi trộn</span>
      </label>

      <details>
        <summary>Tùy chỉnh tiêu đề hành chính trên giấy thi PDF</summary>
        <div className="exam-fields-grid">
          <label>
            Sở GD&amp;ĐT
            <input
              className="input"
              value={headerOverride.departmentName ?? ''}
              placeholder="Ví dụ: SỞ GD&ĐT TP. HÀ NỘI"
              onChange={e => setHeaderOverride(h => ({ ...h, departmentName: e.target.value }))}
            />
          </label>
          <label>
            Trường THPT
            <input
              className="input"
              value={headerOverride.schoolName ?? ''}
              placeholder="Ví dụ: TRƯỜNG THPT CHU VĂN AN"
              onChange={e => setHeaderOverride(h => ({ ...h, schoolName: e.target.value }))}
            />
          </label>
          <label>
            Tên kỳ thi
            <input
              className="input"
              value={headerOverride.examName ?? ''}
              placeholder="Ví dụ: ĐỀ THI THỬ TỐT NGHIỆP THPT"
              onChange={e => setHeaderOverride(h => ({ ...h, examName: e.target.value }))}
            />
          </label>
          <label>
            Môn thi
            <input
              className="input"
              value={headerOverride.subjectName ?? ''}
              placeholder="Ví dụ: TOÁN"
              onChange={e => setHeaderOverride(h => ({ ...h, subjectName: e.target.value }))}
            />
          </label>
          <label>
            Năm học
            <input
              className="input"
              value={headerOverride.schoolYear ?? ''}
              onChange={e => setHeaderOverride(h => ({ ...h, schoolYear: e.target.value }))}
            />
          </label>
        </div>
      </details>

      <div>
        <p><strong>Tệp cần xuất:</strong></p>
        <div className="exam-artifact-grid">
          {ARTIFACT_OPTIONS.map(opt => (
            <label key={opt.kind} className="exam-artifact-check">
              <input
                type="checkbox"
                checked={artifacts.includes(opt.kind)}
                onChange={() => toggleArtifact(opt.kind)}
              />
              <span>
                <strong>{opt.label}</strong>
                <br />
                <small className="muted">{opt.note}</small>
              </span>
            </label>
          ))}
        </div>
      </div>

      <div className="actions">
        <button
          type="button"
          className="button primary"
          disabled={busy || disabled || !versionId || invalidFormCodes || !artifacts.length}
          onClick={() => void startExport()}
        >
          {busy ? 'Đang gửi yêu cầu xuất PDF…' : `Tạo gói xuất bản (${formCodes.join(', ')})`}
        </button>
      </div>

      <div className="exam-file-list">
        <h4>Lịch sử tác vụ xuất đề phiên bản này ({jobs.length})</h4>
        {!jobs.length && <p className="muted">Chưa có bản xuất PDF/LaTeX nào cho phiên bản đề hiện tại.</p>}
        {jobs.map(job => (
          <article key={job.id} className="card exam-studio-card">
            <div className="exam-draft-header">
              <div>
                <strong>Mã đề: {job.config.formCodes.join(', ')}</strong>
                <p className="muted">
                  Chế độ: {job.config.audienceMode === 'STUDENT_SAFE' ? 'An toàn học sinh' : 'Giáo viên đầy đủ'} · Seed: {job.config.seed}
                </p>
              </div>
              <span className={`badge ${job.status === 'COMPLETED' ? 'success' : job.status === 'FAILED' ? 'danger' : 'warning'}`}>
                {STATUS_LABELS[job.status]}
              </span>
            </div>

            {job.status === 'FAILED' && (
              <div className="notice warning" role="alert">
                <strong>Biên dịch thất bại ({job.errorCode ?? 'LATEX_COMPILE_FAILED'})</strong>
                {job.compileErrors.length > 0 && (
                  <ul>
                    {job.compileErrors.map((err, idx) => (
                      <li key={idx}>
                        {err.artifact ? `[${err.artifact}] ` : ''}
                        {err.questionId ? `Câu ${err.questionId} ` : ''}
                        {err.line ? `(dòng ${err.line}) ` : ''}: {err.message}
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            )}

            {job.files.length > 0 && (
              <div className="exam-file-list">
                {job.files.map(file => {
                  const dlKey = `${job.id}:${file.fileId}`;
                  return (
                    <div key={file.fileId} className="exam-file-row">
                      <div>
                        <strong>{file.filename}</strong>
                        <p className="muted">
                          {formatBytes(file.sizeBytes)}
                          {file.pageCount > 0 ? ` · ${file.pageCount} trang` : ''}
                          {file.formCode ? ` · Mã ${file.formCode}` : ''}
                        </p>
                      </div>
                      <div className="actions">
                        {file.mimeType === 'application/pdf' && (
                          <button
                            type="button"
                            className="button small"
                            disabled={downloadingId !== null}
                            onClick={() => void openOrDownloadFile(job.id, file.fileId, true)}
                          >
                            {downloadingId === dlKey ? 'Đang mở…' : 'Xem trước PDF'}
                          </button>
                        )}
                        <button
                          type="button"
                          className="button small primary"
                          disabled={downloadingId !== null}
                          onClick={() => void openOrDownloadFile(job.id, file.fileId, false)}
                        >
                          {downloadingId === dlKey ? 'Đang tải…' : 'Tải xuống'}
                        </button>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </article>
        ))}
      </div>
    </section>
  );
}
