'use client';
import { useEffect, useRef, useState } from 'react';
import Link from 'next/link';
import {useGuardedRouter as useRouter} from '@/components/unsaved-changes';
import type { RouteDefinition } from '@/config/routes';
import type {
  PracticeQuestion,
  QuestionType,
  QuizContent,
  QuizJobProgress,
  QuizLevel,
  QuizSectionSummary,
  QuizShortage,
  Role,
  RouteParams,
  User,
  WorkspaceData,
} from '@/lib/domain';
import {
  QUIZ_CONTENT_LABELS,
  QUIZ_FLAG_LABELS,
  QUIZ_LEVEL_LABELS,
  quizContentAllows,
  quizStageLabel,
  summarizeQuizShortages,
} from '@/lib/domain';
import type { PracticeAiProposal, PracticeDraftContent, PracticeEditorSnapshot } from '@/lib/practice-authoring';
import { adapter } from '@/lib/data';
import {useClassSummary} from '@/components/class-summary-context';
import { ApiError, errorMessage, isAbortError } from '@/lib/api/errors';
import { draftStore } from '@/lib/draft-store';
import { Dialog, ErrorNotice, StatePanel, useUnsavedChanges } from '@/components/ui';
import { ClassSourcePreviewDialog, QuestionEvidenceBox, type SourcePreviewRequest } from '@/features/document/class-source-preview';
import { ExamPdfExportPanel } from '@/features/exam-studio/components/exam-pdf-export-panel';
import { QuestionRenderer } from '../components/question-renderer';
import { answerKeyText, blankQuestion, QuestionFields, questionValidationIssue, QUESTION_LABELS } from '../components/question-fields';
import './practice-authoring.css';
import { MathText } from '@/components/math-text';
import { QuestionBlocks } from '@/components/question-blocks';
import { choiceOptionRefs } from '@/lib/question-blocks';

type Props = { route: RouteDefinition; data: WorkspaceData | null; role: Role; reload(): void; params: RouteParams; user: User };
type Cached = { revision: string; content: PracticeDraftContent; selectedId: string };
const contentOf = (snapshot: PracticeEditorSnapshot): PracticeDraftContent => ({ title: snapshot.editor.title, topic: snapshot.editor.topic, questions: structuredClone(snapshot.editor.questions) });
const sameContent = (a: PracticeDraftContent, b: PracticeDraftContent) => JSON.stringify(a) === JSON.stringify(b);
function clonePracticeQuestion(q: PracticeQuestion): PracticeQuestion {
  const base = { ...structuredClone(q), id: crypto.randomUUID(), isReviewed: false };
  if (base.type === 'single_choice' || base.type === 'multiple_choice') {
    const idMap = new Map<string, string>();
    const options = base.options.map(o => {
      const id = crypto.randomUUID();
      idMap.set(o.id, id);
      return { ...o, id };
    });
    return base.type === 'single_choice'
      ? { ...base, options, correctOptionId: base.correctOptionId ? idMap.get(base.correctOptionId) : undefined }
      : { ...base, options, correctOptionIds: (base.correctOptionIds ?? []).map(id => idMap.get(id)).filter((id): id is string => Boolean(id)) };
  }
  if (base.type === 'true_false') {
    return { ...base, statements: base.statements.map(s => ({ ...s, id: crypto.randomUUID() })) };
  }
  return base;
}

