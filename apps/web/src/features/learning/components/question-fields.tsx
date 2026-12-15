'use client';
import { useEffect, useState } from 'react';
import type { PracticeQuestion, QuestionType } from '@/lib/domain';
import { MathText } from '@/components/math-text';
import { QuestionBlocks } from '@/components/question-blocks';
import { choiceOptionRefs } from '@/lib/question-blocks';
import { VisualBlockEditor } from '@/components/visual-block-editor';
import { hasMath } from '@/lib/math-text';
export const QUESTION_LABELS: Record<QuestionType, string> = { single_choice: 'Một đáp án', multiple_choice: 'Nhiều đáp án', true_false: 'Đúng / Sai', short_answer: 'Trả lời ngắn', short_essay: 'Tự luận ngắn' };
const option = (index: number) => ({ id: crypto.randomUUID(), label: String.fromCharCode(65 + index), text: '' });
export function shuffleChoiceOptions<T extends { id: string; label: string }>(items: T[]): T[] {
  const next = [...items];
  for (let i = next.length - 1; i > 0; i--) {
    const j = Math.floor(Math.random() * (i + 1));
    [next[i], next[j]] = [next[j], next[i]];
  }
  return next.map((item, index) => ({ ...item, label: String.fromCharCode(65 + index) }));
}
export function questionValidationIssue(q: PracticeQuestion): string | null {
  if (!q.prompt.trim()) return 'Nhập nội dung câu hỏi.';
  if (typeof q.points !== 'number' || !Number.isFinite(q.points) || q.points <= 0) return 'Điểm câu hỏi phải lớn hơn 0.';
  if (q.type === 'single_choice' || q.type === 'multiple_choice') {
    if (q.options.length < 2) return 'Cần ít nhất 2 phương án.';
    if (q.options.some(o => !o.text.trim())) return 'Nhập đầy đủ nội dung các phương án.';
    if (q.type === 'single_choice') {
      return q.correctOptionId && q.options.some(o => o.id === q.correctOptionId) ? null : 'Chọn 1 đáp án đúng.';
    }
    return new Set((q.correctOptionIds ?? []).filter(id => q.options.some(o => o.id === id))).size >= 2
      ? null
      : 'Chọn ít nhất 2 đáp án đúng.';
  }
  if (q.type === 'true_false') {
    if (q.statements.length < 1 || q.statements.length > 4) return 'Cần từ 1 đến 4 mệnh đề Đúng/Sai.';
    if (q.statements.some(s => !s.text.trim())) return 'Nhập nội dung đầy đủ cho các mệnh đề.';
    if (q.statements.some(s => s.isCorrect === undefined)) return 'Chọn Đúng hoặc Sai cho từng mệnh đề.';
    return null;
  }
  if (q.type === 'short_essay') return null;
  if (!q.manualGradingRequired && !(q.expectedAnswer ?? '').trim()) {
    return 'Nhập đáp án dự kiến hoặc bật chế độ chấm thủ công.';
  }
  return null;
}
export function blankQuestion(type: QuestionType, points: number, topic: string, old?: PracticeQuestion): PracticeQuestion {
  const base = { id: old?.id ?? crypto.randomUUID(), prompt: old?.prompt ?? '', explanation: old?.explanation ?? '', topic: old?.topic ?? topic, points: old?.points ?? points, sourceRef: old?.sourceRef, ...(old?.blocks ? { blocks: old.blocks } : {}), isReviewed: false };
  const options = old && 'options' in old ? old.options : [option(0), option(1)];
  switch (type) {
    case 'single_choice': return { ...base, type, options, correctOptionId: undefined };
    case 'multiple_choice': return { ...base, type, options, correctOptionIds: [] };
    case 'true_false': return { ...base, type, statements: [{ id: crypto.randomUUID(), label: 'a', text: '', isCorrect: undefined }, { id: crypto.randomUUID(), label: 'b', text: '', isCorrect: undefined }] };
    case 'short_answer': return { ...base, type, expectedAnswer: '', acceptedAnswers: [], manualGradingRequired: false, isAiProposed: false };
    case 'short_essay': return { ...base, type, modelAnswer: old && 'modelAnswer' in old ? old.modelAnswer : '', expectedAnswer: '', rubric: old && 'rubric' in old ? old.rubric : '', manualGradingRequired: true, isAiProposed: false };
  }
}
export function answerKeyText(q: PracticeQuestion): string {
  if (q.type === 'single_choice') return q.options.find(o => o.id === q.correctOptionId)?.text ?? 'Chưa chọn đáp án';
  if (q.type === 'multiple_choice') return q.options.filter(o => q.correctOptionIds?.includes(o.id)).map(o => o.label).join(', ') || 'Chưa chọn đáp án';
  if (q.type === 'true_false') return q.statements.map(s => `${s.label}: ${s.isCorrect === undefined ? 'chưa chọn' : s.isCorrect ? 'Đúng' : 'Sai'}`).join(' · ');
  if (q.type === 'short_essay') return q.modelAnswer?.trim() || q.expectedAnswer?.trim() || q.rubric?.trim() || 'Tự luận ngắn (tự đối chiếu / giáo viên chấm)';
  if (q.manualGradingRequired && !(q.expectedAnswer ?? '').trim()) return 'Chấm thủ công';
  return q.expectedAnswer || 'Chưa nhập đáp án';
}
export function QuestionFields({ question: q, index, onChange, points, types, classId, disabled = false }: { question: PracticeQuestion; index: number; onChange(q: PracticeQuestion): void; points: number; types: QuestionType[]; classId?: string; disabled?: boolean }) {
  const update = (next: PracticeQuestion) => onChange({ ...next, isReviewed: false });
  const [acceptedText, setAcceptedText] = useState(() => q.type === 'short_answer' ? (q.acceptedAnswers?.join(', ') ?? '') : '');
  useEffect(() => {
    setAcceptedText(q.type === 'short_answer' ? (q.acceptedAnswers?.join(', ') ?? '') : '');
  }, [q.id, q.type]);
  const availableTypes = types.includes(q.type) ? types : [...types, q.type];
  const issue = questionValidationIssue(q);
  return <div className="question-fields">
    <div className="authoring-meta"><label>Loại câu hỏi<select className="input" value={q.type} onChange={e => { const type = availableTypes.find(t => t === e.target.value); if (type) update(blankQuestion(type, points, q.topic ?? '', q)); }}>{availableTypes.map(t => <option key={t} value={t}>{QUESTION_LABELS[t]}</option>)}</select></label><label>Điểm<input className="input" type="number" min="0.01" step="any" value={q.points ?? ''} onChange={e => update({ ...q, points: e.target.value ? Number(e.target.value) : undefined })}/></label><label>Chủ đề<input className="input" value={q.topic ?? ''} onChange={e => update({ ...q, topic: e.target.value })}/></label></div>
    <label>Nội dung câu hỏi<textarea id={`q${index + 1}-prompt`} className="input" rows={4} value={q.prompt} placeholder="Nhập nội dung câu hỏi" onChange={e => update({ ...q, prompt: e.target.value })}/></label>{hasMath(q.prompt) && <MathText as="div" className="math-preview" text={q.prompt} />}
    {classId ? (
      <VisualBlockEditor
        classId={classId}
        blocks={q.blocks}
        onChange={blocks => update({ ...q, blocks })}
        disabled={disabled}
        maxBlocks={10}
        options={'options' in q ? choiceOptionRefs(q.options) : undefined}
      />
    ) : (
      <QuestionBlocks blocks={q.blocks} options={'options' in q ? choiceOptionRefs(q.options) : undefined} />
    )}
    {'options' in q ? <fieldset className="answer-options"><legend>Các phương án và đáp án đúng</legend>{q.options.map((o, i) => <div className="answer-option" key={o.id}>
      <label className="answer-key"><input type={q.type === 'single_choice' ? 'radio' : 'checkbox'} name={`key-${q.id}`} aria-label={`Đáp án đúng ${o.label}`} checked={q.type === 'single_choice' ? q.correctOptionId === o.id : Boolean(q.correctOptionIds?.includes(o.id))} onChange={() => update(q.type === 'single_choice' ? { ...q, correctOptionId: o.id } : { ...q, correctOptionIds: q.correctOptionIds?.includes(o.id) ? q.correctOptionIds.filter(id => id !== o.id) : [...(q.correctOptionIds ?? []), o.id] })}/>{o.label}</label>
      <input className="input" aria-label={`Nội dung phương án ${o.label}`} value={o.text} placeholder={`Nội dung phương án ${o.label}`} onChange={e => update({ ...q, options: q.options.map((item, j) => j === i ? { ...item, text: e.target.value } : item) })}/>
      <button type="button" className="icon-button" disabled={q.options.length <= 2} title={q.options.length <= 2 ? 'Cần ít nhất 2 phương án' : `Xóa phương án ${o.label}`} aria-label={`Xóa phương án ${o.label}`} onClick={() => { const options = q.options.filter(item => item.id !== o.id).map((item, index) => ({ ...item, label: String.fromCharCode(65 + index) })); update(q.type === 'single_choice' ? { ...q, options, correctOptionId: q.correctOptionId === o.id ? undefined : q.correctOptionId } : { ...q, options, correctOptionIds: q.correctOptionIds?.filter(id => id !== o.id) }); }}>×</button>
    </div>)}<div className="actions"><button className="button small" type="button" onClick={() => update({ ...q, options: [...q.options, option(q.options.length)] })}>Thêm phương án</button><button className="button small" type="button" onClick={() => update({ ...q, options: shuffleChoiceOptions(q.options) })}>Đảo thứ tự phương án</button></div></fieldset> : null}
    {q.type === 'true_false' ? <fieldset className="answer-options"><legend>Các mệnh đề (tối đa 4)</legend>{q.statements.map((s, i) => <div key={s.id} className="statement-option"><input className="input" aria-label={`Mệnh đề ${s.label}`} value={s.text} placeholder="Nội dung mệnh đề" onChange={e => update({ ...q, statements: q.statements.map((item, j) => j === i ? { ...item, text: e.target.value } : item) })}/><select className="input" aria-label={`Đáp án mệnh đề ${s.label}`} value={s.isCorrect === undefined ? '' : String(s.isCorrect)} onChange={e => update({ ...q, statements: q.statements.map((item, j) => j === i ? { ...item, isCorrect: e.target.value === '' ? undefined : e.target.value === 'true' } : item) })}><option value="">Chọn đáp án</option><option value="true">Đúng</option><option value="false">Sai</option></select><button className="icon-button" type="button" disabled={q.statements.length <= 1} title={q.statements.length <= 1 ? 'Cần ít nhất 1 mệnh đề' : `Xóa mệnh đề ${s.label}`} aria-label={`Xóa mệnh đề ${s.label}`} onClick={() => update({ ...q, statements: q.statements.filter(item => item.id !== s.id).map((item, index) => ({ ...item, label: String.fromCharCode(97 + index) })) })}>×</button></div>)}<div className="actions"><button className="button small" type="button" disabled={q.statements.length >= 4} onClick={() => update({ ...q, statements: [...q.statements, { id: crypto.randomUUID(), label: String.fromCharCode(97 + q.statements.length), text: '', isCorrect: undefined }] })}>Thêm mệnh đề</button>{q.statements.length >= 4 && <span className="muted">Đã đủ tối đa 4 mệnh đề</span>}</div></fieldset> : null}
    {q.type === 'short_answer' ? <div className="short-answer-fields">
      <label className="authoring-inline-check"><input type="checkbox" checked={Boolean(q.manualGradingRequired)} onChange={e => update({ ...q, manualGradingRequired: e.target.checked })}/>Chấm thủ công (không khớp đáp án tự động)</label>
      <label>{q.manualGradingRequired ? 'Đáp án gợi ý (không bắt buộc)' : 'Đáp án dự kiến *'}<input className="input" value={q.expectedAnswer ?? ''} placeholder={q.manualGradingRequired ? 'Gợi ý đáp án để đối chiếu (tùy chọn)' : 'Nhập đáp án chính xác'} onChange={e => update({ ...q, expectedAnswer: e.target.value })}/></label>
      <label>Đáp án tương đương (tùy chọn, phân tách bằng dấu phẩy, tối đa 5)<input className="input" value={acceptedText} placeholder="Ví dụ: 1/2, 0.50" onChange={e => { const val = e.target.value; setAcceptedText(val); update({ ...q, acceptedAnswers: val.split(',').map(v => v.trim()).filter(Boolean).slice(0, 5) }); }}/></label>
    </div> : null}
    {q.type === 'short_essay' ? <div className="short-answer-fields">
      <p className="muted">Câu tự luận ngắn hỗ trợ học sinh tự đối chiếu bằng Đáp án mẫu (không tính điểm tự động); Hướng dẫn chấm chỉ hiển thị cho giáo viên.</p>
      <label>Đáp án mẫu cho học sinh tự đối chiếu (tùy chọn)<textarea className="input" rows={2} value={q.modelAnswer ?? q.expectedAnswer ?? ''} placeholder="Gợi ý câu trả lời mẫu hiển thị sau khi học sinh kiểm tra hoặc hoàn tất (tùy chọn)" onChange={e => update({ ...q, modelAnswer: e.target.value, expectedAnswer: e.target.value })}/></label>
      <label>Hướng dẫn chấm / Rubric (chỉ giáo viên xem — không hiển thị cho học sinh)<textarea className="input" rows={3} value={q.rubric ?? ''} placeholder="Nêu thang điểm và các ý chính cần đạt (chỉ giáo viên xem)" onChange={e => update({ ...q, rubric: e.target.value })}/></label>
    </div> : null}
    <label>Lời giải và hướng dẫn<textarea className="input" rows={3} value={q.explanation ?? ''} placeholder="Giải thích phương pháp và đáp án" onChange={e => update({ ...q, explanation: e.target.value })}/></label>{hasMath(q.explanation) && <MathText as="div" className="math-preview" text={q.explanation ?? ''} />}
    {issue && <p className="field-validation-hint" role="note">{issue}</p>}
  </div>;
}
