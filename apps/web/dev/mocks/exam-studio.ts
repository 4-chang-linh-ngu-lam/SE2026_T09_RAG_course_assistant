import { ApiError } from '../../src/lib/api/errors';
import type {
  ExamDraftItem,
  ExamExportJob,
  ExamExportPort,
  ExamLatexLintResult,
  ExamPreflightResult,
  ExamPreset,
  ExamQuizJob,
  ExamStudioPort,
} from '../../src/lib/exam-studio';
import type { PreviewContext } from './context';

const MOCK_PRESETS: ExamPreset[] = [
  {
    id: 'thpt_2025_toan',
    label: 'Toán THPT 2025 (22 câu · 90 phút)',
    description: '12 câu chọn 1 đáp án (0.25đ) + 4 câu Đúng/Sai lũy tiến (4.0đ) + 6 câu Trả lời ngắn 4 ký tự (0.5đ).',
    durationMinutes: 90,
    examFormat: 'THPT_2025',
    scoringRules: { true_false_mode: 'tiered_2025' },
    totalItems: 22,
    totalPoints: 10,
    sections: [
      { sectionKey: 'PART_1', title: 'PHẦN I. Câu trắc nghiệm nhiều phương án lựa chọn.', itemType: 'single_choice', aiItemType: 'single_choice', count: 12, pointsPerItem: 0.25, shuffleItems: true, shuffleOptions: true },
      { sectionKey: 'PART_2', title: 'PHẦN II. Câu trắc nghiệm đúng sai.', itemType: 'true_false', aiItemType: 'true_false_4', count: 4, pointsPerItem: 1, shuffleItems: true, shuffleOptions: false },
      { sectionKey: 'PART_3', title: 'PHẦN III. Câu trắc nghiệm trả lời ngắn.', itemType: 'short_answer', aiItemType: 'short_answer', count: 6, pointsPerItem: 0.5, answerFormat: 'thpt_4char_numeric', shuffleItems: true, shuffleOptions: false },
    ],
  },
  {
    id: 'hybrid_70_30',
    label: 'Kiểm tra Giữa kỳ / Cuối kỳ 70-30 (24 câu · 45 phút)',
    description: '7.0đ trắc nghiệm (16 câu P.I + 2 câu P.II + 4 câu P.III) + 3.0đ Tự luận (2 câu P.IV).',
    durationMinutes: 45,
    examFormat: 'HYBRID',
    scoringRules: { true_false_mode: 'tiered_2025' },
    totalItems: 24,
    totalPoints: 10,
    sections: [
      { sectionKey: 'PART_1', title: 'PHẦN I. Câu trắc nghiệm nhiều phương án lựa chọn.', itemType: 'single_choice', aiItemType: 'single_choice', count: 16, pointsPerItem: 0.25, shuffleItems: true, shuffleOptions: true },
      { sectionKey: 'PART_2', title: 'PHẦN II. Câu trắc nghiệm đúng sai.', itemType: 'true_false', aiItemType: 'true_false_4', count: 2, pointsPerItem: 1, shuffleItems: true, shuffleOptions: false },
      { sectionKey: 'PART_3', title: 'PHẦN III. Câu trắc nghiệm trả lời ngắn.', itemType: 'short_answer', aiItemType: 'short_answer', count: 4, pointsPerItem: 0.25, answerFormat: 'thpt_4char_numeric', shuffleItems: true, shuffleOptions: false },
      { sectionKey: 'PART_4', title: 'PHẦN IV. Tự luận.', itemType: 'short_essay', aiItemType: 'short_essay', count: 2, pointsPerItem: 1.5, shuffleItems: false, shuffleOptions: false },
    ],
  },
];