export function TeacherPracticeEditorView({ params, user }: Props) {
  const router = useRouter();
  const scope = { classId: params.classId ?? '', practiceId: params.practiceId ?? '' };
  const identity = JSON.stringify([user.id, scope.classId, scope.practiceId]);
  const generation = useRef(0);
  const [snapshot, setSnapshot] = useState<PracticeEditorSnapshot | null>(null);
  const [content, setContent] = useState<PracticeDraftContent | null>(null);
  const [selectedId, setSelectedId] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);
  const [blocked, setBlocked] = useState(false);
  const [preview, setPreview] = useState(false);
  const [exportOpen, setExportOpen] = useState(false);
  const [reviewOpen, setReviewOpen] = useState(false);
  const [publishOpen, setPublishOpen] = useState(false);
  const [removeOpen, setRemoveOpen] = useState(false);
  const [replaceOpen, setReplaceOpen] = useState(false);
  const [remote, setRemote] = useState<PracticeEditorSnapshot | null>(null);
  const [sourceId, setSourceId] = useState('');
  const [proposalType, setProposalType] = useState<QuestionType>('short_answer');
  const [proposalCount, setProposalCount] = useState(1);
  const [proposalFocus, setProposalFocus] = useState('');
  const [proposalContent, setProposalContent] = useState<QuizContent>('theory');
  const [proposalLevel, setProposalLevel] = useState<'auto' | QuizLevel>('auto');
  const [sections, setSections] = useState<QuizSectionSummary[]>([]);
  const [selectedSectionKey, setSelectedSectionKey] = useState('');
  const [explanationsEnabled, setExplanationsEnabled] = useState(true);
  const [allowFactReuse, setAllowFactReuse] = useState(false);
  const [aiProgress, setAiProgress] = useState<QuizJobProgress | null>(null);
  const [aiShortages, setAiShortages] = useState<QuizShortage[]>([]);
  const [regenDraftId, setRegenDraftId] = useState<string | null>(null);
  const [regenInstruction, setRegenInstruction] = useState('');
  const aiAbortRef = useRef<AbortController | null>(null);
  const proposalTypeAllowed = quizContentAllows(proposalContent, proposalType);
  const [proposals, setProposals] = useState<PracticeAiProposal[]>([]);
  const [sourcePreview, setSourcePreview] = useState<SourcePreviewRequest | null>(null);
  const draftKey = `${user.id}:practice-editor:${scope.classId}:${scope.practiceId}`;
  useClassSummary(snapshot?.classSummary,!snapshot&&!error);
  const dirty = Boolean(snapshot && content && !sameContent(content, contentOf(snapshot)));
  useUnsavedChanges(dirty);

  useEffect(() => {
    const controller=new AbortController();
    const token = ++generation.current;
    setSnapshot(null); setContent(null); setError(null);
    void adapter.practiceAuthoring.load(scope,controller.signal).then(value => {
      if (generation.current !== token) return;
      const cached = value.editor.isDraft ? draftStore.get<Cached>(draftKey) : null;
      if (!value.editor.isDraft) draftStore.remove(draftKey);
      setSnapshot(value);
      setContent(cached?.content ?? contentOf(value));
      setSelectedId(cached?.selectedId ?? value.editor.questions[0]?.id ?? '');
      if (cached && cached.revision !== value.revision) { setBlocked(true); setError('Bản nháp trên máy chủ đã thay đổi. Bản đang soạn vẫn được giữ trong phiên; hãy đối chiếu trước khi lưu.'); }
    }).catch(err => { if (generation.current === token) setError(errorMessage(err)); });
    return () => { controller.abort(); aiAbortRef.current?.abort(); ++generation.current; };
  }, [identity]);

  useEffect(() => {
    if (!snapshot || !content) return;
    if (!dirty) { draftStore.remove(draftKey); return; }
    draftStore.set<Cached>(draftKey, { revision: snapshot.revision, content: structuredClone(content), selectedId });
  }, [snapshot, content, selectedId, draftKey, dirty]);

  const adopt = (value: PracticeEditorSnapshot) => {
    setSnapshot(value); setContent(contentOf(value)); setBlocked(false);
    setSelectedId(old => value.editor.questions.some(q => q.id === old) ? old : value.editor.questions[0]?.id ?? '');
  };
  async function action(run: () => Promise<void>) {
    if (busy) return;
    const token = generation.current;
    setBusy(true); setError(null); setNotice('');
    try { await run(); } catch (err) {
      if (generation.current !== token) return;
      setError(errorMessage(err));
      if (err instanceof ApiError && (err.outcome === 'unknown' || err.status === 409)) setBlocked(true);
      if (err instanceof ApiError && [401, 403, 404].includes(err.status)) { draftStore.remove(draftKey); setSnapshot(null); setContent(null); }
    } finally { if (generation.current === token) setBusy(false); }
  }
  async function saveCurrent(): Promise<PracticeEditorSnapshot> {
    if (!snapshot || !content || blocked) throw new Error('Đối chiếu bản nháp trước khi lưu.');
    if (!dirty) return snapshot;
    const token = generation.current;
    const saved = await adapter.practiceAuthoring.save({ ...scope, expectedRevision: snapshot.revision, content: structuredClone(content) });
    if (generation.current !== token) throw new Error('Trang soạn thảo đã thay đổi.');
    adopt(saved);
    return saved;
  }
  function updateQuestion(updated: PracticeQuestion) {
    setContent(old => old ? { ...old, questions: old.questions.map(q => q.id === updated.id ? { ...updated, isReviewed: false } : q) } : old);
    setProposals([]); setNotice('');
  }
  function moveQuestion(direction: number) {
    if (!content) return;
    const index = content.questions.findIndex(q => q.id === selectedId);
    if (index + direction < 0 || index + direction >= content.questions.length) return;
    const questions = [...content.questions];
    [questions[index], questions[index + direction]] = [questions[index + direction], questions[index]];
    setContent({ ...content, questions });
  }
  const selectedIndex = content?.questions.findIndex(q => q.id === selectedId) ?? -1;
  const question = content?.questions[selectedIndex];
  const questionIssue = question ? questionValidationIssue(question) : null;
  const reviewed = content?.questions.filter(q => q.isReviewed).length ?? 0;
  const total = content?.questions.length ?? 0;
  const progressPct = total > 0 ? Math.round((reviewed / total) * 100) : 0;
  const isDraft = Boolean(snapshot?.editor.isDraft);
  const editable = isDraft && !blocked;
  const canPublish = Boolean(isDraft && snapshot?.editor.canPublish && total > 0 && !dirty && !blocked);
  const reviewableQuestions = (content?.questions ?? []).filter(q => !q.isReviewed && q.aiMeta?.status !== 'FLAGGED' && !questionValidationIssue(q));
  const flaggedUnreviewedCount = (content?.questions ?? []).filter(q => !q.isReviewed && q.aiMeta?.status === 'FLAGGED').length;
  const sources = snapshot?.editor.availableClassSources ?? [];
  const classSources = sources.filter(s => s.accessScope !== 'TEACHER_LIBRARY');
  const librarySources = sources.filter(s => s.accessScope === 'TEACHER_LIBRARY');
  const selectedSource = sources.find(s => `${s.id}@${s.version}` === sourceId || s.id === sourceId);
  const selectedSection = sections.find(section => JSON.stringify(section.sectionPath) === selectedSectionKey);

  useEffect(() => {
    setSections([]);
    setSelectedSectionKey('');
    if (!selectedSource?.isReady || !adapter.practiceAuthoring.listQuizSections) return;
    const controller = new AbortController();
    void adapter.practiceAuthoring.listQuizSections({
      classId: scope.classId,
      sourceId: selectedSource.id,
      sourceVersion: selectedSource.version,
      content: proposalContent,
      signal: controller.signal,
    }).then(items => {
      if (!controller.signal.aborted) setSections(items);
    }).catch(() => undefined);
    return () => controller.abort();
  }, [scope.classId, selectedSource?.id, selectedSource?.version, selectedSource?.isReady, proposalContent]);

  const openSource = (
    documentId: string,
    version: number,
    page?: number,
    extra?: { accessScope?: 'CLASS_GRANT' | 'TEACHER_LIBRARY'; highlightQuote?: string },
  ) => setSourcePreview({ classId: scope.classId, documentId, version, page, ...extra });
  if (!snapshot || !content) return <StatePanel busy={!error} title={error ? 'Chưa thể mở bản soạn thảo' : 'Đang mở bản soạn thảo…'} message={error ?? undefined}><Link href={`/teacher/classes/${scope.classId}/activities`} className="button">Về hoạt động học tập</Link></StatePanel>;

  return <div className="practice-editor-workspace">
    <div className="authoring-toolbar card">
      <div className="authoring-toolbar-meta">
        <Link href={`/teacher/classes/${scope.classId}/activities`}>← Quay lại</Link>
        <p className="muted">{snapshot.editor.className} · {snapshot.editor.versionLabel}</p>
        <h1>{content.title || 'Bản nháp chưa đặt tên'}</h1>
        <div className="authoring-progress-wrap">
          <p>{reviewed}/{total} câu đã duyệt · {dirty ? 'Có thay đổi chưa lưu' : 'Đã đồng bộ bản nháp'}</p>
          <div className="authoring-progress" aria-label="Tiến độ duyệt câu hỏi"><span style={{ width: `${progressPct}%` }}/></div>
        </div>
      </div>
      <div className="actions">
        {!isDraft && <button id="ux-practice-new-version" className="button primary" disabled={busy || blocked} onClick={() => void action(async () => {
          const token = generation.current;
          const next = await adapter.practiceAuthoring.newVersion(scope);
          if (generation.current !== token) return;
          draftStore.remove(draftKey);
          adopt(next);
          setNotice('Đã tạo bản nháp phiên bản mới để chỉnh sửa.');
        })}>+ Tạo phiên bản mới</button>}
        <button id="ux-practice-save" className="button" disabled={busy || !editable || !dirty} onClick={() => void action(async () => { await saveCurrent(); setNotice('Đã lưu đúng nội dung bản nháp.'); })}>Lưu bản nháp</button>
        <button id="ux-practice-preview" className="button" disabled={busy || !total} onClick={() => setPreview(true)}>Xem trước</button>
        {total > 0 && <button id="ux-practice-latex-export" className="button" disabled={busy} onClick={() => setExportOpen(true)}>Xuất PDF LaTeX</button>}
        <button className="button" disabled={busy} onClick={() => setReviewOpen(true)}>Rà soát bài luyện tập</button>
        <button id="ux-practice-publish" className="button primary" disabled={busy || !canPublish} onClick={() => setPublishOpen(true)}>Công bố bài luyện tập</button>
      </div>
    </div>
    <ErrorNotice message={error}/>{notice && <p className="notice" role="status">{notice}</p>}
    {!isDraft && <div className="notice warning published-readonly-banner" role="status">Bài luyện tập đang ở trạng thái <strong>Đã công bố (chỉ xem)</strong>. Chọn <strong>+ Tạo phiên bản mới</strong> để chỉnh sửa mà không làm gián đoạn lượt học sinh đang làm.</div>}
    {blocked && <button className="button" disabled={busy} onClick={() => void action(async () => { const token = generation.current; const value = await adapter.practiceAuthoring.load(scope); if (token !== generation.current) return; setRemote(value); setReplaceOpen(true); })}>Đối chiếu với bản trên máy chủ</button>}
    <fieldset disabled={busy || !isDraft} className="authoring-content"><legend className="sr-only">Nội dung bản nháp</legend>
      <div className="authoring-meta card"><label>Tên bài luyện tập<input className="input" value={content.title} onChange={e => setContent({ ...content, title: e.target.value })}/></label><label>Chủ đề kiến thức<input className="input" value={content.topic} onChange={e => setContent({ ...content, topic: e.target.value })}/></label></div>
      <div className="practice-editor-grid">
        <aside className="card question-palette">
          <h2>Danh sách câu hỏi <span className="muted">{total}</span></h2>
          {content.questions.map((q, i) => <button key={q.id} type="button" data-question-id={q.id} aria-pressed={q.id === selectedId} onClick={() => setSelectedId(q.id)}><strong>{i + 1}. {QUESTION_LABELS[q.type]}</strong><span>{q.prompt || 'Chưa có nội dung'}</span><small className={q.isReviewed ? 'is-reviewed' : 'is-pending'}>{q.isReviewed ? 'Đã duyệt' : 'Cần duyệt'}</small></button>)}
          {isDraft && <button className="button" type="button" onClick={() => { const q = blankQuestion('single_choice', snapshot.defaultPoints, content.topic); setContent({ ...content, questions: [...content.questions, q] }); setSelectedId(q.id); }}>+ Thêm câu hỏi</button>}
          {editable && reviewableQuestions.length > 0 && <button className="button small primary" type="button" onClick={() => void action(async () => {
            let current = await saveCurrent();
            const token = generation.current;
            const ids = current.editor.questions.filter(q => !q.isReviewed && q.aiMeta?.status !== 'FLAGGED' && !questionValidationIssue(q)).map(q => q.id);
            let approvedCount = 0;
            try {
              for (const id of ids) {
                current = await adapter.practiceAuthoring.review({ ...scope, expectedRevision: current.revision, questionId: id, approved: true });
                approvedCount += 1;
              }
            } finally {
              if (generation.current === token && approvedCount > 0) adopt(current);
            }
            if (generation.current === token) setNotice(`Đã duyệt nhanh ${approvedCount}/${ids.length} câu hỏi hợp lệ.`);
          })}>Duyệt tất cả câu hợp lệ ({reviewableQuestions.length})</button>}
          {editable && flaggedUnreviewedCount > 0 && <p className="notice warning">Có {flaggedUnreviewedCount} câu AI gắn cờ cần giáo viên rà soát riêng — không nằm trong nút duyệt nhanh.</p>}
          <p className="muted">Bản nháp mới không thay đổi nội dung học sinh đang làm.</p>
        </aside>
        <section className="card question-edit-panel">{question ? <>
          <div className="section-heading"><h2>Câu hỏi {selectedIndex + 1}</h2><span className={`badge ${question.isReviewed ? 'success' : 'warning'}`}>{question.isReviewed ? 'Đã duyệt nháp' : 'Cần duyệt'}</span></div>
          <QuestionFields question={question} index={selectedIndex} onChange={updateQuestion} points={snapshot.defaultPoints} types={snapshot.questionTypes} classId={scope.classId} disabled={!editable || blocked}/>
          {question.sourceRef && (
            <QuestionEvidenceBox
              title={question.sourceRef.displayText || question.sourceRef.documentTitle}
              version={question.sourceRef.versionNumber}
              locator={question.sourceRef.locator}
              pageNumber={question.sourceRef.pageNumber}
              quotes={question.sourceRef.quotes}
              accessScope={question.sourceRef.accessScope}
              onPreview={(page, highlightQuote) =>
                openSource(question.sourceRef!.documentId, question.sourceRef!.versionNumber, page, {
                  accessScope: question.sourceRef!.accessScope,
                  highlightQuote,
                })
              }
            />
          )}
          <div className="actions">
            <button className="button" type="button" disabled={selectedIndex === 0} onClick={() => moveQuestion(-1)}>↑ Lên trên</button>
            <button className="button" type="button" disabled={selectedIndex === total - 1} onClick={() => moveQuestion(1)}>↓ Xuống dưới</button>
            <button className="button" type="button" onClick={() => {
              const cloned = clonePracticeQuestion(question);
              const next = [...content.questions];
              next.splice(selectedIndex + 1, 0, cloned);
              setContent({ ...content, questions: next });
              setSelectedId(cloned.id);
            }}>Nhân bản câu hỏi</button>
            <button className="button danger" type="button" onClick={() => setRemoveOpen(true)}>Xóa câu hỏi</button>
          </div>
          <button className="button primary" type="button" data-action="review-question" disabled={blocked || !isDraft || Boolean(questionIssue)} title={questionIssue ?? undefined} onClick={() => void action(async () => { const id = question.id; const saved = await saveCurrent(); const token = generation.current; const reviewedSnapshot = await adapter.practiceAuthoring.review({ ...scope, expectedRevision: saved.revision, questionId: id, approved: !question.isReviewed || dirty }); if (generation.current !== token) return; adopt(reviewedSnapshot); setNotice('Trạng thái duyệt đã được xác nhận cho nội dung vừa lưu.'); })}>{question.isReviewed && !dirty ? 'Bỏ duyệt câu hỏi' : 'Duyệt câu hỏi này'}</button>
        </> : <StatePanel title="Chưa có câu hỏi" message="Thêm câu hỏi để bắt đầu soạn bài."/>}</section>
        <aside className="card authoring-ai">
          <h2>✧ Trợ lý Lumi</h2>
          <label>Nguồn tài liệu sinh câu hỏi
            <select className="input" value={sourceId} onChange={e => { setSourceId(e.target.value); setProposals([]); setAiShortages([]); setRegenDraftId(null); }}>
              <option value="">Chọn nguồn đã sẵn sàng</option>
              {classSources.length > 0 && <optgroup label="Tài liệu đã chia sẻ với lớp">{classSources.map(s => <option key={`${s.id}:${s.version}`} value={`${s.id}@${s.version}`} disabled={!s.isReady}>{s.title} · v{s.version}{s.isReady ? '' : ' · Chưa sẵn sàng'}</option>)}</optgroup>}
              {librarySources.length > 0 && <optgroup label="Thư viện cá nhân (học sinh không thấy)">{librarySources.map(s => <option key={`${s.id}:${s.version}`} value={`${s.id}@${s.version}`} disabled={!s.isReady}>{s.title} · v{s.version}{s.isReady ? '' : ' · Chưa sẵn sàng'}</option>)}</optgroup>}
            </select>
          </label>
          {selectedSource && (
            <div className="actions">
              <button
                className="button small"
                type="button"
                onClick={() => openSource(selectedSource.id, selectedSource.version, undefined, { accessScope: selectedSource.accessScope })}
              >
                Đọc nguồn đã chọn
              </button>
              {selectedSource.accessScope === 'TEACHER_LIBRARY' && (
                <span className="badge info">Thư viện cá nhân · học sinh không thấy tên hoặc file gốc</span>
              )}
            </div>
          )}
          <div className="authoring-ai-row">
            <label>Loại câu hỏi<select className="input" value={proposalType} onChange={e => { const type = snapshot.questionTypes.find(t => t === e.target.value); if (type) setProposalType(type); }}>{snapshot.questionTypes.map(type => <option key={type} value={type} disabled={!quizContentAllows(proposalContent, type)}>{QUESTION_LABELS[type]}</option>)}</select></label>
            <label>Số lượng (1–10)<input className="input" type="number" min={1} max={10} value={proposalCount} onChange={e => setProposalCount(Math.min(10, Math.max(1, Number(e.target.value) || 1)))}/></label>
          </div>
          <div className="authoring-ai-row authoring-ai-split">
            <label>Nội dung câu hỏi
              <select className="input" value={proposalContent} onChange={e => { const content = e.target.value as QuizContent; setProposalContent(content); if (!quizContentAllows(content, proposalType)) setProposalType('short_answer'); }}>
                {(Object.keys(QUIZ_CONTENT_LABELS) as QuizContent[]).map(content => <option key={content} value={content}>{QUIZ_CONTENT_LABELS[content]}</option>)}
              </select>
            </label>
            <label>Mức độ
              <select className="input" value={proposalLevel} onChange={e => setProposalLevel(e.target.value as 'auto' | QuizLevel)}>
                <option value="auto">Tự động phân bổ</option>
                {(Object.keys(QUIZ_LEVEL_LABELS) as QuizLevel[]).map(lvl => <option key={lvl} value={lvl}>{QUIZ_LEVEL_LABELS[lvl]}</option>)}
              </select>
            </label>
          </div>
          {sections.length > 0 && <label>Chương / Mục (tuỳ chọn)
            <select className="input" value={selectedSectionKey} onChange={e => setSelectedSectionKey(e.target.value)}>
              <option value="">Toàn bộ tài liệu</option>
              {sections.map(section => {
                const key = JSON.stringify(section.sectionPath);
                const units = proposalContent === 'exercise' ? section.exerciseUnits : proposalContent === 'theory' ? section.theoryUnits : section.theoryUnits + section.exerciseUnits;
                return <option key={key} value={key}>{section.label}{units > 0 ? ` (${units} đoạn)` : ''}</option>;
              })}
            </select>
          </label>}
          {proposalContent !== 'theory' && <p className="muted">AI viết bài mới cùng dạng với bài tập trong sách (đổi số liệu) và tự kiểm tra đáp án bằng phép tính. Chỉ hỗ trợ Một đáp án và Trả lời ngắn; hãy kiểm tra kỹ trước khi duyệt.</p>}
          <label>Trọng tâm cần chú ý (tuỳ chọn)
            <textarea className="input" rows={2} maxLength={300} value={proposalFocus} placeholder="Ví dụ: định luật II Newton, phần bài tập vận dụng về lực ma sát" onChange={e => setProposalFocus(e.target.value)}/>
          </label>
          <div className="authoring-ai-checks">
            <label className="authoring-inline-check"><input type="checkbox" checked={explanationsEnabled} onChange={e => setExplanationsEnabled(e.target.checked)}/>Kèm lời giải thích</label>
            <label className="authoring-inline-check"><input type="checkbox" checked={allowFactReuse} onChange={e => setAllowFactReuse(e.target.checked)}/>Khai thác nhiều góc độ nếu bài ngắn</label>
          </div>
          <button className="button ai" type="button" disabled={busy || !selectedSource?.isReady || !editable || !proposalTypeAllowed} onClick={() => void action(async () => {
            const saved = await saveCurrent();
            const token = generation.current;
            const count = Math.min(10, Math.max(1, proposalCount));
            const controller = new AbortController();
            aiAbortRef.current = controller;
            setAiShortages([]);
            setRegenDraftId(null);
            const common = {
              ...scope,
              expectedRevision: saved.revision,
              sourceId: selectedSource!.id,
              sourceVersion: selectedSource!.version,
              type: proposalType,
              focusTopic: proposalFocus,
              content: proposalContent,
              level: proposalLevel === 'auto' ? undefined : proposalLevel,
              sectionPaths: selectedSection ? [selectedSection.sectionPath] : undefined,
              explanations: explanationsEnabled,
              allowFactReuse,
              signal: controller.signal,
              onProgress: (p: QuizJobProgress) => { if (generation.current === token) setAiProgress(p); },
              onShortages: (s: QuizShortage[]) => { if (generation.current === token) setAiShortages(s); },
            };
            try {
              const items = count > 1 && adapter.practiceAuthoring.proposeBatch
                ? await adapter.practiceAuthoring.proposeBatch({ ...common, count })
                : [await adapter.practiceAuthoring.propose(common)];
              if (generation.current === token) setProposals(items);
            } catch (err) {
              if (isAbortError(err)) {
                if (generation.current === token) setNotice('Đã hủy quá trình sinh câu hỏi AI.');
                return;
              }
              throw err;
            } finally {
              if (aiAbortRef.current === controller) aiAbortRef.current = null;
              if (generation.current === token) setAiProgress(null);
            }
          })}>Đề xuất {proposalCount > 1 ? `${proposalCount} câu hỏi` : 'câu hỏi'}</button>
          {aiProgress && <div className="ai-progress-box" role="status">
            <p className="muted">{quizStageLabel(aiProgress)}</p>
            <button className="button small" type="button" onClick={() => aiAbortRef.current?.abort()}>Hủy sinh</button>
          </div>}
          {aiShortages.length > 0 && <p className="notice warning">{summarizeQuizShortages(aiShortages)}</p>}
          {proposals.length > 0 && <div className="proposal-list">
            {proposals.length > 1 && <div className="actions"><button className="button small primary" type="button" onClick={() => {
              const appended = proposals.map(item => ({ ...item.question, isReviewed: false, ...(item.aiMeta ? { aiMeta: item.aiMeta } : {}) }));
              setContent({ ...content, questions: [...content.questions, ...appended] });
              setSelectedId(appended[0].id);
              setProposals([]);
            }}>Thêm tất cả vào bản nháp ({proposals.length})</button><button className="button small" type="button" onClick={() => setProposals([])}>Xóa gợi ý</button></div>}
            {proposals.map(item => {
              const meta = item.aiMeta;
              const statusBadge = meta?.status === 'ACCEPTED' || meta?.status === 'EDITED_ACCEPTED'
                ? <span className="badge success">Giáo viên đã duyệt</span>
                : meta?.status === 'PASSED'
                  ? <span className="badge info">Đạt kiểm tra tự động (chờ GV duyệt)</span>
                  : meta?.status === 'FLAGGED'
                    ? <span className="badge warning">Cần kiểm tra kỹ</span>
                    : <span className="badge warning">Chờ giáo viên rà soát</span>;
              return <div key={item.id} className="proposal-card">
                <div className="proposal-badges">
                  {statusBadge}
                  {meta && <span className="badge">{QUIZ_LEVEL_LABELS[meta.level]}</span>}
                  {meta?.source === 'exercise' && <span className="badge info">Biến thể bài tập</span>}
                  {meta && meta.regenerations > 0 && <span className="badge">Sinh lại lần {meta.regenerations}</span>}
                </div>
                {meta && meta.flags.length > 0 && <div className="proposal-flags">
                  {meta.flags.map(flag => <span key={flag} className="badge warning">{QUIZ_FLAG_LABELS[flag] ?? flag}</span>)}
                </div>}
                <MathText as="p" text={item.question.prompt} />
                <QuestionBlocks blocks={item.question.blocks} options={'options' in item.question ? choiceOptionRefs(item.question.options) : undefined} />
                <p><strong>Đáp án dự kiến:</strong> <MathText text={answerKeyText(item.question)} /></p>
                {item.question.explanation && <MathText as="p" text={item.question.explanation} />}
                {item.question.sourceRef && (
                  <QuestionEvidenceBox
                    title={item.question.sourceRef.displayText || item.question.sourceRef.documentTitle}
                    version={item.question.sourceRef.versionNumber}
                    locator={item.question.sourceRef.locator}
                    pageNumber={item.question.sourceRef.pageNumber}
                    quotes={item.question.sourceRef.quotes}
                    accessScope={item.question.sourceRef.accessScope}
                    onPreview={(page, highlightQuote) =>
                      openSource(item.question.sourceRef!.documentId, item.question.sourceRef!.versionNumber, page, {
                        accessScope: item.question.sourceRef!.accessScope,
                        highlightQuote,
                      })
                    }
                  />
                )}
                {regenDraftId === item.id && <div className="proposal-regen-box">
                  <input
                    className="input"
                    type="text"
                    maxLength={300}
                    placeholder="Ghi chú sửa (tuỳ chọn), vd: đổi số liệu dễ hơn"
                    value={regenInstruction}
                    onChange={e => setRegenInstruction(e.target.value)}
                  />
                  <div className="actions">
                    <button className="button small primary" type="button" disabled={busy} onClick={() => void action(async () => {
                      if (!adapter.practiceAuthoring.regenerateProposal) return;
                      const saved = await saveCurrent();
                      const token = generation.current;
                      const replacement = await adapter.practiceAuthoring.regenerateProposal({
                        ...scope,
                        expectedRevision: saved.revision,
                        draftId: item.aiMeta!.draftId,
                        sourceId: item.sourceId,
                        sourceVersion: item.sourceVersion,
                        type: item.question.type,
                        instruction: regenInstruction,
                      });
                      if (generation.current === token) {
                        setProposals(prev => prev.map(p => p.id === item.id ? replacement : p));
                        setRegenDraftId(null);
                        setRegenInstruction('');
                      }
                    })}>Tạo lại câu này</button>
                    <button className="button small" type="button" disabled={busy} onClick={() => { setRegenDraftId(null); setRegenInstruction(''); }}>Đóng</button>
                  </div>
                </div>}
                <div className="actions">
                  <button className="button small primary" type="button" onClick={() => {
                    setContent({ ...content, questions: [...content.questions, { ...item.question, isReviewed: false, ...(item.aiMeta ? { aiMeta: item.aiMeta } : {}) }] });
                    setSelectedId(item.question.id);
                    setProposals(prev => prev.filter(p => p.id !== item.id));
                  }}>Thêm vào bản nháp và sửa</button>
                  {adapter.practiceAuthoring.regenerateProposal && meta && <button className="button small" type="button" disabled={busy} onClick={() => {
                    setRegenDraftId(prev => prev === item.id ? null : item.id);
                    setRegenInstruction('');
                  }}>Sinh lại câu này</button>}
                  <button className="button small" type="button" onClick={() => setProposals(prev => prev.filter(p => p.id !== item.id))}>Loại gợi ý</button>
                </div>
              </div>;
            })}
            <p className="muted">Sau khi thêm, giáo viên duyệt câu hỏi trong bản nháp trước khi công bố.</p>
          </div>}
        </aside>
      </div>
    </fieldset>
    <Dialog open={preview} title="Xem trước bài luyện tập" onClose={() => setPreview(false)} className="practice-preview"><p>Nội dung hiện đang soạn · {dirty ? 'Có thay đổi chưa lưu' : snapshot.editor.versionLabel}</p><div className="practice-preview-scroll">{content.questions.map((q, i) => <QuestionRenderer key={q.id} question={{ ...q, sourceRef: undefined, sourceReference: undefined }} questionNumber={i + 1} readOnly/>)}</div></Dialog>
    <Dialog open={reviewOpen} title="Rà soát trước khi công bố" onClose={() => setReviewOpen(false)}><p>{reviewed}/{total} câu đã duyệt. {dirty ? 'Lưu và duyệt các thay đổi trước khi công bố.' : ''}</p>{content.questions.map((q, i) => <button className="button review-row" key={q.id} onClick={() => { setSelectedId(q.id); setReviewOpen(false); }}>Câu {i + 1}: {q.isReviewed ? 'Đã duyệt' : 'Cần duyệt'} · {q.prompt || 'Chưa có nội dung'}</button>)}<button className="button primary" disabled={!canPublish} onClick={() => { setReviewOpen(false); setPublishOpen(true); }}>Tiếp tục công bố</button></Dialog>
    <Dialog open={publishOpen} title="Công bố bài luyện tập?" busy={busy} onClose={() => setPublishOpen(false)}><p>Công bố phiên bản {snapshot.editor.currentVersionNumber} với đúng {total} câu đã duyệt. Các lượt học sinh đang làm giữ nguyên phiên bản đã bắt đầu.</p><ErrorNotice message={error}/><div className="actions"><button className="button" disabled={busy} onClick={() => setPublishOpen(false)}>Quay lại</button><button className="button primary" disabled={busy || !canPublish} onClick={() => void action(async () => { const token = generation.current; await adapter.practiceAuthoring.publish({ ...scope, expectedRevision: snapshot.revision }); if (generation.current !== token) return; draftStore.remove(draftKey); setPublishOpen(false); router.pushConfirmed(`/teacher/classes/${scope.classId}/activities`); })}>Xác nhận công bố</button></div></Dialog>
    <Dialog open={removeOpen} title="Xóa câu hỏi khỏi bản nháp?" onClose={() => setRemoveOpen(false)}><p>Câu hỏi chỉ được xóa khỏi bản đang soạn.</p><button className="button danger" onClick={() => { const next = content.questions.filter(q => q.id !== selectedId); setContent({ ...content, questions: next }); setSelectedId(next[Math.min(selectedIndex, next.length - 1)]?.id ?? ''); setRemoveOpen(false); }}>Xóa câu hỏi</button></Dialog>
    <Dialog open={replaceOpen} title="Đối chiếu bản nháp" onClose={() => setReplaceOpen(false)}><p>Bản đang soạn vẫn được giữ. Chỉ thay bằng nội dung trên máy chủ khi bạn đã đối chiếu xong.</p>{remote && <div className="card"><strong>{remote.editor.title}</strong><p>{remote.editor.questions.length} câu · {remote.editor.reviewedCount} đã duyệt</p></div>}<div className="actions"><button className="button" onClick={() => setReplaceOpen(false)}>Giữ bản đang soạn</button><button className="button primary" onClick={() => { if (remote) adopt(remote); setReplaceOpen(false); setError(null); }}>Dùng bản trên máy chủ</button></div></Dialog>
    <ClassSourcePreviewDialog request={sourcePreview} onClose={() => setSourcePreview(null)}/>
    <Dialog open={exportOpen} onClose={() => setExportOpen(false)} title="Xuất bài luyện tập PDF & Mã nguồn LaTeX" className="practice-preview">
      <ExamPdfExportPanel
        classId={scope.classId}
        activityId={scope.practiceId}
        versionId={snapshot.editor.versionId}
        questionsForLint={content.questions.map(item => ({
          id: item.id,
          type: item.type,
          prompt: item.prompt,
          explanation: item.explanation ?? '',
          rubric: 'rubric' in item ? (item.rubric ?? '') : '',
          options: 'options' in item ? item.options : [],
          statements: 'statements' in item ? item.statements : [],
        }))}
        defaultHeader={{ examName: content.title, subjectName: content.topic }}
        disabled={isDraft && (dirty || !snapshot.editor.canPublish || reviewed < total)}
        disabledReason={dirty ? 'Lưu các thay đổi bản nháp trước khi xuất PDF.' : isDraft && reviewed < total ? 'Cần duyệt đủ tất cả câu hỏi trước khi xuất PDF (Quy tắc D1).' : undefined}
      />
    </Dialog>
  </div>;
}
