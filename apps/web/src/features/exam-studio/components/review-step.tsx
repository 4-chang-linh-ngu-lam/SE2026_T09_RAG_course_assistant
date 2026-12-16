'use client';

import { useMemo, useState } from 'react';
import {
  isValidThpt4CharNumeric,
  QUIZ_FLAG_LABELS,
  QUIZ_LEVEL_LABELS,
  QUIZ_REJECT_REASON_LABELS,
  type EvidenceQuote,
  type QuizDraftStatus,
  type QuizRejectReason,
} from '@/lib/domain';
import type { ExamDraftItem, ExamQuizJob, ExamQuizSource } from '@/lib/exam-studio';
import { QuestionEvidenceBox, type SourcePreviewRequest } from '@/features/document/class-source-preview';
import { MathText } from '@/components/math-text';
import { QuestionBlocks } from '@/components/question-blocks';
import { VisualBlockEditor } from '@/components/visual-block-editor';
import { asQuestionBlocks, draftOptionRefs, dropDraftOptionRef, type OptionRef } from '@/lib/question-blocks';
import { hasMath } from '@/lib/math-text';
import {
  buildEditedItemPayload,
  initDraftEditState,
  validateDraftEditState,
  type DraftEditState,
} from '../review-edit';

type Props = {
  classId: string;
  job: ExamQuizJob;
  drafts: ExamDraftItem[];
  sources: ExamQuizSource[];
  busy: boolean;
  onCancelJob(): void;
  onRefresh(): void;
  onReviewBatchAccept(draftIds: string[]): void;
  onReviewDraft(draftId: string, decision: 'accept' | 'edit' | 'reject' | 'regenerate', opts?: { reason?: string; editedItem?: Record<string, unknown> }): Promise<boolean> | void;
  onRegenerateDraft(draftId: string, instruction?: string): void;
  onRegenerateCell(rowIndex: number, instruction?: string): void;
  onPreviewSource(req: SourcePreviewRequest): void;
  onProceedToPublish(): void;
};

const WARNING_LABELS: Record<string, string> = {
  blueprint_shortages: 'Một số ô ma trận chưa đủ nguồn để sinh đủ số câu yêu cầu.',
  key_distribution_skewed: 'Phân bổ đáp án A/B/C/D bị lệch >45% về một chữ cái.',
  possible_answer_leakage: 'Có dấu hiệu câu phần sau làm lộ đáp án câu trước.',
  cross_part_fact_overlap: 'Phát hiện trùng ý kiến thức giữa các phần thi.',
  latex_math_syntax_issues: 'Có công thức máy in đề không đọc được (sai cú pháp, lệnh ngoài danh sách hoặc ký hiệu ngoài $…$); cần sửa trước khi xuất PDF.',
  thpt_4char_numeric_issues: 'Có câu Phần III vượt quá định dạng 4 ký tự (-, 0–9).',
  trivial_true_false_pairs: 'Có câu Đúng/Sai chứa cặp mệnh đề chỉ thêm/bỏ từ phủ định máy móc.',
  visual_requested_missing: 'Có câu hỏi ở hàng ma trận yêu cầu hình minh họa nhưng AI chưa dựng được hình phù hợp (đã chuyển sang rà soát kỹ).',
};

const DRAFT_STATUS_BADGE: Record<QuizDraftStatus, { label: string; tone: string }> = {
  GENERATED: { label: 'Mới sinh', tone: '' },
  PASSED: { label: 'Đạt kiểm tra tự động (chờ GV duyệt)', tone: 'info' },
  FLAGGED: { label: 'Cần kiểm tra kỹ', tone: 'warning' },
  REJECTED_AUTO: { label: 'AI tự loại', tone: 'danger' },
  ACCEPTED: { label: 'Giáo viên đã duyệt', tone: 'success' },
  EDITED_ACCEPTED: { label: 'Đã sửa & duyệt', tone: 'success' },
  REJECTED: { label: 'Đã từ chối', tone: 'danger' },
  REGENERATE: { label: 'Chờ sinh lại', tone: 'warning' },
  EXPORT_PENDING: { label: 'Đang xuất', tone: 'info' },
  EXPORTED: { label: 'Đã xuất Learning', tone: 'success' },
  BLOCKED: { label: 'Nguồn bị thu hồi', tone: 'danger' },
};

function draftPrompt(draft: ExamDraftItem): string {
  const item = draft.item;
  if (item) return String(item.stem ?? item.context ?? item.prompt ?? '');
  if (draft.status === 'REJECTED_AUTO') {
    return '(AI tự loại vì chưa tạo được câu hỏi đạt chuẩn kiểm chứng cho vị trí này — bấm "Sinh lại" để tạo câu mới)';
  }
  if (draft.status === 'REGENERATE') {
    return '(Đang chờ sinh lại câu hỏi cho vị trí này)';
  }
  return '(Tài liệu nguồn của câu này không còn quyền truy cập)';
}

