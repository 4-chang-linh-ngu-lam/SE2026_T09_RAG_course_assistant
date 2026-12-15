import { isValidThpt4CharNumeric, type QuestionBlock } from '@/lib/domain';
import type { ExamAiItemType, ExamDraftItem } from '@/lib/exam-studio';
import { asQuestionBlocks, encodeQuestionBlocks } from '@/lib/question-blocks';

export type EditableDistractor = {
  text: string;
  misconception: string;
};

export type EditableStatement = {
  text: string;
  truth: boolean;
};

export type DraftEditState = {
  qtype: ExamAiItemType | string;
  prompt: string;
  explanation: string;
  correctAnswer: string;
  correctAnswers: string[];
  distractors: EditableDistractor[];
  statements: EditableStatement[];
  shortAnswerKind: 'number' | 'text';
  shortAnswerValue: string;
  shortAnswerUnit: string;
  shortAnswerTolerance: string;
  shortAnswerAccepted: string[];
  modelAnswer: string;
  rubric: string;
  blocks: QuestionBlock[];
  blocksModified: boolean;
  hasBlocks: boolean;
  dropBlocks: boolean;
  answerFormat: string | null;
  requireExplanation: boolean;
};

function normOptionKey(text: string): string {
  return text.trim().replace(/\s+/g, ' ').toLowerCase();
}

function parseLocaleNumber(raw: string): number | null {
  const cleaned = raw.trim().replace(/\s+/g, '');
  if (!cleaned) return null;
  // Support Vietnamese decimal comma when no dot is present (e.g. "1,5" -> 1.5).
  const normalized = cleaned.includes(',') && !cleaned.includes('.') ? cleaned.replace(',', '.') : cleaned;
  if (!/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$/.test(normalized)) return null;
  const num = Number(normalized);
  return Number.isFinite(num) ? num : null;
}

function toEditableDistractor(entry: unknown): EditableDistractor {
  if (typeof entry === 'string') {
    return { text: entry, misconception: '' };
  }
  if (entry && typeof entry === 'object') {
    const obj = entry as Record<string, unknown>;
    return {
      text: String(obj.text ?? ''),
      misconception: String(obj.misconception ?? ''),
    };
  }
  return { text: '', misconception: '' };
}

export function initDraftEditState(draft: ExamDraftItem): DraftEditState | null {
  const item = draft.item;
  if (!item) return null;
  const qtype = String(item.type ?? 'single_choice');
  const prompt = String(item.stem ?? item.context ?? item.prompt ?? '');
  const explanation = String(item.explanation ?? '');
  const decodedBlocks = asQuestionBlocks(item.blocks);
  const hasBlocks = decodedBlocks.length > 0 || (Array.isArray(item.blocks) && item.blocks.length > 0);

  const distractors = Array.isArray(item.distractors) ? item.distractors.map(toEditableDistractor) : [];
  if (qtype === 'single_choice') {
    while (distractors.length < 2) distractors.push({ text: '', misconception: '' });
  } else if (qtype === 'multiple_choice') {
    while (distractors.length < 1) distractors.push({ text: '', misconception: '' });
  }

  const correctAnswers =
    qtype === 'multiple_choice' && Array.isArray(item.correct_answers)
      ? item.correct_answers.map(c => String(c ?? ''))
      : qtype === 'multiple_choice'
        ? ['', '']
        : [];
  if (qtype === 'multiple_choice') {
    while (correctAnswers.length < 2) correctAnswers.push('');
  }

  const rawStatements = Array.isArray(item.statements) ? item.statements : [];
  const statements: EditableStatement[] =
    qtype === 'true_false_4'
      ? Array.from({ length: 4 }, (_, idx) => {
          const entry =
            rawStatements[idx] && typeof rawStatements[idx] === 'object'
              ? (rawStatements[idx] as Record<string, unknown>)
              : {};
          return {
            text: String(entry.text ?? ''),
            truth: Boolean(entry.truth),
          };
        })
      : [];

  const ansObj = item.answer && typeof item.answer === 'object' ? (item.answer as Record<string, unknown>) : null;
  const shortAnswerKind: 'number' | 'text' = ansObj?.kind === 'number' ? 'number' : 'text';
  const shortAnswerValue =
    qtype === 'short_answer'
      ? String(ansObj?.value ?? item.expected_answer ?? '')
      : '';
  const shortAnswerUnit = qtype === 'short_answer' ? String(ansObj?.unit ?? '') : '';
  const rawTol = ansObj?.tolerance;
  const shortAnswerTolerance =
    qtype === 'short_answer' && typeof rawTol === 'number' && Number.isFinite(rawTol)
      ? String(rawTol)
      : '0';
  const shortAnswerAccepted =
    qtype === 'short_answer' && Array.isArray(ansObj?.accepted)
      ? ansObj.accepted.map(a => String(a ?? '')).slice(0, 5)
      : [];

  return {
    qtype,
    prompt,
    explanation,
    correctAnswer: qtype === 'single_choice' ? String(item.correct_answer ?? '') : '',
    correctAnswers,
    distractors,
    statements,
    shortAnswerKind,
    shortAnswerValue,
    shortAnswerUnit,
    shortAnswerTolerance,
    shortAnswerAccepted,
    modelAnswer: String(item.model_answer ?? item.expected_answer ?? ''),
    rubric: String(item.rubric ?? ''),
    blocks: decodedBlocks,
    blocksModified: false,
    hasBlocks,
    dropBlocks: false,
    answerFormat: draft.answerFormat ?? null,
    requireExplanation: Boolean(explanation.trim()),
  };
}

