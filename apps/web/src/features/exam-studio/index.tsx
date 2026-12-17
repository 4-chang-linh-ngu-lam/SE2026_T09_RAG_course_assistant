'use client';

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import Link from 'next/link';
import type { RouteDefinition } from '@/config/routes';
import { errorMessage } from '@/lib/api/errors';
import { adapter } from '@/lib/data';
import type { QuizContent, QuizSectionSummary, Role, RouteParams, User, WorkspaceData } from '@/lib/domain';
import {
  buildMatrixFromPreset,
  defaultSchoolYearLabel,
  inferExamSubject,
  resolveApiSubject,
  subjectVisualSupport,
  type ExamDraftItem,
  type ExamMatrixCell,
  type ExamPaperExportReceipt,
  type ExamPaperHeader,
  type ExamPreflightResult,
  type ExamPreset,
  type ExamQuizJob,
  type ExamStudioContext,
} from '@/lib/exam-studio';
import { useClassSummary } from '@/components/class-summary-context';
import { ErrorNotice, StatePanel } from '@/components/ui';
import { ClassSourcePreviewDialog, type SourcePreviewRequest } from '@/features/document/class-source-preview';
import { MatrixStep } from './components/matrix-step';
import { ReviewStep } from './components/review-step';
import { PublishStep } from './components/publish-step';
import './exam-studio.css';

// Cell regeneration leaves these drafts untouched (AI service `_REVIEWED_OR_EXPORTED`).
const CELL_LOCKED_STATUSES: ReadonlySet<ExamDraftItem['status']> = new Set([
  'ACCEPTED', 'EDITED_ACCEPTED', 'EXPORT_PENDING', 'EXPORTED', 'REJECTED', 'BLOCKED',
]);

type Props = {
  route: RouteDefinition;
  data: WorkspaceData | null;
  role: Role;
  reload(): void;
  params: RouteParams;
  user: User;
};

