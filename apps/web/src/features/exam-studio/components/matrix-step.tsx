'use client';

import type { QuizContent, QuizLevel, QuizSectionSummary } from '@/lib/domain';
import { QUIZ_CONTENT_LABELS, QUIZ_LEVEL_LABELS } from '@/lib/domain';
import {
  applyMatrixVisualPreset,
  EXAM_SUBJECT_OPTIONS,
  EXAM_VISUAL_MODE_LABELS,
  subjectVisualSupport,
  type ExamAiItemType,
  type ExamMatrixCell,
  type ExamPaperHeader,
  type ExamPreflightResult,
  type ExamPreset,
  type ExamQuizSource,
  type ExamVisualMode,
} from '@/lib/exam-studio';
import type { SourcePreviewRequest } from '@/features/document/class-source-preview';

type Props = {
  step: 1 | 2;
  classId: string;
  presets: ExamPreset[];
  selectedPresetId: string;
  onSelectPreset(preset: ExamPreset): void;
  subjectDomain: string;
  onSubjectDomainChange(value: string): void;
  paperHeader: ExamPaperHeader;
  onHeaderChange(next: ExamPaperHeader): void;
  sources: ExamQuizSource[];
  selectedVersionIds: string[];
  onToggleSource(versionId: string): void;
  onPreviewSource(req: SourcePreviewRequest): void;
  sections: QuizSectionSummary[];
  loadingSections: boolean;
  content: QuizContent;
  onContentChange(value: QuizContent): void;
  focusTopic: string;
  onFocusTopicChange(value: string): void;
  allowFactReuse: boolean;
  onAllowFactReuseChange(value: boolean): void;
  explanations: boolean;
  onExplanationsChange(value: boolean): void;
  matrix: ExamMatrixCell[];
  onMatrixChange(next: ExamMatrixCell[]): void;
  onAutoFillMatrix(): void;
  preflight: ExamPreflightResult | null;
  preflightBusy: boolean;
  onRunPreflight(): void;
  creatingJob: boolean;
  onCreateJob(): void;
  onStepChange(step: 1 | 2): void;
};

const TYPE_OPTIONS: { value: ExamAiItemType; label: string; defaultSection: string }[] = [
  { value: 'single_choice', label: 'Phần I · Chọn 1 đáp án', defaultSection: 'PART_1' },
  { value: 'true_false_4', label: 'Phần II · Đúng/Sai 4 ý', defaultSection: 'PART_2' },
  { value: 'short_answer', label: 'Phần III · Trả lời ngắn', defaultSection: 'PART_3' },
  { value: 'short_essay', label: 'Phần IV · Tự luận ngắn', defaultSection: 'PART_4' },
  { value: 'multiple_choice', label: 'Nhiều đáp án', defaultSection: 'PART_1' },
];

const PREFLIGHT_STATUS_LABEL = {
  ok: 'Đủ dữ liệu',
  tight: 'Dữ liệu sát mức cần',
  uncached: 'Cần trích xuất mới',
  shortage: 'Thiếu dữ liệu nguồn',
} as const;

