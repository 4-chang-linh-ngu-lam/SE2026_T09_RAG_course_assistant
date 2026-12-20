'use client';

import { useMemo, useState } from 'react';
import { QUIZ_FLAG_LABELS, QUIZ_LEVEL_LABELS, type EvidenceQuote, type QuizDraftStatus } from '@/lib/domain';
import type { ExamDraftItem, ExamQuizJob, ExamQuizSource } from '@/lib/exam-studio';
import { QuestionEvidenceBox, type SourcePreviewRequest } from '@/features/document/class-source-preview';
import { MathText } from '@/components/math-text';
import { QuestionBlocks } from '@/components/question-blocks';
import { asQuestionBlocks } from '@/lib/question-blocks';
import { hasMath } from '@/lib/math-text';

type Props = {
  classId: string;
  job: ExamQuizJob;
  drafts: ExamDraftItem[];
  sources: ExamQuizSource[];
  busy: boolean;
  onCancelJob(): void;
  onRefresh(): void;
  onReviewBatchAccept(draftIds: string[]): void;
  onReviewDraft(draftId: string, decision: 'accept' | 'edit' | 'reject' | 'regenerate', opts?: { reason?: string; editedItem?: Record<string, unknown> }): void;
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
  const [editPrompt, setEditPrompt] = useState('');
  const [editExplanation, setEditExplanation] = useState('');
  const [editCorrectAnswer, setEditCorrectAnswer] = useState('');
  const [editModelAnswer, setEditModelAnswer] = useState('');
  const [editRubric, setEditRubric] = useState('');
  const [regenId, setRegenId] = useState<string | null>(null);
  const [regenNote, setRegenNote] = useState('');
  const [rejectId, setRejectId] = useState<string | null>(null);
  const [rejectReason, setRejectReason] = useState('');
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

  function beginEdit(draft: ExamDraftItem) {
    if (!draft.item) return;
    setEditingId(draft.id);
    setEditPrompt(draftPrompt(draft));
    setEditExplanation(String(draft.item.explanation ?? ''));
    setEditModelAnswer(String(draft.item.model_answer ?? draft.item.expected_answer ?? ''));
    setEditRubric(String(draft.item.rubric ?? ''));
    const qtype = String(draft.item.type ?? '');
    if (qtype === 'single_choice') setEditCorrectAnswer(String(draft.item.correct_answer ?? ''));
    else if (qtype === 'short_answer' && draft.item.answer && typeof draft.item.answer === 'object') {
      setEditCorrectAnswer(String((draft.item.answer as Record<string, unknown>).value ?? ''));
    } else {
      setEditCorrectAnswer('');
    }
  }

  function saveEdit(draft: ExamDraftItem) {
    if (!draft.item) return;
    const nextItem: Record<string, unknown> = { ...draft.item };
    const qtype = String(nextItem.type ?? '');
    if (qtype === 'true_false_4') nextItem.context = editPrompt;
    else nextItem.stem = editPrompt;
    nextItem.explanation = editExplanation;
    if (qtype === 'short_essay') {
      nextItem.model_answer = editModelAnswer;
      nextItem.rubric = editRubric;
    }
    if (qtype === 'single_choice') nextItem.correct_answer = editCorrectAnswer;
    if (qtype === 'short_answer') {
      const prevAns = nextItem.answer && typeof nextItem.answer === 'object' ? (nextItem.answer as Record<string, unknown>) : { kind: 'text' };
      nextItem.answer = { ...prevAns, value: editCorrectAnswer };
    }
    onReviewDraft(draft.id, 'edit', { editedItem: nextItem });
    setEditingId(null);
  }

  return (
    <div className="exam-studio-card card">
      <div className="section-heading">
        <div>
          <h2>Rà soát đề &amp; Kiểm tra chất lượng</h2>
          <p className="muted">
            Trạng thái:{' '}
            <strong>
              {({
                QUEUED: 'Đang chờ xử lý',
                RUNNING: 'Đang sinh câu hỏi',
                COMPLETED: 'Hoàn tất',
                PARTIAL: 'Hoàn tất một phần',
                FAILED: 'Gặp sự cố',
                CANCELLED: 'Đã hủy',
              } as Record<string, string>)[job.status] ?? job.status}
            </strong>{' '}
            · Tiến độ: {job.completedItems}/{job.totalItems} câu ({progressPct}%) ·{' '}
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
          <h3>Báo cáo kiểm tra chất lượng toàn đề</h3>
          <div className="exam-critic-metrics">
            <div className="exam-critic-tile">
              <span className="muted">Câu dùng được</span>
              <strong>{job.examCritic.usableItems}/{job.examCritic.totalItems}</strong>
            </div>
            <div className="exam-critic-tile">
              <span className="muted">Cần rà soát kỹ</span>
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
              {({ PART_1: 'Phần I', PART_2: 'Phần II', PART_3: 'Phần III', PART_4: 'Phần IV' } as Record<string, string>)[sec] ?? sec} ({drafts.filter(d => d.sectionKey === sec).length})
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
              aria-label="Ghi chú sửa cho cả ô ma trận"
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

              {editingId === draft.id && item ? (
                <div className="exam-studio-card">
                  <label>
                    Nội dung câu hỏi
                    <textarea className="input" rows={3} value={editPrompt} onChange={e => setEditPrompt(e.target.value)} />
                    {hasMath(editPrompt) && <MathText as="div" className="math-preview" text={editPrompt} />}
                  </label>
                  {(qtype === 'single_choice' || qtype === 'short_answer') && (
                    <label>
                      Đáp án đúng
                      <input className="input" value={editCorrectAnswer} onChange={e => setEditCorrectAnswer(e.target.value)} />
                    </label>
                  )}
                  {qtype === 'short_essay' && (
                    <>
                      <label>
                        Đáp án mẫu (học sinh tự đối chiếu, tùy chọn)
                        <textarea className="input" rows={2} value={editModelAnswer} onChange={e => setEditModelAnswer(e.target.value)} />
                        {hasMath(editModelAnswer) && <MathText as="div" className="math-preview" text={editModelAnswer} />}
                      </label>
                      <label>
                        Hướng dẫn chấm / Rubric (chỉ giáo viên xem)
                        <textarea className="input" rows={2} value={editRubric} onChange={e => setEditRubric(e.target.value)} />
                        {hasMath(editRubric) && <MathText as="div" className="math-preview" text={editRubric} />}
                      </label>
                    </>
                  )}
                  <label>
                    Lời giải thích
                    <textarea className="input" rows={2} value={editExplanation} onChange={e => setEditExplanation(e.target.value)} />
                    {hasMath(editExplanation) && <MathText as="div" className="math-preview" text={editExplanation} />}
                  </label>
                  <div className="actions">
                    <button type="button" className="button small primary" disabled={busy} onClick={() => saveEdit(draft)}>
                      Lưu chỉnh sửa &amp; Duyệt
                    </button>
                    <button type="button" className="button small" onClick={() => setEditingId(null)}>Hủy</button>
                  </div>
                </div>
              ) : (
                <>
                  <p><strong><MathText text={draftPrompt(draft)} /></strong></p>
                  <QuestionBlocks blocks={asQuestionBlocks(item?.blocks)} />
                  {qtype === 'single_choice' && item && (
                    <ul className="exam-option-list">
                      <li className="exam-option-correct">✓ <MathText text={String(item.correct_answer ?? '')} /></li>
                      {Array.isArray(item.distractors) && item.distractors.map((d, i) => (
                        <li key={i}><MathText text={typeof d === 'string' ? d : String((d as Record<string, unknown>).text ?? '')} /></li>
                      ))}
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
                  {qtype === 'short_answer' && item && (
                    <p>
                      <strong>Đáp án đối chiếu:</strong>{' '}
                      {String(((item.answer as Record<string, unknown> | undefined)?.value ?? item.expected_answer ?? ''))}
                    </p>
                  )}
                  {qtype === 'short_essay' && item && (
                    <>
                      {Boolean(item.model_answer ?? item.expected_answer) && (
                        <p><strong>Đáp án mẫu (học sinh tự đối chiếu):</strong> <MathText text={String(item.model_answer ?? item.expected_answer ?? '')} /></p>
                      )}
                      <p><strong>Hướng dẫn chấm (chỉ giáo viên xem):</strong> <MathText text={String(item.rubric ?? '')} /></p>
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
                    aria-label={`Ghi chú sinh lại cho câu ${draft.slotId}`}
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
                  <input
                    className="input"
                    aria-label={`Lý do loại câu ${draft.slotId}`}
                    maxLength={128}
                    placeholder="Lý do loại câu này (bắt buộc)"
                    value={rejectReason}
                    onChange={e => setRejectReason(e.target.value)}
                  />
                  <button
                    type="button"
                    className="button small danger"
                    disabled={busy || !rejectReason.trim()}
                    onClick={() => {
                      onReviewDraft(draft.id, 'reject', { reason: rejectReason.trim() });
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