export function ExamStudioFeature({ params }: Props) {
  const classId = params.classId ?? '';
  const [context, setContext] = useState<ExamStudioContext | null>(null);
  const [loading, setLoading] = useState(true);
  const [step, setStep] = useState<1 | 2 | 3 | 4>(1);
  const [selectedPresetId, setSelectedPresetId] = useState('');
  const [paperHeader, setPaperHeader] = useState<ExamPaperHeader>(() => ({
    departmentName: '',
    schoolName: '',
    examName: '',
    subjectName: '',
    schoolYear: defaultSchoolYearLabel(),
    durationMinutes: 90,
  }));
  const [selectedVersionIds, setSelectedVersionIds] = useState<string[]>([]);
  const [sections, setSections] = useState<QuizSectionSummary[]>([]);
  const [loadingSections, setLoadingSections] = useState(false);
  const [content, setContent] = useState<QuizContent>('mixed');
  const [subjectDomain, setSubjectDomain] = useState<string>('Khác');
  const [focusTopic, setFocusTopic] = useState('');
  const [allowFactReuse, setAllowFactReuse] = useState(false);
  const [explanations, setExplanations] = useState(true);
  const [matrix, setMatrix] = useState<ExamMatrixCell[]>([]);
  const [preflight, setPreflight] = useState<ExamPreflightResult | null>(null);
  const [preflightBusy, setPreflightBusy] = useState(false);

  const [activeJob, setActiveJob] = useState<ExamQuizJob | null>(null);
  const [drafts, setDrafts] = useState<ExamDraftItem[]>([]);
  const [busy, setBusy] = useState(false);
  const [receipt, setReceipt] = useState<ExamPaperExportReceipt | null>(null);
  const [exportIdempotencyKey, setExportIdempotencyKey] = useState<string>(() => crypto.randomUUID());
  const [sourcePreview, setSourcePreview] = useState<SourcePreviewRequest | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const alive = useRef(true);

  useClassSummary(context?.classSummary, loading && !error);

  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; };
  }, []);

  const loadContext = useCallback(async (signal?: AbortSignal) => {
    if (!adapter.examStudio || !classId) {
      setLoading(false);
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const ctx = await adapter.examStudio.loadContext(classId, signal);
      if (!alive.current || signal?.aborted) return;
      setContext(ctx);
      if (ctx.presets.length && !selectedPresetId) {
        const first = ctx.presets[0];
        setSelectedPresetId(first.id);
        setSubjectDomain(prev => (prev === 'Khác' ? inferExamSubject(first.id, ctx.classSummary.name) : prev));
        setPaperHeader(prev => ({
          ...prev,
          examName: prev.examName || first.label,
          durationMinutes: first.durationMinutes,
          subjectName: prev.subjectName || ctx.classSummary.name,
        }));
        setMatrix(buildMatrixFromPreset(first, ['Nội dung trọng tâm tài liệu'], 'theory'));
      }
    } catch (err) {
      if (alive.current && !signal?.aborted) setError(errorMessage(err));
    } finally {
      if (alive.current && !signal?.aborted) setLoading(false);
    }
  }, [classId, selectedPresetId]);

  useEffect(() => {
    const controller = new AbortController();
    void loadContext(controller.signal);
    return () => controller.abort();
  }, [loadContext]);

  useEffect(() => {
    if (!adapter.examStudio || !selectedVersionIds.length) {
      setSections([]);
      return;
    }
    const studio = adapter.examStudio;
    const controller = new AbortController();
    setLoadingSections(true);
    void studio
      .listSections({ classId, documentVersionIds: selectedVersionIds, content, signal: controller.signal })
      .then(items => {
        if (!controller.signal.aborted && alive.current) {
          setSections(items);
          const isPlaceholder = (sec: string | string[]) => {
            const label = (Array.isArray(sec) ? sec.join(' > ') : sec).trim();
            return label === 'Nội dung tài liệu' || label === 'Nội dung trọng tâm tài liệu';
          };
          const realItems = items.filter(s => !isPlaceholder(s.sectionPath));
          const usable = realItems.length ? realItems : items;
          if (usable.length) {
            setMatrix(prev => {
              const allPlaceholder = prev.length > 0 && prev.every(cell => isPlaceholder(cell.section));
              if (!allPlaceholder) return prev;
              const picked = usable.slice(0, 6);
              return prev.map((cell, idx) => ({
                ...cell,
                section: picked[idx % picked.length].sectionPath,
              }));
            });
          }
        }
      })
      .catch(() => {
        if (!controller.signal.aborted && alive.current) setSections([]);
      })
      .finally(() => {
        if (!controller.signal.aborted && alive.current) setLoadingSections(false);
      });
    return () => controller.abort();
  }, [classId, selectedVersionIds, content]);

  const loadJobAndDrafts = useCallback(async (jobId: string, signal?: AbortSignal) => {
    if (!adapter.examStudio) return;
    const [job, items] = await Promise.all([
      adapter.examStudio.getExamJob({ classId, jobId, signal }),
      adapter.examStudio.listJobDrafts({ classId, jobId, signal }),
    ]);
    if (!alive.current || signal?.aborted) return;
    setActiveJob(job);
    setDrafts(items);
  }, [classId]);

  useEffect(() => {
    if (!activeJob || (activeJob.status !== 'QUEUED' && activeJob.status !== 'RUNNING')) return;
    const controller = new AbortController();
    const timer = setTimeout(() => {
      void loadJobAndDrafts(activeJob.id, controller.signal).catch(() => undefined);
    }, 2000);
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [activeJob, loadJobAndDrafts]);

  const selectedPreset = useMemo(
    () => context?.presets.find(p => p.id === selectedPresetId),
    [context, selectedPresetId],
  );

  if (!adapter.examStudio) {
    return (
      <StatePanel
        title="Xưởng sinh đề chưa khả dụng"
        message="Bộ chuyển đổi dữ liệu hiện tại chưa bật cổng AI Exam Studio."
      >
        <Link className="button" href={`/teacher/classes/${classId}/activities`}>Về Hoạt động học tập</Link>
      </StatePanel>
    );
  }

  if (loading && !context) {
    return <StatePanel busy title="Đang tải dữ liệu Xưởng sinh đề THPT…" />;
  }

  if (!context) {
    return (
      <StatePanel title="Chưa thể mở Xưởng sinh đề" message={error ?? 'Không tải được ngữ cảnh lớp học.'}>
        <button type="button" className="button primary" onClick={() => void loadContext()}>Thử lại</button>
      </StatePanel>
    );
  }

  const studio = adapter.examStudio;

  /** Preset matrix over the first `limit` discovered sections; exercise rows only where a section has exercises. */
  function presetMatrix(preset: ExamPreset, limit: number): ExamMatrixCell[] {
    const realSections = sections.filter(s => s.sectionPath.join(' > ').trim() !== 'Nội dung tài liệu');
    const pool = realSections.length ? realSections : sections;
    const picked = pool.slice(0, limit);
    if (!picked.length) return buildMatrixFromPreset(preset, ['Nội dung tài liệu'], content, () => false);
    return buildMatrixFromPreset(preset, picked.map(s => s.sectionPath), content, index => (picked[index]?.exerciseUnits ?? 0) > 0);
  }

  function buildBlueprintPayload() {
    if (!selectedPreset) return undefined;
    return {
      preset_id: selectedPreset.id,
      title: paperHeader.examName || selectedPreset.label,
      exam_format: selectedPreset.examFormat,
      scoring_rules: selectedPreset.scoringRules,
      duration_minutes: paperHeader.durationMinutes ?? selectedPreset.durationMinutes,
      sections: selectedPreset.sections.map(s => ({
        key: s.sectionKey,
        title: s.title,
        item_type: s.itemType,
        points_per_item: s.pointsPerItem,
        shuffle_items: s.shuffleItems,
        shuffle_options: s.shuffleOptions,
      })),
    };
  }

  function handleSubjectDomainChange(next: string) {
    setSubjectDomain(next);
    setPreflight(null);
    if (subjectVisualSupport(next) === null) {
      setMatrix(prev =>
        prev.map(cell => {
          if (cell.visualMode !== 'prefer' && cell.visualMode !== 'required') return cell;
          const nextCell = { ...cell };
          delete nextCell.visualMode;
          return nextCell;
        }),
      );
    }
  }

  async function runPreflight() {
    if (!selectedVersionIds.length || !matrix.length || preflightBusy) return;
    setPreflightBusy(true);
    setError(null);
    try {
      const result = await studio.preflight({
        classId,
        purpose: 'ASSESSMENT_DRAFT',
        subject: resolveApiSubject(subjectDomain, paperHeader.subjectName || context!.classSummary.name),
        documentVersionIds: selectedVersionIds,
        content,
        focusTopic,
        explanations,
        allowFactReuse,
        matrix,
        jobMode: 'THPT_EXAM',
        blueprint: buildBlueprintPayload(),
      });
      if (alive.current) setPreflight(result);
    } catch (err) {
      if (alive.current) setError(errorMessage(err));
    } finally {
      if (alive.current) setPreflightBusy(false);
    }
  }

  async function createExamJob() {
    if (!selectedVersionIds.length || !matrix.length || busy) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    setReceipt(null);
    setExportIdempotencyKey(crypto.randomUUID());
    try {
      const created = await studio.createExamJob({
        classId,
        purpose: 'ASSESSMENT_DRAFT',
        subject: resolveApiSubject(subjectDomain, paperHeader.subjectName || context!.classSummary.name),
        documentVersionIds: selectedVersionIds,
        content,
        focusTopic,
        explanations,
        allowFactReuse,
        matrix,
        jobMode: 'THPT_EXAM',
        blueprint: buildBlueprintPayload(),
      });
      if (!alive.current) return;
      await loadJobAndDrafts(created.id);
      if (!alive.current) return;
      setStep(3);
    } catch (err) {
      if (alive.current) setError(errorMessage(err));
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  async function openExistingJob(jobId: string) {
    if (!jobId || busy) return;
    setBusy(true);
    setError(null);
    setReceipt(null);
    setExportIdempotencyKey(crypto.randomUUID());
    try {
      await loadJobAndDrafts(jobId);
      if (alive.current) setStep(3);
    } catch (err) {
      if (alive.current) setError(errorMessage(err));
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  return (
    <div className="exam-studio-workspace">
      <header className="card exam-studio-hero">
        <div>
          <Link href={`/teacher/classes/${classId}/activities`}>← Về Hoạt động học tập</Link>
          <h1>Xưởng sinh đề THPT 2025 &amp; LaTeX</h1>
          <p className="muted">
            Sinh đề quy mô lớn theo ma trận 2 chiều từ nhiều tài liệu, rà soát bắt buộc (Quy tắc D1), xuất song song sang Learning và PDF LaTeX nhiều mã đề.
          </p>
        </div>
        {context.recentJobs.length > 0 && (
          <label>
            Mở lại phiên sinh đề gần đây
            <select
              className="input"
              value={activeJob?.id ?? ''}
              onChange={e => void openExistingJob(e.target.value)}
            >
              <option value="">Chọn phiên trong lớp…</option>
              {context.recentJobs.map(j => (
                <option key={j.id} value={j.id}>
                  {j.jobMode} · {j.completedItems}/{j.totalItems} câu · {j.status}
                </option>
              ))}
            </select>
          </label>
        )}
      </header>

      <nav className="exam-studio-stepper" aria-label="Quy trình 4 bước sinh đề">
        <button
          type="button"
          className={`exam-studio-step-btn ${step === 1 ? 'is-active' : ''}`}
          onClick={() => setStep(1)}
        >
          <strong>Bước 1 · Khung đề &amp; Nguồn</strong>
          <small>{selectedPreset?.label ?? 'Chọn khung THPT'}</small>
        </button>
        <button
          type="button"
          className={`exam-studio-step-btn ${step === 2 ? 'is-active' : ''}`}
          disabled={!selectedVersionIds.length}
          onClick={() => setStep(2)}
        >
          <strong>Bước 2 · Ma trận &amp; Pre-flight</strong>
          <small>{matrix.reduce((s, r) => s + r.count, 0)} câu · {matrix.length} ô</small>
        </button>
        <button
          type="button"
          className={`exam-studio-step-btn ${step === 3 ? 'is-active' : ''}`}
          disabled={!activeJob}
          onClick={() => setStep(3)}
        >
          <strong>Bước 3 · Rà soát &amp; Critic</strong>
          <small>{activeJob ? `${activeJob.completedItems}/${activeJob.totalItems} câu` : 'Chưa sinh đề'}</small>
        </button>
        <button
          type="button"
          className={`exam-studio-step-btn ${step === 4 ? 'is-active' : ''}`}
          disabled={!activeJob || !drafts.some(d => d.status === 'ACCEPTED' || d.status === 'EDITED_ACCEPTED' || d.status === 'EXPORTED')}
          onClick={() => setStep(4)}
        >
          <strong>Bước 4 · Xuất Online &amp; PDF LaTeX</strong>
          <small>{receipt ? 'Đã xuất Learning' : 'Sẵn sàng xuất'}</small>
        </button>
      </nav>

      <ErrorNotice message={error} />
      {notice && <p className="notice" role="status">{notice}</p>}

      {(step === 1 || step === 2) && (
        <MatrixStep
          step={step}
          classId={classId}
          presets={context.presets}
          selectedPresetId={selectedPresetId}
          onSelectPreset={preset => {
            setSelectedPresetId(preset.id);
            if (preset.id === 'thpt_2025_toan') {
              setSubjectDomain(prev => (prev === 'Khác' ? 'Toán học' : prev));
            }
            setPaperHeader(prev => ({
              ...prev,
              examName: preset.label,
              durationMinutes: preset.durationMinutes,
            }));
            setMatrix(presetMatrix(preset, 6));
            setPreflight(null);
          }}
          subjectDomain={subjectDomain}
          onSubjectDomainChange={handleSubjectDomainChange}
          paperHeader={paperHeader}
          onHeaderChange={setPaperHeader}
          sources={context.sources}
          selectedVersionIds={selectedVersionIds}
          onToggleSource={versionId => {
            setSelectedVersionIds(prev => prev.includes(versionId) ? prev.filter(id => id !== versionId) : [...prev, versionId]);
            setPreflight(null);
          }}
          onPreviewSource={setSourcePreview}
          sections={sections}
          loadingSections={loadingSections}
          content={content}
          onContentChange={value => {
            setContent(value);
            setPreflight(null);
          }}
          focusTopic={focusTopic}
          onFocusTopicChange={setFocusTopic}
          allowFactReuse={allowFactReuse}
          onAllowFactReuseChange={v => {
            setAllowFactReuse(v);
            setPreflight(null);
          }}
          explanations={explanations}
          onExplanationsChange={setExplanations}
          matrix={matrix}
          onMatrixChange={next => {
            setMatrix(next);
            setPreflight(null);
          }}
          onAutoFillMatrix={() => {
            if (!selectedPreset) return;
            setMatrix(presetMatrix(selectedPreset, 8));
            setPreflight(null);
          }}
          preflight={preflight}
          preflightBusy={preflightBusy}
          onRunPreflight={() => void runPreflight()}
          creatingJob={busy}
          onCreateJob={() => void createExamJob()}
          onStepChange={s => setStep(s)}
        />
      )}

      {step === 3 && activeJob && (
        <ReviewStep
          classId={classId}
          job={activeJob}
          drafts={drafts}
          sources={context.sources}
          busy={busy}
          onCancelJob={() => void (async () => {
            setBusy(true);
            try {
              await studio.cancelExamJob({ classId, jobId: activeJob.id });
              await loadJobAndDrafts(activeJob.id);
            } catch (err) {
              if (alive.current) setError(errorMessage(err));
            } finally {
              if (alive.current) setBusy(false);
            }
          })()}
          onRefresh={() => void loadJobAndDrafts(activeJob.id).catch(err => setError(errorMessage(err)))}
          onReviewBatchAccept={draftIds => void (async () => {
            setBusy(true);
            setError(null);
            try {
              const res = await studio.reviewBatch({ classId, jobId: activeJob.id, draftIds, decision: 'accept' });
              await loadJobAndDrafts(activeJob.id);
              if (alive.current) setNotice(`Đã duyệt nhanh ${res.updated} câu hỏi đạt chuẩn.`);
            } catch (err) {
              if (alive.current) setError(errorMessage(err));
            } finally {
              if (alive.current) setBusy(false);
            }
          })()}
          onReviewDraft={async (draftId, decision, opts) => {
            setBusy(true);
            setError(null);
            try {
              await studio.reviewDraft({ classId, draftId, decision, reason: opts?.reason, editedItem: opts?.editedItem });
              await loadJobAndDrafts(activeJob.id);
              return true;
            } catch (err) {
              if (alive.current) setError(errorMessage(err));
              return false;
            } finally {
              if (alive.current) setBusy(false);
            }
          }}
          onRegenerateDraft={(draftId, instruction) => void (async () => {
            setBusy(true);
            setError(null);
            try {
              const target = drafts.find(d => d.id === draftId);
              if (target && target.status !== 'REGENERATE') {
                await studio.reviewDraft({ classId, draftId, decision: 'regenerate' });
              }
              const updated = await studio.regenerateDraft({ classId, draftId, instruction });
              if (!alive.current) return;
              setDrafts(prev => prev.map(d => d.id === updated.id ? updated : d));
              await loadJobAndDrafts(activeJob.id);
            } catch (err) {
              if (alive.current) setError(errorMessage(err));
            } finally {
              if (alive.current) setBusy(false);
            }
          })()}
          onRegenerateCell={(rowIndex, instruction) => void (async () => {
            setBusy(true);
            setError(null);
            // Drafts the server will regenerate: the cell's drafts not yet reviewed or exported.
            const targeted = drafts.filter(d => d.rowIndex === rowIndex && !CELL_LOCKED_STATUSES.has(d.status)).length;
            try {
              const updated = await studio.regenerateCell({ classId, jobId: activeJob.id, rowIndex, instruction });
              if (!alive.current) return;
              await loadJobAndDrafts(activeJob.id);
              const kept = targeted - updated.length;
              setNotice(
                kept > 0
                  ? `Đã sinh lại ${updated.length}/${targeted} câu thuộc ô ma trận #${rowIndex + 1}. ${kept} câu chưa sinh lại được nên giữ nguyên nội dung cũ; thầy/cô có thể thử lại.`
                  : `Đã sinh lại ${updated.length} câu thuộc ô ma trận #${rowIndex + 1}.`,
              );
            } catch (err) {
              if (alive.current) setError(errorMessage(err));
            } finally {
              if (alive.current) setBusy(false);
            }
          })()}
          onPreviewSource={setSourcePreview}
          onProceedToPublish={() => setStep(4)}
        />
      )}

      {step === 4 && activeJob && (
        <PublishStep
          classId={classId}
          drafts={drafts}
          defaultTitle={paperHeader.examName || selectedPreset?.label || 'Đề kiểm tra THPT'}
          defaultDurationMinutes={paperHeader.durationMinutes ?? selectedPreset?.durationMinutes ?? 90}
          defaultHeader={paperHeader}
          receipt={receipt}
          busy={busy}
          onExportPaper={input => void (async () => {
            setBusy(true);
            setError(null);
            try {
              const res = await studio.exportExamPaper({
                classId,
                jobId: activeJob.id,
                targetKind: input.targetKind,
                title: input.title,
                topic: input.topic,
                code: input.code,
                durationMinutes: input.durationMinutes,
                ...(input.formIndex !== undefined ? { formIndex: input.formIndex } : {}),
                paperHeader: { ...paperHeader, examName: input.title, durationMinutes: input.durationMinutes },
                idempotencyKey: exportIdempotencyKey,
              });
              if (!alive.current) return;
              setReceipt(res);
              setNotice('Đã tạo đề thi trên Learning! Hiện bạn có thể xuất PDF LaTeX hoặc mở trình chỉnh sửa Learning.');
            } catch (err) {
              if (alive.current) setError(errorMessage(err));
            } finally {
              if (alive.current) setBusy(false);
            }
          })()}
          onBackToReview={() => setStep(3)}
        />
      )}

      <ClassSourcePreviewDialog request={sourcePreview} onClose={() => setSourcePreview(null)} />
    </div>
  );
}