function draftEvidence(item: Record<string, unknown> | null, sources: ExamQuizSource[]) {
  if (!item) return null;
  const rawEvidence: Record<string, unknown>[] = [];
  if (Array.isArray(item.evidence)) {
    for (const e of item.evidence) if (e && typeof e === 'object') rawEvidence.push(e as Record<string, unknown>);
  }
  if (Array.isArray(item.statements)) {
    for (const s of item.statements) {
      if (s && typeof s === 'object' && Array.isArray((s as Record<string, unknown>).evidence)) {
        for (const e of (s as Record<string, unknown>).evidence as unknown[]) {
          if (e && typeof e === 'object') rawEvidence.push(e as Record<string, unknown>);
        }
      }
    }
  }
  if (!rawEvidence.length) return null;
  const firstSourceId = String(rawEvidence[0].source_id ?? '');
  const matched = sources.find(s => s.sourceId === firstSourceId || s.documentVersionId === firstSourceId);
  const quotes: EvidenceQuote[] = rawEvidence
    .map(ev => {
      const spans = Array.isArray(ev.source_spans) ? ev.source_spans : [];
      const firstPage = spans.find(sp => sp && typeof sp === 'object' && typeof (sp as Record<string, unknown>).page === 'number') as Record<string, unknown> | undefined;
      return {
        quote: String(ev.quote ?? '').trim(),
        ...(firstPage ? { pageNumber: Number(firstPage.page) } : {}),
      };
    })
    .filter(q => q.quote.length > 0);
  if (!matched && !quotes.length) return null;
  return { source: matched, quotes };
}

/** Options of the draft being edited, as refs a figure can be bound to (answer:i / distractor:i). */
function editOptionRefs(state: DraftEditState): OptionRef[] {
  return draftOptionRefs({
    type: String(state.qtype),
    correct_answer: state.correctAnswer,
    correct_answers: state.correctAnswers,
    distractors: state.distractors,
  });
}

/** Removing an option also removes its figure and renumbers the later options' figures. */
function withoutOptionFigure(
  state: DraftEditState,
  kind: 'answer' | 'distractor',
  index: number,
): Partial<DraftEditState> {
  const blocks = dropDraftOptionRef(state.blocks, kind, index);
  if (blocks.length === state.blocks.length && blocks.every((b, i) => b === state.blocks[i])) return {};
  return { blocks, blocksModified: true, hasBlocks: blocks.length > 0 };
}