export function createMockExamStudioPort(context: PreviewContext): ExamStudioPort {
  const jobs = new Map<string, ExamQuizJob>();
  const draftsByJob = new Map<string, ExamDraftItem[]>();

  function requireTeacher(classId: string) {
    const actor = context.actor();
    const cls = context.classSummary(classId);
    if (!cls || !actor.roles.includes('LECTURER') || !context.teachingRole(actor.id, classId)) {
      throw new ApiError('FORBIDDEN', 'Chỉ giáo viên được phân công mới có quyền mở Xưởng sinh đề.', 403);
    }
    return cls;
  }

  return {
    async loadContext(classId, signal) {
      signal?.throwIfAborted();
      const classSummary = requireTeacher(classId);
      const sources = context.sources(classId)
        .filter(s => s.isReady)
        .map(s => ({
          documentId: s.id,
          documentVersionId: `${s.id}-v${s.version}`,
          sourceId: `${s.id}-src`,
          title: s.title,
          versionNumber: s.version,
          accessScope: 'CLASS_GRANT' as const,
        }));
      return {
        classSummary,
        presets: structuredClone(MOCK_PRESETS),
        sources,
        recentJobs: [...jobs.values()].filter(j => j.classId === classId),
      };
    },
    async listSections({ documentVersionIds }) {
      return documentVersionIds.flatMap((id, idx) => [
        { documentVersionId: id, sectionPath: [`Chương ${idx + 1}`, 'Bài 1: Khái niệm cơ bản'], label: `Chương ${idx + 1} > Bài 1: Khái niệm cơ bản`, theoryUnits: 6, exerciseUnits: 3 },
        { documentVersionId: id, sectionPath: [`Chương ${idx + 1}`, 'Bài 2: Vận dụng'], label: `Chương ${idx + 1} > Bài 2: Vận dụng`, theoryUnits: 5, exerciseUnits: 4 },
      ]);
    },
    async preflight(input): Promise<ExamPreflightResult> {
      requireTeacher(input.classId);
      let totalRequested = 0;
      let totalPoints = 0;
      const pointsBySection: Record<string, number> = {};
      const rows = input.matrix.map((cell, rowIndex) => {
        totalRequested += cell.count;
        const pts = cell.points ?? 1;
        const sec = cell.sectionKey ?? 'PART_1';
        totalPoints = Math.round((totalPoints + cell.count * pts) * 100) / 100;
        pointsBySection[sec] = Math.round(((pointsBySection[sec] ?? 0) + cell.count * pts) * 100) / 100;
        return {
          rowIndex,
          section: cell.section,
          sectionKey: sec,
          type: cell.type,
          level: cell.level,
          source: cell.source,
          requested: cell.count,
          pointsPerItem: pts,
          availableUnits: 6,
          contentRichUnits: 5,
          cachedUnits: 4,
          uncachedUnits: 2,
          cachedFactsTotal: 12,
          cachedFactsByLevel: { biet: 4, hieu: 4, van_dung: 4 },
          bankCandidates: 1,
          status: 'ok' as const,
          estimatedExtractCalls: 2,
          estimatedItemCalls: cell.count * 2,
        };
      });
      return {
        rows,
        summary: {
          totalRequested,
          totalPoints,
          pointsBySection,
          scopedUnitsTotal: 12,
          cachedUnitsTotal: 8,
          uncachedUnitsTotal: 4,
          estimatedLlmCalls: totalRequested * 2,
          hasHardShortage: false,
          readyToGenerate: rows.length > 0,
          bankTotalItems: 2,
        },
      };
    },
    async createExamJob(input) {
      requireTeacher(input.classId);
      const id = crypto.randomUUID();
      const nowIso = new Date(context.now()).toISOString();
      const totalItems = input.matrix.reduce((sum, cell) => sum + cell.count, 0);
      const drafts: ExamDraftItem[] = [];
      let serial = 1;
      input.matrix.forEach((cell, rowIndex) => {
        for (let i = 0; i < cell.count; i++) {
          const did = crypto.randomUUID();
          const secKey = cell.sectionKey ?? 'PART_1';
          const baseItem = cell.type === 'true_false_4'
            ? { type: 'true_false_4', context: `Câu mẫu ${serial}: Xét tính đúng sai của các mệnh đề sau.`, statements: ['a', 'b', 'c', 'd'].map((lbl, idx) => ({ text: `Mệnh đề ${lbl}`, truth: idx % 2 === 0 })), explanation: 'Theo lý thuyết chương học.' }
            : cell.type === 'short_answer'
              ? { type: 'short_answer', stem: `Câu mẫu ${serial}: Tính giá trị kết quả (ghi tối đa 4 ký tự).`, answer: { kind: 'number', value: '2.5' }, explanation: 'Thay số trực tiếp.' }
              : cell.type === 'short_essay'
                ? { type: 'short_essay', stem: `Câu mẫu ${serial}: Trình bày lập luận chi tiết.`, rubric: 'Nêu công thức đúng (0.5đ), biến đổi chính xác (1.0đ).' }
                : { type: 'single_choice', stem: `Câu mẫu ${serial}: Chọn đáp án đúng nhất theo nội dung bài học.`, correct_answer: 'Phương án đúng', distractors: ['Nhiễu 1', 'Nhiễu 2', 'Nhiễu 3'], explanation: 'Đối chiếu định nghĩa trong bài.' };
          drafts.push({
            id: did,
            slotId: `r${rowIndex}-${i + 1}`,
            status: 'PASSED',
            level: cell.level,
            item: baseItem,
            reviewReason: null,
            learningItemId: null,
            flags: [],
            source: cell.source,
            regenerations: 0,
            formIndex: 1,
            duplicateOf: null,
            rowIndex,
            sectionKey: secKey,
            points: cell.points ?? 1,
            answerFormat: cell.answerFormat ?? null,
          });
          serial++;
        }
      });
      const job: ExamQuizJob = {
        id,
        classId: input.classId,
        status: 'COMPLETED',
        completedItems: totalItems,
        totalItems,
        shortages: [],
        errorCode: null,
        createdAt: nowIso,
        updatedAt: nowIso,
        jobMode: input.jobMode ?? 'THPT_EXAM',
        blueprint: input.blueprint ?? null,
        examCritic: {
          totalItems,
          usableItems: totalItems,
          flaggedItems: 0,
          rejectedItems: 0,
          totalPoints: drafts.reduce((s, d) => s + (d.points ?? 1), 0),
          pointsBySection: {},
          countsBySection: {},
          countsByLevel: { biet: 0, hieu: 0, van_dung: 0 },
          keyPositions: { A: 3, B: 3, C: 3, D: 3 },
          keyDistributionSkewed: false,
          latexIssueSlots: [],
          thptNumericIssueSlots: [],
          duplicateSlots: [],
          shortageCount: 0,
          warnings: [],
          flagsBySlot: {},
        },
      };
      jobs.set(id, job);
      draftsByJob.set(id, drafts);
      return { id, status: 'QUEUED' };
    },
    async getExamJob({ classId, jobId }) {
      requireTeacher(classId);
      const found = jobs.get(jobId);
      if (!found) throw new ApiError('NOT_FOUND', 'Không tìm thấy phiên sinh đề.', 404);
      return structuredClone(found);
    },
    async cancelExamJob({ classId, jobId }) {
      requireTeacher(classId);
      const found = jobs.get(jobId);
      if (!found) throw new ApiError('NOT_FOUND', 'Không tìm thấy phiên sinh đề.', 404);
      return { cancelled: false, status: found.status };
    },
    async listJobDrafts({ classId, jobId }) {
      requireTeacher(classId);
      return structuredClone(draftsByJob.get(jobId) ?? []);
    },
    async reviewDraft({ classId, draftId, decision, reason, editedItem }) {
      requireTeacher(classId);
      for (const drafts of draftsByJob.values()) {
        const target = drafts.find(d => d.id === draftId);
        if (target) {
          if (decision === 'accept') target.status = 'ACCEPTED';
          else if (decision === 'edit' && editedItem) { target.item = editedItem; target.status = 'EDITED_ACCEPTED'; }
          else if (decision === 'reject') { target.status = 'REJECTED'; target.reviewReason = reason ?? null; }
          else target.status = 'REGENERATE';
          return { status: target.status };
        }
      }
      throw new ApiError('NOT_FOUND', 'Không tìm thấy câu nháp.', 404);
    },
    async reviewBatch({ classId, jobId, draftIds, decision, reason }) {
      requireTeacher(classId);
      const drafts = draftsByJob.get(jobId) ?? [];
      let updated = 0;
      for (const d of drafts) {
        if (draftIds.includes(d.id)) {
          d.status = decision === 'accept' ? 'ACCEPTED' : 'REJECTED';
          if (decision === 'reject') d.reviewReason = reason ?? null;
          updated++;
        }
      }
      return { updated };
    },
    async regenerateDraft({ classId, draftId, instruction }) {
      requireTeacher(classId);
      for (const drafts of draftsByJob.values()) {
        const target = drafts.find(d => d.id === draftId);
        if (target && target.item) {
          target.regenerations += 1;
          target.status = 'PASSED';
          if (typeof target.item.stem === 'string' && instruction) {
            target.item = { ...target.item, stem: `${target.item.stem} (${instruction})` };
          }
          return structuredClone(target);
        }
      }
      throw new ApiError('NOT_FOUND', 'Không tìm thấy câu nháp.', 404);
    },
    async regenerateCell({ classId, jobId, rowIndex }) {
      requireTeacher(classId);
      const drafts = draftsByJob.get(jobId) ?? [];
      const matching = drafts.filter(d => d.rowIndex === rowIndex);
      for (const d of matching) {
        d.regenerations += 1;
        d.status = 'PASSED';
      }
      return structuredClone(matching);
    },
    async exportExamPaper(input) {
      requireTeacher(input.classId);
      const activityId = crypto.randomUUID();
      const versionId = crypto.randomUUID();
      const drafts = (draftsByJob.get(input.jobId) ?? []).filter(d => d.status === 'ACCEPTED' || d.status === 'EDITED_ACCEPTED');
      if (!drafts.length) throw new ApiError('VALIDATION_ERROR', 'Cần duyệt ít nhất 1 câu trước khi xuất sang Learning.', 422);
      return {
        classId: input.classId,
        schoolId: crypto.randomUUID(),
        idempotencyKey: input.idempotencyKey ?? crypto.randomUUID(),
        activityId,
        versionId,
        targetKind: input.targetKind,
        questionCount: drafts.length,
        learningItemIds: drafts.map(d => d.id),
        editHref: input.targetKind === 'ASSESSMENT'
          ? `/teacher/classes/${input.classId}/assessments/${activityId}/edit`
          : `/teacher/classes/${input.classId}/practice/${activityId}/edit`,
      };
    },
  };
}