export function MatrixStep(props: Props) {
  const classSources = props.sources.filter(s => s.accessScope !== 'TEACHER_LIBRARY');
  const librarySources = props.sources.filter(s => s.accessScope === 'TEACHER_LIBRARY');
  const selectedSubject =
    EXAM_SUBJECT_OPTIONS.find(opt => opt.id === props.subjectDomain)
    ?? EXAM_SUBJECT_OPTIONS[EXAM_SUBJECT_OPTIONS.length - 1];
  const visualSupport = subjectVisualSupport(props.subjectDomain);
  const totalCount = props.matrix.reduce((sum, r) => sum + r.count, 0);
  const totalPoints = Math.round(
    props.matrix.reduce((sum, r) => sum + r.count * (r.points ?? 1), 0) * 100,
  ) / 100;

  const pointsByLevel = props.matrix.reduce(
    (acc, r) => {
      acc[r.level] += r.count * (r.points ?? 1);
      return acc;
    },
    { biet: 0, hieu: 0, van_dung: 0 },
  );

  function updateCell(idx: number, patch: Partial<ExamMatrixCell>) {
    props.onMatrixChange(props.matrix.map((row, i) => (i === idx ? { ...row, ...patch } : row)));
  }

  function addRow() {
    const firstSection = props.sections[0]?.sectionPath ?? 'Nội dung tài liệu';
    props.onMatrixChange([
      ...props.matrix,
      {
        section: firstSection,
        sectionKey: 'PART_1',
        type: 'single_choice',
        level: 'biet',
        count: 1,
        source: props.content === 'exercise' ? 'exercise' : 'theory',
        points: 0.25,
      },
    ]);
  }

  if (props.step === 1) {
    return (
      <div className="exam-studio-grid-2">
        <section className="card exam-studio-card">
          <h2>1. Khung cấu trúc đề chuẩn THPT 2025</h2>
          <p className="muted">Chọn cấu trúc chuẩn (tổng 10.0 điểm) hoặc dùng khung gần nhất để chỉnh sửa chi tiết ở Bước 2.</p>
          <div className="exam-preset-list" role="radiogroup" aria-label="Khung đề THPT">
            {props.presets.map(preset => (
              <button
                key={preset.id}
                type="button"
                role="radio"
                aria-checked={props.selectedPresetId === preset.id}
                className={`exam-preset-card ${props.selectedPresetId === preset.id ? 'is-selected' : ''}`}
                onClick={() => props.onSelectPreset(preset)}
              >
                <strong>{preset.label}</strong>
                <span className="muted">{preset.description}</span>
                <div className="exam-preset-meta">
                  <span>Định dạng: {preset.examFormat}</span>
                  <span>Tổng câu: {preset.totalItems}</span>
                  <span>Tổng điểm: {preset.totalPoints}</span>
                </div>
              </button>
            ))}
          </div>

          <h3>Thông tin tiêu đề giấy thi &amp; lịch thi mặc định</h3>
          <div className="exam-fields-grid">
            <label>
              Sở GD&amp;ĐT
              <input
                className="input"
                value={props.paperHeader.departmentName ?? ''}
                placeholder="Ví dụ: SỞ GD&ĐT TP. HÀ NỘI"
                onChange={e => props.onHeaderChange({ ...props.paperHeader, departmentName: e.target.value })}
              />
            </label>
            <label>
              Trường
              <input
                className="input"
                value={props.paperHeader.schoolName ?? ''}
                placeholder="Ví dụ: TRƯỜNG THPT CHU VĂN AN"
                onChange={e => props.onHeaderChange({ ...props.paperHeader, schoolName: e.target.value })}
              />
            </label>
            <label>
              Tên kỳ thi
              <input
                className="input"
                value={props.paperHeader.examName ?? ''}
                placeholder="Ví dụ: KIỂM TRA CUỐI HỌC KỲ"
                onChange={e => props.onHeaderChange({ ...props.paperHeader, examName: e.target.value })}
              />
            </label>
            <label>
              Môn học chuẩn hóa (AI &amp; vẽ hình)
              <select
                className="input"
                value={props.subjectDomain}
                onChange={e => props.onSubjectDomainChange(e.target.value)}
              >
                {EXAM_SUBJECT_OPTIONS.map(opt => (
                  <option key={opt.id} value={opt.id}>{opt.label}</option>
                ))}
              </select>
              {selectedSubject.visualHint ? (
                <span className="badge info">{selectedSubject.visualHint}</span>
              ) : (
                <small className="muted">AI tự vẽ hình minh họa hiện bật cho Toán học &amp; Hóa học.</small>
              )}
            </label>
            <label>
              Tên môn in trên giấy thi
              <input
                className="input"
                value={props.paperHeader.subjectName ?? ''}
                placeholder="Ví dụ: TOÁN 12 — GIỮA KỲ I"
                onChange={e => props.onHeaderChange({ ...props.paperHeader, subjectName: e.target.value })}
              />
            </label>
            <label>
              Năm học
              <input
                className="input"
                value={props.paperHeader.schoolYear ?? ''}
                onChange={e => props.onHeaderChange({ ...props.paperHeader, schoolYear: e.target.value })}
              />
            </label>
            <label>
              Thời lượng (phút)
              <input
                className="input"
                type="number"
                min={5}
                max={300}
                value={props.paperHeader.durationMinutes ?? 90}
                onChange={e => props.onHeaderChange({ ...props.paperHeader, durationMinutes: Math.max(5, Number(e.target.value) || 50) })}
              />
            </label>
          </div>
        </section>

        <section className="card exam-studio-card">
          <h2>2. Chọn tài liệu nguồn (đa nguồn)</h2>
          <p className="muted">Có thể kết hợp nhiều sách giáo khoa, đề cương lớp (`CLASS_GRANT`) và tài liệu từ Thư viện cá nhân (`TEACHER_LIBRARY`).</p>
          {!props.sources.length && (
            <p className="notice warning">Lớp hiện chưa có tài liệu nào đã xử lý xong. Hãy tải tài liệu lên Thư viện hoặc chia sẻ vào lớp trước.</p>
          )}
          <div className="exam-source-list">
            {classSources.length > 0 && <p><strong>Tài liệu đã chia sẻ với lớp</strong></p>}
            {classSources.map(src => (
              <div key={src.documentVersionId} className="exam-source-row">
                <label className="exam-source-check">
                  <input
                    type="checkbox"
                    checked={props.selectedVersionIds.includes(src.documentVersionId)}
                    onChange={() => props.onToggleSource(src.documentVersionId)}
                  />
                  <span>
                    <strong>{src.title}</strong>
                    <br />
                    <small className="muted">Phiên bản v{src.versionNumber} · Chia sẻ với lớp</small>
                  </span>
                </label>
                <button
                  type="button"
                  className="button small"
                  onClick={() => props.onPreviewSource({
                    classId: props.classId,
                    documentId: src.documentId,
                    version: src.versionNumber,
                    accessScope: src.accessScope,
                  })}
                >
                  Đọc nguồn
                </button>
              </div>
            ))}
            {librarySources.length > 0 && <p><strong>Thư viện cá nhân (học sinh không thấy nguồn gốc)</strong></p>}
            {librarySources.map(src => (
              <div key={src.documentVersionId} className="exam-source-row">
                <label className="exam-source-check">
                  <input
                    type="checkbox"
                    checked={props.selectedVersionIds.includes(src.documentVersionId)}
                    onChange={() => props.onToggleSource(src.documentVersionId)}
                  />
                  <span>
                    <strong>{src.title}</strong>
                    <br />
                    <small className="muted">Phiên bản v{src.versionNumber} · Thư viện riêng (Quy tắc B7)</small>
                  </span>
                </label>
                <button
                  type="button"
                  className="button small"
                  onClick={() => props.onPreviewSource({
                    classId: props.classId,
                    documentId: src.documentId,
                    version: src.versionNumber,
                    accessScope: src.accessScope,
                  })}
                >
                  Đọc nguồn
                </button>
              </div>
            ))}
          </div>

          <div className="exam-fields-grid">
            <label>
              Loại nội dung khai thác
              <select className="input" value={props.content} onChange={e => props.onContentChange(e.target.value as QuizContent)}>
                {(Object.keys(QUIZ_CONTENT_LABELS) as QuizContent[]).map(key => (
                  <option key={key} value={key}>{QUIZ_CONTENT_LABELS[key]}</option>
                ))}
              </select>
            </label>
            <label>
              Trọng tâm ghi chú thêm (tùy chọn)
              <input
                className="input"
                maxLength={300}
                value={props.focusTopic}
                placeholder="Ví dụ: Ứng dụng đạo hàm, tích phân"
                onChange={e => props.onFocusTopicChange(e.target.value)}
              />
            </label>
          </div>

          <div className="actions">
            <button
              type="button"
              className="button primary"
              disabled={!props.selectedVersionIds.length}
              onClick={() => props.onStepChange(2)}
            >
              Tiếp tục: Thiết lập Ma trận 2 chiều ({props.selectedVersionIds.length} nguồn) →
            </button>
          </div>
        </section>
      </div>
    );
  }

  return (
    <section className="card exam-studio-card">
      <div className="section-heading">
        <div>
          <h2>Ma trận 2 chiều &amp; Kiểm tra độ phủ (Pre-flight)</h2>
          <p className="muted">
            {props.loadingSections
              ? 'Đang quét danh sách chương / mục từ tài liệu…'
              : `Tìm thấy ${props.sections.length} chương/mục trong ${props.selectedVersionIds.length} nguồn đã chọn.`}
          </p>
        </div>
        <div className="actions">
          <button type="button" className="button" onClick={() => props.onStepChange(1)}>
            ← Sửa khung &amp; nguồn
          </button>
          <button
            type="button"
            className="button"
            disabled={!props.selectedVersionIds.length}
            onClick={props.onAutoFillMatrix}
          >
            Phân bổ tự động từ khung đề
          </button>
          <button type="button" className="button" onClick={addRow}>
            + Thêm hàng ma trận
          </button>
        </div>
      </div>

      <div className="exam-summary-bar">
        <div className="exam-badge-row">
          <span className="badge info">Tổng câu: {totalCount}</span>
          <span className={`badge ${Math.abs(totalPoints - 10) < 0.01 ? 'success' : 'warning'}`}>
            Tổng điểm: {totalPoints} / 10.0đ
          </span>
          <span className="badge">Biết: {pointsByLevel.biet.toFixed(2)}đ</span>
          <span className="badge">Hiểu: {pointsByLevel.hieu.toFixed(2)}đ</span>
          <span className="badge">Vận dụng: {pointsByLevel.van_dung.toFixed(2)}đ</span>
        </div>
        <div className="exam-badge-row">
          <label className="authoring-inline-check">
            <input type="checkbox" checked={props.explanations} onChange={e => props.onExplanationsChange(e.target.checked)} />
            Kèm lời giải
          </label>
          <label className="authoring-inline-check">
            <input type="checkbox" checked={props.allowFactReuse} onChange={e => props.onAllowFactReuseChange(e.target.checked)} />
            Cho phép tái sử dụng ý nếu nguồn ngắn
          </label>
          {visualSupport !== null && (
            <div className="exam-visual-preset-group" role="group" aria-label="Cấu hình hình minh họa tự động">
              <span className="muted">Hình minh họa AI:</span>
              <button
                type="button"
                className="button small"
                onClick={() => props.onMatrixChange(applyMatrixVisualPreset(props.matrix, 'off'))}
              >
                Tắt
              </button>
              <button
                type="button"
                className="button small"
                onClick={() => props.onMatrixChange(applyMatrixVisualPreset(props.matrix, 'auto'))}
              >
                Tự động
              </button>
              <button
                type="button"
                className="button small"
                onClick={() => props.onMatrixChange(applyMatrixVisualPreset(props.matrix, 'boost'))}
              >
                Tăng cường (~25%)
              </button>
            </div>
          )}
        </div>
      </div>

      <div className="exam-table-scroll">
        <table className="exam-matrix-table">
          <thead>
            <tr>
              <th>#</th>
              <th>Chương / Mục kiến thức</th>
              <th>Dạng câu hỏi (Phần I–IV)</th>
              <th>Mức độ</th>
              <th>Nguồn</th>
              <th>Số câu</th>
              <th>Điểm / câu</th>
              <th>Định dạng trả lời</th>
              <th>Hình minh họa</th>
              <th>Pre-flight</th>
              <th>Thao tác</th>
            </tr>
          </thead>
          <tbody>
            {props.matrix.map((row, idx) => {
              const sectionText = Array.isArray(row.section) ? row.section.join(' > ') : row.section;
              const pfRow = props.preflight?.rows.find(r => r.rowIndex === idx);
              const exerciseDisabled = !['single_choice', 'short_answer', 'short_essay'].includes(row.type);
              return (
                <tr key={idx}>
                  <td>{idx + 1}</td>
                  <td>
                    {props.sections.length > 0 ? (
                      <select
                        className="input"
                        value={JSON.stringify(row.section)}
                        onChange={e => {
                          const parsed = JSON.parse(e.target.value) as string | string[];
                          updateCell(idx, { section: parsed });
                        }}
                      >
                        {!props.sections.some(s => JSON.stringify(s.sectionPath) === JSON.stringify(row.section)) && (
                          <option value={JSON.stringify(row.section)}>{sectionText}</option>
                        )}
                        {props.sections.map(sec => (
                          <option key={`${sec.documentVersionId}:${sec.label}`} value={JSON.stringify(sec.sectionPath)}>
                            {sec.label} ({sec.theoryUnits} LT / {sec.exerciseUnits} BT)
                          </option>
                        ))}
                      </select>
                    ) : (
                      <input
                        className="input"
                        value={sectionText}
                        onChange={e => updateCell(idx, { section: e.target.value })}
                      />
                    )}
                  </td>
                  <td>
                    <select
                      className="input"
                      value={row.type}
                      onChange={e => {
                        const nextType = e.target.value as ExamAiItemType;
                        const opt = TYPE_OPTIONS.find(o => o.value === nextType);
                        updateCell(idx, {
                          type: nextType,
                          sectionKey: opt?.defaultSection ?? row.sectionKey,
                          source: !['single_choice', 'short_answer', 'short_essay'].includes(nextType) ? 'theory' : row.source,
                          answerFormat: nextType === 'short_answer' ? 'thpt_4char_numeric' : undefined,
                        });
                      }}
                    >
                      {TYPE_OPTIONS.map(opt => (
                        <option key={opt.value} value={opt.value}>{opt.label}</option>
                      ))}
                    </select>
                  </td>
                  <td>
                    <select
                      className="input"
                      value={row.level}
                      onChange={e => updateCell(idx, { level: e.target.value as QuizLevel })}
                    >
                      {(Object.keys(QUIZ_LEVEL_LABELS) as QuizLevel[]).map(lvl => (
                        <option key={lvl} value={lvl}>{QUIZ_LEVEL_LABELS[lvl]}</option>
                      ))}
                    </select>
                  </td>
                  <td>
                    <select
                      className="input"
                      value={row.source}
                      onChange={e => updateCell(idx, { source: e.target.value as 'theory' | 'exercise' })}
                    >
                      <option value="theory">Lý thuyết</option>
                      <option value="exercise" disabled={exerciseDisabled}>Bài tập</option>
                    </select>
                  </td>
                  <td>
                    <input
                      className="input"
                      type="number"
                      min={1}
                      max={60}
                      value={row.count}
                      onChange={e => updateCell(idx, { count: Math.max(1, Math.min(60, Number(e.target.value) || 1)) })}
                    />
                  </td>
                  <td>
                    <input
                      className="input"
                      type="number"
                      min={0.1}
                      max={10}
                      step={0.05}
                      value={row.points ?? 1}
                      onChange={e => updateCell(idx, { points: Math.max(0.05, Number(e.target.value) || 0.25) })}
                    />
                  </td>
                  <td>
                    {row.type === 'short_answer' ? (
                      <select
                        className="input"
                        value={row.answerFormat ?? 'thpt_4char_numeric'}
                        onChange={e => updateCell(idx, { answerFormat: e.target.value as 'text' | 'thpt_4char_numeric' })}
                      >
                        <option value="thpt_4char_numeric">Tô 4 ký tự THPT (-, 0–9)</option>
                        <option value="text">Văn bản tự do</option>
                      </select>
                    ) : (
                      <span className="muted">Mặc định</span>
                    )}
                  </td>
                  <td>
                    {visualSupport !== null ? (
                      <select
                        className="input"
                        aria-label="Chế độ hình minh họa"
                        value={row.visualMode ?? 'auto'}
                        onChange={e => {
                          const mode = e.target.value as ExamVisualMode;
                          updateCell(idx, { visualMode: mode === 'auto' ? undefined : mode });
                        }}
                      >
                        {(Object.keys(EXAM_VISUAL_MODE_LABELS) as ExamVisualMode[]).map(mode => (
                          <option key={mode} value={mode}>{EXAM_VISUAL_MODE_LABELS[mode]}</option>
                        ))}
                      </select>
                    ) : (
                      <span className="muted">Chỉ Toán/Hóa</span>
                    )}
                  </td>
                  <td>
                    {pfRow ? (
                      <div>
                        <span className={`badge ${pfRow.status === 'ok' ? 'success' : pfRow.status === 'shortage' ? 'danger' : 'warning'}`}>
                          {PREFLIGHT_STATUS_LABEL[pfRow.status]}
                        </span>
                        <br />
                        <small className="muted">
                          {pfRow.cachedUnits} đã cache · {pfRow.uncachedUnits} chưa cache · NH: {pfRow.bankCandidates}
                        </small>
                      </div>
                    ) : (
                      <span className="muted">Chưa quét</span>
                    )}
                  </td>
                  <td>
                    <button
                      type="button"
                      className="button small danger"
                      disabled={props.matrix.length <= 1}
                      onClick={() => props.onMatrixChange(props.matrix.filter((_, i) => i !== idx))}
                    >
                      Xóa
                    </button>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      {props.preflight && (
        <div className="notice" role="status">
          <strong>Kết quả Pre-flight (0 LLM calls):</strong> {props.preflight.summary.cachedUnitsTotal} đoạn đã có sẵn trong fact cache ·{' '}
          {props.preflight.summary.uncachedUnitsTotal} đoạn cần trích xuất mới · Ước lượng ~{props.preflight.summary.estimatedLlmCalls} lượt gọi LLM ·{' '}
          Ngân hàng câu hỏi lớp hiện có {props.preflight.summary.bankTotalItems} câu.
          {props.preflight.summary.hasHardShortage && (
            <p className="warning">Cảnh báo: Có hàng ma trận bị thiếu tài liệu nguồn. Hãy đổi chương/mục hoặc bật tái sử dụng ý.</p>
          )}
        </div>
      )}

      <div className="actions">
        <button
          type="button"
          className="button"
          disabled={props.preflightBusy || props.creatingJob || !props.matrix.length || !props.selectedVersionIds.length}
          onClick={props.onRunPreflight}
        >
          {props.preflightBusy ? 'Đang kiểm tra độ phủ…' : 'Kiểm tra độ phủ (Pre-flight)'}
        </button>
        <button
          type="button"
          className="button primary"
          disabled={props.creatingJob || !props.matrix.length || !props.selectedVersionIds.length || totalCount > 100}
          onClick={props.onCreateJob}
        >
          {props.creatingJob ? 'Đang khởi tạo job…' : `Bắt đầu sinh đề nền (${totalCount} câu)`}
        </button>
      </div>
    </section>
  );
}
