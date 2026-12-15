import assert from 'node:assert/strict';
import test from 'node:test';
import {
  buildEditedItemPayload,
  initDraftEditState,
  validateDraftEditState,
} from '../src/features/exam-studio/review-edit';
import { isValidThpt4CharNumeric, QUIZ_FLAG_LABELS, QUIZ_REJECT_REASON_LABELS } from '../src/lib/domain';
import type { ExamDraftItem } from '../src/lib/exam-studio';

const BACKEND_REJECT_REASONS = [
  'wrong_key',
  'ambiguous',
  'off_curriculum',
  'too_easy',
  'too_hard',
  'language',
  'duplicate',
  'unsupported_by_source',
  'other',
] as const;

function makeDraft(item: Record<string, unknown>, extra: Partial<ExamDraftItem> = {}): ExamDraftItem {
  return {
    id: 'draft-1',
    slotId: 'r0-0',
    status: 'FLAGGED',
    level: 'hieu',
    item,
    reviewReason: null,
    learningItemId: null,
    flags: [],
    source: 'theory',
    regenerations: 0,
    formIndex: 1,
    duplicateOf: null,
    rowIndex: 0,
    sectionKey: 'PART_1',
    points: 0.25,
    answerFormat: null,
    ...extra,
  };
}

test('reject reason enum labels align 1-to-1 with backend review.REJECT_REASONS', () => {
  assert.deepEqual(Object.keys(QUIZ_REJECT_REASON_LABELS).sort(), [...BACKEND_REJECT_REASONS].sort());
});

test('THPT 4-char numeric guard mirrors backend checks.py', () => {
  for (const ok of ['12', '-2,5', '0,25', '1.5', '-123', '9999']) {
    assert.equal(isValidThpt4CharNumeric(ok), true, `expected valid: ${ok}`);
  }
  for (const bad of ['', '-12,34', '12345', '1,2,3', '12,', ',5', '-,5', '1-2', 'abc']) {
    assert.equal(isValidThpt4CharNumeric(bad), false, `expected invalid: ${bad}`);
  }
});

test('single_choice edit preserves misconception, supports removing blocks, and enforces distinct options', () => {
  const imageBlock = {
    kind: 'image',
    caption: 'Hình mạch điện',
    document_id: '11111111-1111-4111-8111-111111111111',
    document_version_id: '22222222-2222-4222-8222-222222222222',
    block_id: 'p1-f1',
    page: 1,
  };
  const draft = makeDraft({
    type: 'single_choice',
    stem: 'Giá trị của $\\frac{1}{2} + \\frac{1}{2}$ là?',
    correct_answer: '1',
    distractors: [
      { text: '2', misconception: 'Cộng tử giữ mẫu sai' },
      { text: '0,5', misconception: '' },
      { text: '0', misconception: 'Triệt tiêu' },
    ],
    explanation: 'Tổng hai nửa đơn vị bằng 1.',
    blocks: [imageBlock],
  });

  const state = initDraftEditState(draft)!;
  assert.equal(state.hasBlocks, true);
  assert.deepEqual(validateDraftEditState(state).errors, []);

  // Duplicate distractor with correct answer triggers guard.
  const dupState = { ...state, distractors: [{ text: '1', misconception: '' }, state.distractors[1]] };
  assert.ok(validateDraftEditState(dupState).errors.length > 0);

  // Drop blocks + update distractor misconception builds backend-compatible payload.
  const updatedState = {
    ...state,
    dropBlocks: true,
    distractors: state.distractors.map((d, i) => (i === 1 ? { ...d, misconception: 'Quên cộng 1/2 thứ hai' } : d)),
  };
  const payload = buildEditedItemPayload(draft.item!, updatedState);
  assert.deepEqual(payload.blocks, []);
  assert.equal((payload.distractors as Array<Record<string, unknown>>)[1].misconception, 'Quên cộng 1/2 thứ hai');
});