export function validateDraftEditState(state: DraftEditState): { errors: string[]; warnings: string[] } {
  const errors: string[] = [];
  const warnings: string[] = [];

  if (!state.prompt.trim()) {
    errors.push('Nội dung câu hỏi không được để trống.');
  }
  if (state.requireExplanation && state.qtype !== 'short_essay' && !state.explanation.trim()) {
    errors.push('Lời giải thích không được để trống (câu gốc đã có lời giải).');
  }

  if (state.qtype === 'single_choice') {
    if (!state.correctAnswer.trim()) {
      errors.push('Đáp án đúng không được để trống.');
    }
    if (state.distractors.length < 2 || 1 + state.distractors.length > 5) {
      errors.push('Trắc nghiệm 1 đáp án cần 2 đến 4 phương án nhiễu (tổng tối đa 5 phương án).');
    }
    if (state.distractors.some(d => !d.text.trim())) {
      errors.push('Các phương án nhiễu không được để trống.');
    }
    const allOpts = [state.correctAnswer, ...state.distractors.map(d => d.text)].map(normOptionKey).filter(Boolean);
    if (new Set(allOpts).size !== allOpts.length) {
      errors.push('Các phương án lựa chọn phải khác nhau.');
    }
  } else if (state.qtype === 'multiple_choice') {
    if (state.correctAnswers.length < 2) {
      errors.push('Câu hỏi nhiều đáp án cần ít nhất 2 đáp án đúng.');
    }
    if (state.correctAnswers.some(c => !c.trim())) {
      errors.push('Các đáp án đúng không được để trống.');
    }
    if (state.distractors.length < 1 || state.correctAnswers.length + state.distractors.length > 5) {
      errors.push('Cần ít nhất 1 phương án nhiễu và tổng tối đa 5 phương án.');
    }
    if (state.distractors.some(d => !d.text.trim())) {
      errors.push('Các phương án nhiễu không được để trống.');
    }
    const allOpts = [...state.correctAnswers, ...state.distractors.map(d => d.text)]
      .map(normOptionKey)
      .filter(Boolean);
    if (new Set(allOpts).size !== allOpts.length) {
      errors.push('Các phương án lựa chọn phải khác nhau.');
    }
  } else if (state.qtype === 'true_false_4') {
    if (state.statements.length !== 4) {
      errors.push('Câu Đúng/Sai phải có đủ 4 mệnh đề (a, b, c, d).');
    }
    if (state.statements.some(s => !s.text.trim())) {
      errors.push('Tất cả 4 mệnh đề phải có nội dung.');
    }
    const keys = state.statements.map(s => normOptionKey(s.text)).filter(Boolean);
    if (new Set(keys).size !== keys.length) {
      errors.push('4 mệnh đề không được trùng nội dung.');
    }
    const trueCount = state.statements.filter(s => s.truth).length;
    if (trueCount < 1 || trueCount > 3) {
      errors.push('Phải có từ 1 đến 3 mệnh đề Đúng (không được toàn Đúng hoặc toàn Sai).');
    }
  } else if (state.qtype === 'short_answer') {
    const val = state.shortAnswerValue.trim();
    if (!val) {
      errors.push('Đáp án đối chiếu không được để trống.');
    } else if (state.shortAnswerKind === 'number') {
      const parsed = parseLocaleNumber(val);
      if (parsed === null) {
        errors.push('Đáp án số chưa hợp lệ (nhập số hữu tỉ, ví dụ -2,5 hoặc 12).');
      } else {
        const rawTol = state.shortAnswerTolerance.trim();
        const tol = rawTol === '' ? 0 : parseLocaleNumber(rawTol);
        const maxTol = Math.max(Math.abs(parsed) * 0.05, 0.05);
        if (tol === null || tol < 0 || tol > maxTol) {
          errors.push(`Sai số cho phép phải từ 0 đến ${Number(maxTol.toFixed(4))}.`);
        }
        if (state.answerFormat === 'thpt_4char_numeric' && !isValidThpt4CharNumeric(val)) {
          warnings.push('Cảnh báo Phần III (THPT 2025): đáp án vượt quá 4 ký tự hợp lệ (-, 0–9, dấu phẩy).');
        }
      }
    } else {
      if (val.length > 80) {
        errors.push('Đáp án văn bản ngắn không vượt quá 80 ký tự.');
      }
      const cleanedAccepted = state.shortAnswerAccepted.map(a => a.trim()).filter(Boolean);
      if (cleanedAccepted.length > 5) {
        errors.push('Tối đa 5 biến thể đáp án chấp nhận thêm.');
      }
      if (cleanedAccepted.some(a => a.length > 80)) {
        errors.push('Mỗi biến thể đáp án không vượt quá 80 ký tự.');
      }
    }
  } else if (state.qtype === 'short_essay') {
    if (!state.rubric.trim()) {
      errors.push('Hướng dẫn chấm / Rubric không được để trống.');
    }
  }

  return { errors, warnings };
}