export function ReviewStep({
  classId,
  job,
  drafts,
  sources,
  busy,
  onCancelJob,
  onRefresh,
  onReviewBatchAccept,
  onReviewDraft,
  onRegenerateDraft,
  onRegenerateCell,
  onPreviewSource,
  onProceedToPublish,
}: Props) {
  const [sectionFilter, setSectionFilter] = useState('ALL');
  const [statusFilter, setStatusFilter] = useState('ALL');
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editState, setEditState] = useState<DraftEditState | null>(null);
  const [regenId, setRegenId] = useState<string | null>(null);
  const [regenNote, setRegenNote] = useState('');
  const [rejectId, setRejectId] = useState<string | null>(null);
  const [rejectReason, setRejectReason] = useState<QuizRejectReason | ''>('');
  const [cellRowIndex, setCellRowIndex] = useState<number | ''>('');
  const [cellInstruction, setCellInstruction] = useState('');

  const sectionsPresent = useMemo(
    () => [...new Set(drafts.map(d => d.sectionKey).filter((s): s is string => Boolean(s)))],
    [drafts],
  );
  const rowIndicesPresent = useMemo(
    () => [...new Set(drafts.map(d => d.rowIndex).filter((n): n is number => typeof n === 'number'))].sort((a, b) => a - b),
    [drafts],
  );
  const passedIds = useMemo(
    () => drafts.filter(d => d.status === 'PASSED' && d.item !== null).map(d => d.id),
    [drafts],
  );
  const approvedCount = useMemo(
    () => drafts.filter(d => d.status === 'ACCEPTED' || d.status === 'EDITED_ACCEPTED' || d.status === 'EXPORTED').length,
    [drafts],
  );

  const visibleDrafts = useMemo(
    () =>
      drafts.filter(d => {
        if (sectionFilter !== 'ALL' && d.sectionKey !== sectionFilter) return false;
        if (statusFilter === 'APPROVED') {
          return d.status === 'ACCEPTED' || d.status === 'EDITED_ACCEPTED' || d.status === 'EXPORTED';
        }
        if (statusFilter === 'REJECTED') {
          return d.status === 'REJECTED' || d.status === 'REJECTED_AUTO';
        }
        if (statusFilter !== 'ALL' && d.status !== statusFilter) return false;
        return true;
      }),
    [drafts, sectionFilter, statusFilter],
  );

  const inProgress = job.status === 'QUEUED' || job.status === 'RUNNING';
  const progressPct = job.totalItems > 0 ? Math.min(100, Math.round((job.completedItems / job.totalItems) * 100)) : 0;

  const editValidation = useMemo(
    () => (editState ? validateDraftEditState(editState) : { errors: [], warnings: [] }),
    [editState],
  );

  function beginEdit(draft: ExamDraftItem) {
    const initial = initDraftEditState(draft);
    if (!initial) return;
    setEditingId(draft.id);
    setEditState(initial);
  }

  function updateEditState(updater: (prev: DraftEditState) => DraftEditState) {
    setEditState(prev => (prev ? updater(prev) : prev));
  }

  async function saveEdit(draft: ExamDraftItem) {
    if (!draft.item || !editState) return;
    const { errors } = validateDraftEditState(editState);
    if (errors.length > 0) return;
    const nextItem = buildEditedItemPayload(draft.item, editState);
    const saved = await onReviewDraft(draft.id, 'edit', { editedItem: nextItem });
    if (saved !== false) {
      setEditingId(null);
      setEditState(null);
    }
  }

  return (
    <div className="exam-studio-card card">
      <div className="section-heading">
        <div>
          <h2>Rà soát đề &amp; Kiểm toán chất lượng (Quy tắc D1)</h2>
          <p className="muted">
            Trạng thái job: <strong>{job.status}</strong> · Tiến độ: {job.completedItems}/{job.totalItems} câu ({progressPct}%) ·{' '}
            Đã duyệt sẵn sàng xuất: <strong>{approvedCount}</strong> câu
          </p>
        </div>
        <div className="actions">
          {inProgress && (
            <button type="button" className="button danger" disabled={busy} onClick={onCancelJob}>
              Hủy phiên sinh đề
            </button>
          )}
          <button type="button" className="button" disabled={busy} onClick={onRefresh}>
            Làm mới
          </button>
          {passedIds.length > 0 && (
            <button type="button" className="button primary" disabled={busy} onClick={() => onReviewBatchAccept(passedIds)}>
              Duyệt tất cả câu đạt chuẩn ({passedIds.length})
            </button>
          )}
          <button
            type="button"
            className="button primary"
            disabled={busy || approvedCount === 0}
            onClick={onProceedToPublish}
          >
            Bước 4: Xuất Online &amp; PDF LaTeX ({approvedCount}) →
          </button>
        </div>
      </div>

      {job.errorCode && (
        <p className="notice warning">Phiên sinh đề báo mã lỗi: {job.errorCode}</p>
      )}
      {job.shortages.length > 0 && (
        <div className="notice warning">
          <strong>Có {job.shortages.length} ô ma trận chưa đủ số lượng câu:</strong>
          <ul>
            {job.shortages.map((s, idx) => (
              <li key={idx}>
                Ô #{s.rowIndex + 1} ({Array.isArray(s.section) ? s.section.join(' > ') : s.section}): tạo được {s.filled}/{s.requested} câu.
              </li>
            ))}
          </ul>
        </div>
      )}

      {job.examCritic && (
        <section className="card exam-studio-card">
          <h3>Báo cáo Exam Critic toàn đề</h3>
          <div className="exam-critic-metrics">
            <div className="exam-critic-tile">
              <span className="muted">Câu dùng được</span>
              <strong>{job.examCritic.usableItems}/{job.examCritic.totalItems}</strong>
            </div>
            <div className="exam-critic-tile">
              <span className="muted">Cần rà soát kỹ (Flagged)</span>
              <strong>{job.examCritic.flaggedItems}</strong>
            </div>
            <div className="exam-critic-tile">
              <span className="muted">Tổng điểm dự kiến</span>
              <strong>{job.examCritic.totalPoints}đ</strong>
            </div>
            <div className="exam-critic-tile">
              <span className="muted">Phân bổ đáp án A/B/C/D</span>
              <small>
                {Object.entries(job.examCritic.keyPositions)
                  .map(([k, v]) => `${k}:${v}`)
                  .join(' · ') || '—'}
              </small>
            </div>
          </div>
          {job.examCritic.warnings.length > 0 && (
            <div className="notice warning">
              <ul>
                {job.examCritic.warnings.map(w => (
                  <li key={w}>{WARNING_LABELS[w] ?? w}</li>
                ))}
              </ul>
            </div>
          )}
        </section>
      )}

      <div className="exam-summary-bar">
        <div className="exam-badge-row">
          <button
            type="button"
            className={`button small ${sectionFilter === 'ALL' ? 'primary' : ''}`}
            onClick={() => setSectionFilter('ALL')}
          >
            Tất cả các phần ({drafts.length})
          </button>
          {sectionsPresent.map(sec => (
            <button
              key={sec}
              type="button"
              className={`button small ${sectionFilter === sec ? 'primary' : ''}`}
              onClick={() => setSectionFilter(sec)}
            >
              {sec} ({drafts.filter(d => d.sectionKey === sec).length})
            </button>
          ))}
        </div>
        <div className="actions">
          <select className="input" aria-label="Lọc trạng thái câu" value={statusFilter} onChange={e => setStatusFilter(e.target.value)}>
            <option value="ALL">Tất cả trạng thái</option>
            <option value="PASSED">Đạt kiểm tra tự động (chờ GV duyệt)</option>
            <option value="FLAGGED">Cần kiểm tra kỹ</option>
            <option value="APPROVED">Đã duyệt / Xuất</option>
            <option value="REJECTED">Đã từ chối</option>
          </select>
        </div>
      </div>

      {rowIndicesPresent.length > 0 && (
        <div className="exam-summary-bar">
          <div className="actions">
            <select
              className="input"
              aria-label="Chọn ô ma trận để sinh lại"
              value={cellRowIndex}
              onChange={e => setCellRowIndex(e.target.value === '' ? '' : Number(e.target.value))}
            >
              <option value="">Chọn hàng ma trận cần sinh lại toàn bộ…</option>
              {rowIndicesPresent.map(idx => (
                <option key={idx} value={idx}>Ô ma trận #{idx + 1}</option>
              ))}
            </select>
            <input
              className="input"
              maxLength={300}
              value={cellInstruction}
              placeholder="Ghi chú sửa cho cả ô (tùy chọn)"
              onChange={e => setCellInstruction(e.target.value)}
            />
            <button
              type="button"
              className="button"
              disabled={busy || cellRowIndex === ''}
              onClick={() => {
                if (cellRowIndex !== '') {
                  onRegenerateCell(cellRowIndex, cellInstruction || undefined);
                  setCellInstruction('');
                }
              }}
            >
              Sinh lại cả ô ma trận
            </button>
          </div>
        </div>
      )}

      <div className="exam-draft-list">
        {visibleDrafts.map((draft, idx) => {
          const item = draft.item;
          const statusMeta = DRAFT_STATUS_BADGE[draft.status];
          const criticFlags = job.examCritic?.flagsBySlot[draft.slotId] ?? [];
          const allFlags = [...new Set([...draft.flags, ...criticFlags])];
          const evidence = draftEvidence(item, sources);
          const qtype = String(item?.type ?? '');

          return (
            <article key={draft.id} className="exam-draft-card">
              <div className="exam-draft-header">
                <div className="exam-badge-row">
                  <strong>#{idx + 1} · {draft.slotId}</strong>
                  {draft.sectionKey && <span className="badge">{draft.sectionKey}</span>}
                  <span className="badge">{QUIZ_LEVEL_LABELS[draft.level] ?? draft.level}</span>
                  {draft.points != null && <span className="badge info">{draft.points}đ</span>}
                  {draft.answerFormat === 'thpt_4char_numeric' && <span className="badge">4 ký tự THPT</span>}
                  {draft.source === 'exercise' && <span className="badge info">Biến thể bài tập</span>}
                  <span className={`badge ${statusMeta.tone}`}>{statusMeta.label}</span>
                </div>
                <div className="actions">
                  {item && (
                    <>
                      <button
                        type="button"
                        className="button small primary"
                        disabled={busy || draft.status === 'ACCEPTED' || draft.status === 'EXPORTED'}
                        onClick={() => onReviewDraft(draft.id, 'accept')}
                      >
                        Duyệt câu
                      </button>
                      <button type="button" className="button small" disabled={busy} onClick={() => beginEdit(draft)}>
                        Sửa trực tiếp
                      </button>
                    </>
                  )}
                  {(item || draft.status === 'REJECTED_AUTO' || draft.status === 'REGENERATE') &&
                    draft.status !== 'ACCEPTED' &&
                    draft.status !== 'EDITED_ACCEPTED' &&
                    draft.status !== 'EXPORTED' &&
                    draft.status !== 'BLOCKED' &&
                    draft.status !== 'REJECTED' && (
                      <button
                        type="button"
                        className="button small"
                        disabled={busy}
                        onClick={() => { setRegenId(prev => prev === draft.id ? null : draft.id); setRegenNote(''); }}
                      >
                        Sinh lại
                      </button>
                    )}
                  {(item || draft.status === 'REJECTED_AUTO') &&
                    draft.status !== 'REJECTED' &&
                    draft.status !== 'EXPORTED' &&
                    draft.status !== 'BLOCKED' && (
                      <button
                        type="button"
                        className="button small danger"
                        disabled={busy}
                        onClick={() => { setRejectId(prev => prev === draft.id ? null : draft.id); setRejectReason(''); }}
                      >
                        Loại bỏ
                      </button>
                    )}
                </div>
              </div>

              {allFlags.length > 0 && (
                <div className="exam-badge-row">
                  {allFlags.map(flag => (
                    <span key={flag} className="badge warning">{QUIZ_FLAG_LABELS[flag] ?? flag}</span>
                  ))}
                </div>
              )}

              {editingId === draft.id && item && editState ? (
                <div className="exam-studio-card">
                  <label>
                    {qtype === 'true_false_4' ? 'Ngữ cảnh / Dẫn đề chung' : 'Nội dung câu hỏi'}
                    <textarea
                      className="input"
                      rows={3}
                      value={editState.prompt}
                      onChange={e => updateEditState(prev => ({ ...prev, prompt: e.target.value }))}
                    />
                    {hasMath(editState.prompt) && <MathText as="div" className="math-preview" text={editState.prompt} />}
                  </label>

                  <div className="exam-edit-group">
                    <VisualBlockEditor
                      classId={classId}
                      options={editOptionRefs(editState)}
                      blocks={editState.dropBlocks ? [] : editState.blocks}
                      onChange={nextBlocks =>
                        updateEditState(prev => ({
                          ...prev,
                          blocks: nextBlocks,
                          blocksModified: true,
                          hasBlocks: nextBlocks.length > 0,
                          dropBlocks: false,
                        }))
                      }
                      maxBlocks={3 + editOptionRefs(editState).length}
                      allowRemoveNonVisual
                    />
                    {editState.hasBlocks && (
                      <label className="exam-artifact-check">
                        <input
                          type="checkbox"
                          checked={editState.dropBlocks}
                          onChange={e => updateEditState(prev => ({ ...prev, dropBlocks: e.target.checked }))}
                        />
                        <span>Gỡ bỏ tất cả bảng/hình đính kèm khỏi câu hỏi này</span>
                      </label>
                    )}
                  </div>

                  {qtype === 'single_choice' && (
                    <>
                      <label>
                        Đáp án đúng
                        <input
                          className="input"
                          value={editState.correctAnswer}
                          onChange={e => updateEditState(prev => ({ ...prev, correctAnswer: e.target.value }))}
                        />
                        {hasMath(editState.correctAnswer) && <MathText as="div" className="math-preview" text={editState.correctAnswer} />}
                      </label>
                      <div className="exam-edit-group">
                        <div className="exam-draft-header">
                          <strong>Phương án nhiễu ({editState.distractors.length}/4)</strong>
                          {1 + editState.distractors.length < 5 && (
                            <button
                              type="button"
                              className="button small"
                              onClick={() =>
                                updateEditState(prev => ({
                                  ...prev,
                                  distractors: [...prev.distractors, { text: '', misconception: '' }],
                                }))
                              }
                            >
                              + Thêm phương án nhiễu
                            </button>
                          )}
                        </div>
                        {editState.distractors.map((dist, idx) => (
                          <div key={idx} className="exam-edit-group">
                            <div className="exam-edit-row">
                              <input
                                className="input"
                                placeholder={`Phương án nhiễu ${idx + 1}`}
                                value={dist.text}
                                onChange={e =>
                                  updateEditState(prev => ({
                                    ...prev,
                                    distractors: prev.distractors.map((row, i) =>
                                      i === idx ? { ...row, text: e.target.value } : row,
                                    ),
                                  }))
                                }
                              />
                              {editState.distractors.length > 2 && (
                                <button
                                  type="button"
                                  className="button small danger"
                                  onClick={() =>
                                    updateEditState(prev => ({
                                      ...prev,
                                      distractors: prev.distractors.filter((_, i) => i !== idx),
                                      ...withoutOptionFigure(prev, 'distractor', idx),
                                    }))
                                  }
                                >
                                  Xóa
                                </button>
                              )}
                            </div>
                            {hasMath(dist.text) && <MathText as="div" className="math-preview" text={dist.text} />}
                            <input
                              className="input"
                              placeholder="Lỗi tư duy học sinh (tùy chọn)"
                              value={dist.misconception}
                              onChange={e =>
                                updateEditState(prev => ({
                                  ...prev,
                                  distractors: prev.distractors.map((row, i) =>
                                    i === idx ? { ...row, misconception: e.target.value } : row,
                                  ),
                                }))
                              }
                            />
                          </div>
                        ))}
                      </div>
                    </>
                  )}

                  {qtype === 'multiple_choice' && (
                    <>
                      <div className="exam-edit-group">
                        <div className="exam-draft-header">
                          <strong>Đáp án đúng ({editState.correctAnswers.length})</strong>
                          {editState.correctAnswers.length + editState.distractors.length < 5 && (
                            <button
                              type="button"
                              className="button small"
                              onClick={() =>
                                updateEditState(prev => ({
                                  ...prev,
                                  correctAnswers: [...prev.correctAnswers, ''],
                                }))
                              }
                            >
                              + Thêm đáp án đúng
                            </button>
                          )}
                        </div>
                        {editState.correctAnswers.map((ans, idx) => (
                          <div key={idx}>
                            <div className="exam-edit-row">
                              <input
                                className="input"
                                placeholder={`Đáp án đúng ${idx + 1}`}
                                value={ans}
                                onChange={e =>
                                  updateEditState(prev => ({
                                    ...prev,
                                    correctAnswers: prev.correctAnswers.map((row, i) =>
                                      i === idx ? e.target.value : row,
                                    ),
                                  }))
                                }
                              />
                              {editState.correctAnswers.length > 2 && (
                                <button
                                  type="button"
                                  className="button small danger"
                                  onClick={() =>
                                    updateEditState(prev => ({
                                      ...prev,
                                      correctAnswers: prev.correctAnswers.filter((_, i) => i !== idx),
                                      ...withoutOptionFigure(prev, 'answer', idx),
                                    }))
                                  }
                                >
                                  Xóa
                                </button>
                              )}
                            </div>
                            {hasMath(ans) && <MathText as="div" className="math-preview" text={ans} />}
                          </div>
                        ))}
                      </div>
                      <div className="exam-edit-group">
                        <div className="exam-draft-header">
                          <strong>Phương án nhiễu ({editState.distractors.length})</strong>
                          {editState.correctAnswers.length + editState.distractors.length < 5 && (
                            <button
                              type="button"
                              className="button small"
                              onClick={() =>
                                updateEditState(prev => ({
                                  ...prev,
                                  distractors: [...prev.distractors, { text: '', misconception: '' }],
                                }))
                              }
                            >
                              + Thêm phương án nhiễu
                            </button>
                          )}
                        </div>
                        {editState.distractors.map((dist, idx) => (
                          <div key={idx} className="exam-edit-group">
                            <div className="exam-edit-row">
                              <input
                                className="input"
                                placeholder={`Phương án nhiễu ${idx + 1}`}
                                value={dist.text}
                                onChange={e =>
                                  updateEditState(prev => ({
                                    ...prev,
                                    distractors: prev.distractors.map((row, i) =>
                                      i === idx ? { ...row, text: e.target.value } : row,
                                    ),
                                  }))
                                }
                              />
                              {editState.distractors.length > 1 && (
                                <button
                                  type="button"
                                  className="button small danger"
                                  onClick={() =>
                                    updateEditState(prev => ({
                                      ...prev,
                                      distractors: prev.distractors.filter((_, i) => i !== idx),
                                      ...withoutOptionFigure(prev, 'distractor', idx),
                                    }))
                                  }
                                >
                                  Xóa
                                </button>
                              )}
                            </div>
                            {hasMath(dist.text) && <MathText as="div" className="math-preview" text={dist.text} />}
                            <input
                              className="input"
                              placeholder="Lỗi tư duy học sinh (tùy chọn)"
                              value={dist.misconception}
                              onChange={e =>
                                updateEditState(prev => ({
                                  ...prev,
                                  distractors: prev.distractors.map((row, i) =>
                                    i === idx ? { ...row, misconception: e.target.value } : row,
                                  ),
                                }))
                              }
                            />
                          </div>
                        ))}
                      </div>
                    </>
                  )}

                  {qtype === 'true_false_4' && (
                    <div className="exam-edit-group">
                      <strong>4 mệnh đề Đúng/Sai</strong>
                      {editState.statements.map((stmt, idx) => (
                        <div key={idx} className="exam-edit-group">
                          <div className="exam-edit-row">
                            <textarea
                              className="input"
                              rows={2}
                              placeholder={`Mệnh đề ${String.fromCharCode(97 + idx)})`}
                              value={stmt.text}
                              onChange={e =>
                                updateEditState(prev => ({
                                  ...prev,
                                  statements: prev.statements.map((row, i) =>
                                    i === idx ? { ...row, text: e.target.value } : row,
                                  ),
                                }))
                              }
                            />
                            <label className="exam-artifact-check">
                              <input
                                type="checkbox"
                                checked={stmt.truth}
                                onChange={e =>
                                  updateEditState(prev => ({
                                    ...prev,
                                    statements: prev.statements.map((row, i) =>
                                      i === idx ? { ...row, truth: e.target.checked } : row,
                                    ),
                                  }))
                                }
                              />
                              <span>{stmt.truth ? 'Đúng' : 'Sai'}</span>
                            </label>
                          </div>
                          {hasMath(stmt.text) && <MathText as="div" className="math-preview" text={stmt.text} />}
                        </div>
                      ))}
                    </div>
                  )}

                  {qtype === 'short_answer' && (
                    editState.shortAnswerKind === 'number' ? (
                      <div className="exam-edit-grid-3">
                        <label>
                          Đáp án số
                          <input
                            className="input"
                            value={editState.shortAnswerValue}
                            onChange={e => updateEditState(prev => ({ ...prev, shortAnswerValue: e.target.value }))}
                          />
                        </label>
                        <label>
                          Đơn vị (tùy chọn)
                          <input
                            className="input"
                            value={editState.shortAnswerUnit}
                            onChange={e => updateEditState(prev => ({ ...prev, shortAnswerUnit: e.target.value }))}
                          />
                        </label>
                        <label>
                          Sai số cho phép (±)
                          <input
                            className="input"
                            value={editState.shortAnswerTolerance}
                            onChange={e => updateEditState(prev => ({ ...prev, shortAnswerTolerance: e.target.value }))}
                          />
                        </label>
                      </div>
                    ) : (
                      <div className="exam-edit-group">
                        <label>
                          Đáp án văn bản ngắn
                          <input
                            className="input"
                            maxLength={80}
                            value={editState.shortAnswerValue}
                            onChange={e => updateEditState(prev => ({ ...prev, shortAnswerValue: e.target.value }))}
                          />
                        </label>
                        <label>
                          Các biến thể chấp nhận thêm (mỗi dòng một đáp án, tối đa 5)
                          <textarea
                            className="input"
                            rows={2}
                            value={editState.shortAnswerAccepted.join('\n')}
                            onChange={e =>
                              updateEditState(prev => ({
                                ...prev,
                                shortAnswerAccepted: e.target.value.split('\n').slice(0, 5),
                              }))
                            }
                          />
                        </label>
                      </div>
                    )
                  )}

                  {qtype === 'short_essay' && (
                    <>
                      <label>
                        Đáp án mẫu (học sinh tự đối chiếu, tùy chọn)
                        <textarea
                          className="input"
                          rows={2}
                          value={editState.modelAnswer}
                          onChange={e => updateEditState(prev => ({ ...prev, modelAnswer: e.target.value }))}
                        />
                        {hasMath(editState.modelAnswer) && <MathText as="div" className="math-preview" text={editState.modelAnswer} />}
                      </label>
                      <label>
                        Hướng dẫn chấm / Rubric (chỉ giáo viên xem)
                        <textarea
                          className="input"
                          rows={2}
                          value={editState.rubric}
                          onChange={e => updateEditState(prev => ({ ...prev, rubric: e.target.value }))}
                        />
                        {hasMath(editState.rubric) && <MathText as="div" className="math-preview" text={editState.rubric} />}
                      </label>
                    </>
                  )}

                  <label>
                    Lời giải thích{editState.requireExplanation && qtype !== 'short_essay' ? ' (bắt buộc)' : ''}
                    <textarea
                      className="input"
                      rows={2}
                      value={editState.explanation}
                      onChange={e => updateEditState(prev => ({ ...prev, explanation: e.target.value }))}
                    />
                    {hasMath(editState.explanation) && <MathText as="div" className="math-preview" text={editState.explanation} />}
                  </label>

                  {editValidation.warnings.length > 0 && (
                    <ul className="exam-edit-warnings">
                      {editValidation.warnings.map((w, i) => <li key={i}>{w}</li>)}
                    </ul>
                  )}
                  {editValidation.errors.length > 0 && (
                    <ul className="exam-edit-errors">
                      {editValidation.errors.map((err, i) => <li key={i}>{err}</li>)}
                    </ul>
                  )}

                  <div className="actions">
                    <button
                      type="button"
                      className="button small primary"
                      disabled={busy || editValidation.errors.length > 0}
                      onClick={() => void saveEdit(draft)}
                    >
                      Lưu chỉnh sửa &amp; Duyệt
                    </button>
                    <button
                      type="button"
                      className="button small"
                      onClick={() => {
                        setEditingId(null);
                        setEditState(null);
                      }}
                    >
                      Hủy
                    </button>
                  </div>
                </div>
              ) : (
                <>
                  <p><strong><MathText text={draftPrompt(draft)} /></strong></p>
                  <QuestionBlocks
                    blocks={asQuestionBlocks(item?.blocks)}
                    options={draftOptionRefs(item as Parameters<typeof draftOptionRefs>[0])}
                  />
                  {qtype === 'single_choice' && item && (
                    <ul className="exam-option-list">
                      <li className="exam-option-correct">✓ <MathText text={String(item.correct_answer ?? '')} /></li>
                      {Array.isArray(item.distractors) && item.distractors.map((d, i) => {
                        const obj = d && typeof d === 'object' ? (d as Record<string, unknown>) : null;
                        const text = obj ? String(obj.text ?? '') : String(d ?? '');
                        const misc = obj && obj.misconception ? String(obj.misconception) : '';
                        return (
                          <li key={i}>
                            <MathText text={text} />
                            {misc && <span className="muted"> — (Nhiễu: {misc})</span>}
                          </li>
                        );
                      })}
                    </ul>
                  )}
                  {qtype === 'multiple_choice' && item && (
                    <ul className="exam-option-list">
                      {Array.isArray(item.correct_answers) && item.correct_answers.map((c, i) => (
                        <li key={`c-${i}`} className="exam-option-correct">✓ <MathText text={String(c ?? '')} /></li>
                      ))}
                      {Array.isArray(item.distractors) && item.distractors.map((d, i) => {
                        const obj = d && typeof d === 'object' ? (d as Record<string, unknown>) : null;
                        const text = obj ? String(obj.text ?? '') : String(d ?? '');
                        const misc = obj && obj.misconception ? String(obj.misconception) : '';
                        return (
                          <li key={`d-${i}`}>
                            <MathText text={text} />
                            {misc && <span className="muted"> — (Nhiễu: {misc})</span>}
                          </li>
                        );
                      })}
                    </ul>
                  )}
                  {qtype === 'true_false_4' && item && Array.isArray(item.statements) && (
                    <ul className="exam-option-list">
                      {(item.statements as Record<string, unknown>[]).map((s, i) => (
                        <li key={i}>
                          <strong>{String.fromCharCode(97 + i)})</strong> <MathText text={String(s.text ?? '')} /> —{' '}
                          <span className={s.truth ? 'exam-option-correct' : ''}>{s.truth ? 'Đúng' : 'Sai'}</span>
                        </li>
                      ))}
                    </ul>
                  )}
                  {qtype === 'short_answer' && item && (() => {
                    const ansObj = item.answer && typeof item.answer === 'object' ? (item.answer as Record<string, unknown>) : null;
                    const valStr = String(ansObj?.value ?? item.expected_answer ?? '');
                    const unitStr = ansObj?.unit ? ` ${String(ansObj.unit)}` : '';
                    const tolVal = typeof ansObj?.tolerance === 'number' && ansObj.tolerance > 0 ? ` (±${ansObj.tolerance})` : '';
                    const accepted = Array.isArray(ansObj?.accepted) ? ansObj.accepted.map(a => String(a ?? '')).filter(Boolean) : [];
                    const thptWarn =
                      draft.answerFormat === 'thpt_4char_numeric' &&
                      (ansObj?.kind !== 'number' || !isValidThpt4CharNumeric(valStr));
                    return (
                      <div>
                        <p>
                          <strong>Đáp án đối chiếu:</strong> {valStr}{unitStr}{tolVal}
                          {thptWarn && <span className="badge warning"> Chưa đạt chuẩn 4 ký tự Phần III</span>}
                        </p>
                        {accepted.length > 0 && (
                          <p className="muted">Chấp nhận thêm: {accepted.join(' · ')}</p>
                        )}
                      </div>
                    );
                  })()}
                  {qtype === 'short_essay' && item && (
                    <>
                      {Boolean(item.model_answer ?? item.expected_answer) && (
                        <p><strong>Đáp án mẫu (học sinh tự đối chiếu):</strong> <MathText text={String(item.model_answer ?? item.expected_answer ?? '')} /></p>
                      )}
                      <p><strong>Hướng dẫn chấm (chỉ giáo viên xem · Rule D4):</strong> <MathText text={String(item.rubric ?? '')} /></p>
                    </>
                  )}
                  {Boolean(item?.explanation) && <p className="muted">Lời giải: <MathText text={String(item?.explanation)} /></p>}
                </>
              )}

              {evidence?.source && (
                <QuestionEvidenceBox
                  title={evidence.source.title}
                  version={evidence.source.versionNumber}
                  locator={evidence.quotes[0]?.pageNumber ? `Trang ${evidence.quotes[0].pageNumber}` : ''}
                  pageNumber={evidence.quotes[0]?.pageNumber}
                  quotes={evidence.quotes}
                  accessScope={evidence.source.accessScope}
                  onPreview={(page, highlightQuote) =>
                    onPreviewSource({
                      classId,
                      documentId: evidence.source!.documentId,
                      version: evidence.source!.versionNumber,
                      page,
                      accessScope: evidence.source!.accessScope,
                      highlightQuote,
                    })
                  }
                />
              )}

              {regenId === draft.id && (
                <div className="actions">
                  <input
                    className="input"
                    maxLength={300}
                    placeholder="Ghi chú sửa câu (tùy chọn)"
                    value={regenNote}
                    onChange={e => setRegenNote(e.target.value)}
                  />
                  <button
                    type="button"
                    className="button small primary"
                    disabled={busy}
                    onClick={() => {
                      onRegenerateDraft(draft.id, regenNote || undefined);
                      setRegenId(null);
                      setRegenNote('');
                    }}
                  >
                    Xác nhận sinh lại
                  </button>
                </div>
              )}

              {rejectId === draft.id && (
                <div className="actions">
                  <select
                    className="input"
                    aria-label="Lý do loại câu hỏi"
                    value={rejectReason}
                    onChange={e => setRejectReason(e.target.value as QuizRejectReason | '')}
                  >
                    <option value="">-- Chọn lý do loại câu hỏi (bắt buộc) --</option>
                    {(Object.entries(QUIZ_REJECT_REASON_LABELS) as [QuizRejectReason, string][]).map(([key, label]) => (
                      <option key={key} value={key}>{label}</option>
                    ))}
                  </select>
                  <button
                    type="button"
                    className="button small danger"
                    disabled={busy || !rejectReason}
                    onClick={() => {
                      if (!rejectReason) return;
                      onReviewDraft(draft.id, 'reject', { reason: rejectReason });
                      setRejectId(null);
                      setRejectReason('');
                    }}
                  >
                    Xác nhận loại bỏ
                  </button>
                </div>
              )}
            </article>
          );
        })}
      </div>
    </div>
  );
}