export function createMockExamExportPort(context: PreviewContext): ExamExportPort {
  const exportsStore = new Map<string, ExamExportJob>();

  function requireTeacher(classId: string) {
    const actor = context.actor();
    if (!actor.roles.includes('LECTURER') || !context.teachingRole(actor.id, classId)) {
      throw new ApiError('FORBIDDEN', 'Chỉ giáo viên được phân công mới có quyền xuất đề LaTeX/PDF.', 403);
    }
    return actor;
  }

  return {
    async lintLatex({ classId, questions }): Promise<ExamLatexLintResult> {
      requireTeacher(classId);
      const errors = questions.flatMap(q => {
        const prompt = String(q.prompt ?? '');
        if ((prompt.match(/\$/g)?.length ?? 0) % 2 !== 0) {
          return [{ questionId: String(q.id ?? ''), field: 'prompt', detail: 'Dấu $ toán học chưa đóng mở cân bằng.', offendingToken: '$' }];
        }
        return [];
      });
      return { valid: errors.length === 0, errors };
    },
    async createExport(input) {
      const actor = requireTeacher(input.classId);
      const id = crypto.randomUUID();
      const nowIso = new Date(context.now()).toISOString();
      const files = input.artifacts.map(kind => {
        const isZip = kind === 'tex_source_zip';
        return {
          fileId: kind === 'exam_pdfs' ? `exam_${input.formCodes[0] ?? '101'}` : kind,
          kind,
          formCode: kind === 'exam_pdfs' ? (input.formCodes[0] ?? '101') : null,
          filename: isZip ? 'De_THPT_LaTeX.zip' : `${kind}.pdf`,
          mimeType: isZip ? 'application/zip' : 'application/pdf',
          sizeBytes: 2048,
          pageCount: isZip ? 0 : 4,
          sha256: '0'.repeat(64),
        };
      });
      const job: ExamExportJob = {
        id,
        schoolId: actor.school_id ?? crypto.randomUUID(),
        classId: input.classId,
        activityId: input.activityId,
        activityVersionId: input.versionId,
        contentSha256: '0'.repeat(64),
        requestedBy: actor.id,
        status: 'COMPLETED',
        config: {
          formCodes: input.formCodes,
          seed: input.seed ?? 2025,
          templateId: input.templateId ?? 'thpt_2025_standard',
          audienceMode: input.audienceMode,
          artifacts: input.artifacts,
          sortByDifficulty: Boolean(input.sortByDifficulty),
          headerOverride: input.headerOverride ?? null,
        },
        formsManifest: { form_codes: input.formCodes },
        files,
        compileErrors: [],
        errorCode: null,
        startedAt: nowIso,
        completedAt: nowIso,
        createdAt: nowIso,
        updatedAt: nowIso,
      };
      exportsStore.set(id, job);
      return structuredClone(job);
    },
    async listExports({ classId, activityId, versionId }) {
      requireTeacher(classId);
      return [...exportsStore.values()].filter(j => j.classId === classId && j.activityId === activityId && j.activityVersionId === versionId);
    },
    async getExport({ classId, exportId }) {
      requireTeacher(classId);
      const found = exportsStore.get(exportId);
      if (!found) throw new ApiError('NOT_FOUND', 'Không tìm thấy tác vụ xuất PDF.', 404);
      return structuredClone(found);
    },
    async downloadExportFile({ classId, exportId, fileId }) {
      requireTeacher(classId);
      const found = exportsStore.get(exportId);
      const entry = found?.files.find(f => f.fileId === fileId);
      const texSample = '% Bản xem trước LaTeX THPT 2025\n\\documentclass{article}\n\\begin{document}\nDe thi mau THPT 2025\n\\end{document}\n';
      return {
        blob: new Blob([texSample], { type: 'text/plain;charset=utf-8' }),
        filename: entry?.filename ?? `${fileId}.txt`,
        mimeType: entry?.mimeType ?? 'text/plain',
      };
    },
  };
}