export function buildEditedItemPayload(
  original: Record<string, unknown>,
  state: DraftEditState,
): Record<string, unknown> {
  const next: Record<string, unknown> = { ...original };
  const qtype = String(next.type ?? state.qtype);

  if (qtype === 'true_false_4') next.context = state.prompt.trim();
  else next.stem = state.prompt.trim();

  if (qtype !== 'short_essay') {
    next.explanation = state.explanation.trim();
  } else if (state.explanation.trim()) {
    next.explanation = state.explanation.trim();
  } else {
    delete next.explanation;
  }

  if (state.dropBlocks) {
    next.blocks = [];
  } else if (state.blocksModified) {
    next.blocks = encodeQuestionBlocks(state.blocks);
  }

  const mapDistractors = (origList: unknown) => {
    const origArr = Array.isArray(origList) ? origList : [];
    return state.distractors.map((d, idx) => {
      const origObj =
        origArr[idx] && typeof origArr[idx] === 'object'
          ? { ...(origArr[idx] as Record<string, unknown>) }
          : {};
      delete origObj.misconception;
      const base: Record<string, unknown> = { ...origObj, text: d.text.trim() };
      if (d.misconception.trim()) {
        base.misconception = d.misconception.trim();
      }
      return base;
    });
  };

  if (qtype === 'single_choice') {
    next.correct_answer = state.correctAnswer.trim();
    next.distractors = mapDistractors(original.distractors);
  } else if (qtype === 'multiple_choice') {
    next.correct_answers = state.correctAnswers.map(c => c.trim());
    next.distractors = mapDistractors(original.distractors);
  } else if (qtype === 'true_false_4') {
    const origStatements = Array.isArray(original.statements) ? original.statements : [];
    next.statements = state.statements.map((stmt, idx) => {
      const origStmt =
        origStatements[idx] && typeof origStatements[idx] === 'object'
          ? (origStatements[idx] as Record<string, unknown>)
          : {};
      return {
        ...origStmt,
        text: stmt.text.trim(),
        truth: stmt.truth,
      };
    });
  } else if (qtype === 'short_answer') {
    const prevAns =
      original.answer && typeof original.answer === 'object'
        ? { ...(original.answer as Record<string, unknown>) }
        : {};
    if (state.shortAnswerKind === 'number') {
      const rawTol = state.shortAnswerTolerance.trim();
      const tol = rawTol === '' ? 0 : (parseLocaleNumber(rawTol) ?? 0);
      next.answer = {
        ...prevAns,
        kind: 'number',
        value: state.shortAnswerValue.trim(),
        unit: state.shortAnswerUnit.trim(),
        tolerance: tol,
      };
    } else {
      const accepted = state.shortAnswerAccepted.map(a => a.trim()).filter(Boolean).slice(0, 5);
      next.answer = {
        ...prevAns,
        kind: 'text',
        value: state.shortAnswerValue.trim(),
        accepted,
      };
    }
  } else if (qtype === 'short_essay') {
    next.model_answer = state.modelAnswer.trim();
    next.rubric = state.rubric.trim();
    delete next.answer;
    delete next.answer_key;
    delete next.correct_answer;
    delete next.correct_answers;
  }

  return next;
}