test('multiple_choice and true_false_4 editors enforce backend cardinality & balance rules', () => {
  const mcDraft = makeDraft({
    type: 'multiple_choice',
    stem: 'Chọn các kim loại kiềm:',
    correct_answers: ['Li', 'Na'],
    distractors: [{ text: 'Cu' }, { text: 'Fe' }],
    explanation: 'Nhóm IA gồm Li, Na.',
  });
  const mcState = initDraftEditState(mcDraft)!;
  assert.deepEqual(validateDraftEditState(mcState).errors, []);
  assert.ok(validateDraftEditState({ ...mcState, correctAnswers: ['Li'] }).errors.length > 0);
  const mcPayload = buildEditedItemPayload(mcDraft.item!, mcState);
  assert.deepEqual(mcPayload.correct_answers, ['Li', 'Na']);

  const tfDraft = makeDraft({
    type: 'true_false_4',
    context: 'Cho chuyển động thẳng biến đổi đều.',
    statements: [
      { text: 'Gia tốc không đổi.', truth: true, evidence: [{ quote: 'a = const' }] },
      { text: 'Vận tốc luôn không đổi.', truth: false, evidence: [{ quote: 'v thay đổi' }] },
      { text: 'Quãng đường tỉ lệ bậc nhất với t.', truth: false },
      { text: 'Đồ thị v-t là đường thẳng.', truth: true },
    ],
    explanation: 'Áp dụng công thức v = v0 + at.',
  });
  const tfState = initDraftEditState(tfDraft)!;
  assert.deepEqual(validateDraftEditState(tfState).errors, []);

  const allTrue = { ...tfState, statements: tfState.statements.map(s => ({ ...s, truth: true })) };
  assert.ok(validateDraftEditState(allTrue).errors.some(e => e.includes('1 đến 3')));

  const tfPayload = buildEditedItemPayload(tfDraft.item!, tfState);
  const stmts = tfPayload.statements as Array<Record<string, unknown>>;
  assert.deepEqual(stmts[0].evidence, [{ quote: 'a = const' }]);
});

test('short_answer warns on THPT 4-char violation & validates tolerance/text accepted list', () => {
  const numDraft = makeDraft(
    {
      type: 'short_answer',
      stem: 'Tính x biết 2x + 5 = 0.',
      answer: { kind: 'number', value: '-12,34', unit: 'm', tolerance: 0.1 },
      explanation: 'x = -2,5.',
    },
    { answerFormat: 'thpt_4char_numeric' },
  );
  const numState = initDraftEditState(numDraft)!;
  const checkWarn = validateDraftEditState(numState);
  assert.deepEqual(checkWarn.errors, []);
  assert.equal(checkWarn.warnings.length, 1);

  const tooBigTol = { ...numState, shortAnswerTolerance: '5' };
  assert.ok(validateDraftEditState(tooBigTol).errors.some(e => e.includes('Sai số')));

  const fixedNum = buildEditedItemPayload(numDraft.item!, {
    ...numState,
    shortAnswerValue: '-2,5',
    shortAnswerUnit: '',
    shortAnswerTolerance: '0',
  });
  assert.deepEqual((fixedNum.answer as Record<string, unknown>).value, '-2,5');
  assert.deepEqual((fixedNum.answer as Record<string, unknown>).tolerance, 0);

  const txtDraft = makeDraft({
    type: 'short_answer',
    stem: 'Nguyên tố nào có số hiệu Z = 6?',
    answer: { kind: 'text', value: 'Cacbon', accepted: ['Carbon', 'C'] },
    explanation: 'Z = 6 là Cacbon.',
  });
  const txtState = initDraftEditState(txtDraft)!;
  const txtPayload = buildEditedItemPayload(txtDraft.item!, {
    ...txtState,
    shortAnswerAccepted: ['C', 'Carbon', ' ', 'Than chì'],
  });
  assert.deepEqual((txtPayload.answer as Record<string, unknown>).accepted, ['C', 'Carbon', 'Than chì']);
});

test('short_essay strips forbidden answer keys while updating model_answer and rubric', () => {
  const essayDraft = makeDraft({
    type: 'short_essay',
    stem: 'Trình bày định luật bảo toàn khối lượng.',
    model_answer: 'Tổng khối lượng sản phẩm bằng tổng khối lượng chất tham gia.',
    rubric: 'Nêu đúng phát biểu (1đ).',
    answer: 'leak-to-strip',
  });
  const essayState = initDraftEditState(essayDraft)!;
  assert.deepEqual(validateDraftEditState(essayState).errors, []);
  const payload = buildEditedItemPayload(essayDraft.item!, essayState);
  assert.equal('answer' in payload, false);
  assert.equal(payload.rubric, 'Nêu đúng phát biểu (1đ).');
});

test('flag labels stay synced with Wave 2 backend quality flags', () => {
  for (const flag of [
    'equivalent_numeric_options',
    'true_false_trivial_negation_pair',
    'essay_rubric_copies_model_answer',
  ]) {
    assert.ok(QUIZ_FLAG_LABELS[flag], `missing label for flag: ${flag}`);
  }
});
