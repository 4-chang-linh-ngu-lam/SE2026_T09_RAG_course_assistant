import assert from 'node:assert/strict';
import test from 'node:test';
import { editorQuestion, encodeQuestion, publicQuestion } from '../src/lib/data/assessment-wire';
import { questionBlocks } from '../src/lib/data/learning-wire';
import { asQuestionBlocks } from '../src/lib/question-blocks';

const table = { kind: 'table', caption: 'Bảng 2. Dân số (triệu người)', headers: ['Năm', '2000', '2020'], rows: [['Dân số', '77,6', '97,6']] };

test('question blocks decode tables and notes, skipping kinds this build does not know', () => {
  assert.deepEqual(questionBlocks([table, { kind: 'note', text: 'Cho $g=10$ m/s².' }, { kind: 'image', blob: 'x' }]), [
    table,
    { kind: 'note', caption: '', text: 'Cho $g=10$ m/s².' },
  ]);
  assert.throws(() => questionBlocks([{ kind: 'table', headers: 'x', rows: [] }]));
});

test('AI draft blocks are read leniently on the review screen', () => {
  assert.deepEqual(asQuestionBlocks([table, null, { kind: 'table', headers: [], rows: [] }, 'x']), [table]);
  assert.deepEqual(asQuestionBlocks(undefined), []);
});

test('students receive the table with the question', () => {
  const question = publicQuestion({ id: 'q1', type: 'short_answer', prompt: 'Cho bảng số liệu sau. Dân số tăng bao nhiêu?', points: 0.25, blocks: [table] });
  assert.deepEqual(question.blocks, [table]);
});

test('saving an assessment draft keeps the table and the THPT exam structure', () => {
  const wire = {
    id: 'q1', type: 'single_choice', prompt: 'Cho bảng số liệu sau…', points: 0.25,
    options: [{ id: 'a', text: '$20$', label: 'A' }, { id: 'b', text: '$30$', label: 'B' }],
    key: 'a', explanation: '', rubric: '', reviewed: true, ai_proposed: true, manual_grading_required: false,
    accepted_answers: [], tolerance: 0, topic: 'Dân số',
    section_key: 'PART_1', group_id: 'grp-1', cognitive_level: 'van_dung', answer_format: null, lock_option_order: false,
    blocks: [table],
  };
  const encoded = encodeQuestion(editorQuestion(wire)) as Record<string, unknown>;
  assert.equal(encoded.section_key, 'PART_1');
  assert.equal(encoded.group_id, 'grp-1');
  assert.equal(encoded.cognitive_level, 'van_dung');
  assert.equal(encoded.lock_option_order, false);
  assert.equal('answer_format' in encoded, false);
  assert.deepEqual(encoded.blocks, [table]);
});

test('image blocks decode as references only and malformed ones are dropped', () => {
  const ref = {
    kind: 'image', caption: 'Hình 3', document_id: '11111111-1111-4111-8111-111111111111',
    document_version_id: '22222222-2222-4222-8222-222222222222', block_id: 'p3-b7', page: 3,
  };
  assert.deepEqual(questionBlocks([ref]), [{
    kind: 'image', caption: 'Hình 3', documentId: ref.document_id, documentVersionId: ref.document_version_id,
    blockId: 'p3-b7', page: 3,
  }]);
  assert.deepEqual(asQuestionBlocks([ref, { kind: 'image', caption: 'x' }]).map(b => b.kind), ['image']);
});

test('saving an assessment sends figure references back in the stored snake_case form', () => {
  const ref = {
    kind: 'image', caption: 'Hình 3', document_id: '11111111-1111-4111-8111-111111111111',
    document_version_id: '22222222-2222-4222-8222-222222222222', block_id: 'p3-b7',
  };
  const row = {
    id: 'q1', type: 'single_choice', prompt: 'Quan sát hình sau.', points: 0.25,
    options: [{ id: 'a', text: 'Đèn sáng', label: 'A' }, { id: 'b', text: 'Đèn tắt', label: 'B' }],
    key: 'a', explanation: '', rubric: '', reviewed: true, ai_proposed: true, manual_grading_required: false,
    accepted_answers: [], tolerance: 0, topic: 'Mạch điện', blocks: [ref],
  };
  const wire = encodeQuestion(editorQuestion(row)) as Record<string, unknown>;
  assert.deepEqual(wire.blocks, [ref]);
});

test('an imported multiple-choice question without editor-only fields still opens in the editor', () => {
  // Shape stored by AI exam-paper import before 09/12: no manual_grading_required,
  // accepted_answers or tolerance on choice questions.
  const imported = {
    id: 'q1', type: 'single_choice', prompt: 'Chọn đáp án đúng.', points: 0.25, key: 'a',
    options: [{ id: 'a', text: 'A', label: 'A' }, { id: 'b', text: 'B', label: 'B' }],
    explanation: '', rubric: '', reviewed: true, ai_proposed: true, topic: 'x', lock_option_order: false,
  };
  const question = editorQuestion(imported);
  assert.equal(question.manualGradingRequired, false);
  assert.deepEqual(question.acceptedAnswers, []);
  assert.equal(editorQuestion({ ...imported, type: 'short_essay', key: null, options: [] }).manualGradingRequired, true);
});
