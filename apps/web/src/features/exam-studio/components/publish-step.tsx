'use client';

import { useMemo, useState } from 'react';
import Link from 'next/link';
import type { ExamDraftItem, ExamPaperExportReceipt, ExamPaperHeader } from '@/lib/exam-studio';
import { ExamPdfExportPanel } from './exam-pdf-export-panel';

type Props = {
  classId: string;
  drafts: ExamDraftItem[];
  defaultTitle: string;
  defaultDurationMinutes: number;
  defaultHeader: ExamPaperHeader;
  receipt: ExamPaperExportReceipt | null;
  busy: boolean;
  onExportPaper(input: {
    targetKind: 'ASSESSMENT' | 'PRACTICE';
    title: string;
    topic: string;
    code: string;
    durationMinutes: number;
    formIndex?: number;
  }): void;
  onBackToReview(): void;
};

export function PublishStep({
  classId,
  drafts,
  defaultTitle,
  defaultDurationMinutes,
  defaultHeader,
  receipt,
  busy,
  onExportPaper,
  onBackToReview,
}: Props) {
  const [targetKind, setTargetKind] = useState<'ASSESSMENT' | 'PRACTICE'>('ASSESSMENT');
  const [title, setTitle] = useState(defaultTitle);
  const [code, setCode] = useState('');
  const [topic, setTopic] = useState(defaultHeader.subjectName ?? '');
  const [durationMinutes, setDurationMinutes] = useState(defaultDurationMinutes);

  const approvedDrafts = useMemo(
    () => drafts.filter(d => (d.status === 'ACCEPTED' || d.status === 'EDITED_ACCEPTED' || d.status === 'EXPORTED') && d.item !== null),
    [drafts],
  );

  const availableForms = useMemo(
    () => [...new Set(approvedDrafts.map(d => d.formIndex ?? 1))].sort((a, b) => a - b),
    [approvedDrafts],
  );
  const [formIndex, setFormIndex] = useState<number>(() => availableForms[0] ?? 1);
  const activeFormIndex = availableForms.includes(formIndex) ? formIndex : (availableForms[0] ?? 1);
  const selectedApprovedDrafts = useMemo(
    () => availableForms.length > 1
      ? approvedDrafts.filter(d => (d.formIndex ?? 1) === activeFormIndex)
      : approvedDrafts,
    [approvedDrafts, availableForms.length, activeFormIndex],
  );

  const totalPoints = useMemo(
    () => Math.round(selectedApprovedDrafts.reduce((sum, d) => sum + (d.points ?? 1), 0) * 100) / 100,
    [selectedApprovedDrafts],
  );

  const questionsForLint = useMemo(
    () =>
      selectedApprovedDrafts.map(d => ({
        id: d.id,
        type: d.item?.type === 'true_false_4' ? 'true_false' : d.item?.type,
        prompt: String(d.item?.stem ?? d.item?.context ?? d.item?.prompt ?? ''),
        explanation: String(d.item?.explanation ?? ''),
        rubric: String(d.item?.rubric ?? ''),
      })),
    [selectedApprovedDrafts],
  );

  return (
    <div className="exam-studio-grid-2">
      <section className="card exam-studio-card">
        <div className="section-heading">
          <div>
            <h2>1. Xuất đề sang Learning (Thi Online)</h2>
            <p className="muted">Lưu bộ {selectedApprovedDrafts.length} câu đã duyệt ({totalPoints} điểm) thành một bản nháp bất biến trong Learning.</p>
          </div>
          <button type="button" className="button small" onClick={onBackToReview}>
            ← Quay lại rà soát
          </button>
        </div>

        <div className="exam-fields-grid">
          {availableForms.length > 1 && (
            <label>
              Mã đề song song cần xuất (P0-7)
              <select
                className="input"
                value={activeFormIndex}
                disabled={Boolean(receipt)}
                onChange={e => setFormIndex(Number(e.target.value))}
              >
                {availableForms.map(idx => (
                  <option key={idx} value={idx}>
                    Đề số {idx} ({approvedDrafts.filter(d => (d.formIndex ?? 1) === idx).length} câu)
                  </option>
                ))}
              </select>
            </label>
          )}
          <label>
            Đích xuất trong Learning
            <select
              className="input"
              value={targetKind}
              disabled={Boolean(receipt)}
              onChange={e => setTargetKind(e.target.value as 'ASSESSMENT' | 'PRACTICE')}
            >
              <option value="ASSESSMENT">Kiểm tra chính thức (Assessment — quy trình phê duyệt D1/D6)</option>
              <option value="PRACTICE">Luyện tập (Practice — học sinh tự luyện + gợi ý Lumi)</option>
            </select>
          </label>
          <label>
            Tên đề thi / Hoạt động *
            <input
              className="input"
              value={title}
              disabled={Boolean(receipt)}
              placeholder="Ví dụ: Đề thi thử THPT Quốc gia số 1"
              onChange={e => setTitle(e.target.value)}
            />
          </label>
          <label>
            Mã đề gốc / Ký hiệu
            <input
              className="input"
              maxLength={64}
              value={code}
              disabled={Boolean(receipt)}
              placeholder="Ví dụ: THPT-01"
              onChange={e => setCode(e.target.value)}
            />
          </label>
          <label>
            Chủ đề
            <input
              className="input"
              maxLength={200}
              value={topic}
              disabled={Boolean(receipt)}
              placeholder="Ví dụ: Tổng ôn học kỳ"
              onChange={e => setTopic(e.target.value)}
            />
          </label>
          <label>
            Thời lượng làm bài (phút)
            <input
              className="input"
              type="number"
              min={5}
              max={600}
              value={durationMinutes}
              disabled={Boolean(receipt)}
              onChange={e => setDurationMinutes(Math.max(5, Number(e.target.value) || 50))}
            />
          </label>
        </div>

        <div className="actions">
          <button
            type="button"
            className="button primary"
            disabled={busy || !selectedApprovedDrafts.length || !title.trim() || Boolean(receipt)}
            onClick={() => onExportPaper({
              targetKind,
              title: title.trim(),
              topic: topic.trim(),
              code: code.trim(),
              durationMinutes,
              ...(availableForms.length > 1 ? { formIndex: activeFormIndex } : {}),
            })}
          >
            {busy ? 'Đang xuất sang Learning…' : receipt ? 'Đã xuất sang Learning' : `Xuất ${selectedApprovedDrafts.length} câu sang Learning`}
          </button>
        </div>

        {receipt && (
          <div className="notice" role="status">
            <strong>Xuất thành công sang Learning ({receipt.targetKind})!</strong>
            <p>
              Đã đồng bộ {receipt.questionCount} câu hỏi vào phiên bản đề {receipt.versionId}.
              {receipt.targetKind === 'ASSESSMENT'
                ? ' Tiếp theo bạn có thể cài đặt giờ mở/đóng đề và gửi giáo viên chính phê duyệt công bố.'
                : ' Tiếp theo bạn có thể kiểm tra và công bố bài luyện tập cho lớp.'}
            </p>
            {receipt.editHref && (
              <div className="actions">
                <Link className="button primary" href={receipt.editHref}>
                  Mở trình cấu hình &amp; công bố trong Learning →
                </Link>
              </div>
            )}
          </div>
        )}
      </section>

      <section className="card exam-studio-card">
        <h2>2. Xuất đề PDF chuẩn THPT &amp; Mã nguồn LaTeX</h2>
        {receipt ? (
          <ExamPdfExportPanel
            classId={classId}
            activityId={receipt.activityId}
            versionId={receipt.versionId}
            questionsForLint={questionsForLint}
            defaultHeader={{ ...defaultHeader, examName: title || defaultHeader.examName, durationMinutes }}
          />
        ) : (
          <p className="notice">
            Sau khi bấm <strong>Xuất câu sang Learning</strong> ở cột bên trái, hệ thống sẽ tạo phiên bản đề bất biến để mở khóa xuất PDF nhiều mã đề và mã nguồn LaTeX.
          </p>
        )}
      </section>
    </div>
  );
}
