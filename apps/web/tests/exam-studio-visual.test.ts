import assert from 'node:assert/strict';
import test from 'node:test';
import {
  applyMatrixVisualPreset,
  buildMatrixFromPreset,
  inferExamSubject,
  resolveApiSubject,
  subjectVisualSupport,
  type ExamMatrixCell,
  type ExamPreset,
} from '../src/lib/exam-studio';

test('subjectVisualSupport identifies math and chem domains cleanly without KHTN false positive', () => {
  assert.equal(subjectVisualSupport('Toán học'), 'math');
  assert.equal(subjectVisualSupport('Toán 12'), 'math');
  assert.equal(subjectVisualSupport('Hóa học'), 'chem');
  assert.equal(subjectVisualSupport('Hoá học 11'), 'chem');
  assert.equal(subjectVisualSupport('Khoa học tự nhiên'), null);
  assert.equal(subjectVisualSupport('Vật lí'), null);
  assert.equal(subjectVisualSupport('Khác'), null);
});

test('inferExamSubject and resolveApiSubject decouple normalized subject from freeform class name', () => {
  assert.equal(inferExamSubject('thpt_2025_khtn', 'Lớp KHTN 01', 'TOÁN GIỮA KỲ'), 'Toán học');
  assert.equal(inferExamSubject('thpt_2025_khtn', 'Hóa nâng cao'), 'Hóa học');
  assert.equal(inferExamSubject('thpt_2025_khtn', 'Khoa học tự nhiên'), 'Khác');
  assert.equal(inferExamSubject('thpt_2025_toan', 'Lớp nâng cao'), 'Toán học');

  assert.equal(resolveApiSubject('Toán học', 'KHTN - Giữa kỳ'), 'Toán học');
  assert.equal(resolveApiSubject('Hóa học', 'Khoa học tự nhiên'), 'Hóa học');
  assert.equal(resolveApiSubject('Khác', 'Vật lí đại cương'), 'Vật lí đại cương');
});

test('applyMatrixVisualPreset configures off, auto, and ~25% boost cleanly without mutating short_essay', () => {
  const samplePreset: ExamPreset = {
    id: 'thpt_2025_toan',
    label: 'Toán THPT',
    description: '',
    durationMinutes: 90,
    examFormat: 'THPT_2025',
    scoringRules: {},
    totalItems: 20,
    totalPoints: 10,
    sections: [
      {
        sectionKey: 'PART_1',
        title: 'Phần I',
        itemType: 'single_choice',
        aiItemType: 'single_choice',
        count: 12,
        pointsPerItem: 0.25,
        shuffleItems: true,
        shuffleOptions: true,
      },
      {
        sectionKey: 'PART_2',
        title: 'Phần II',
        itemType: 'true_false',
        aiItemType: 'true_false_4',
        count: 4,
        pointsPerItem: 1.0,
        shuffleItems: true,
        shuffleOptions: false,
      },
      {
        sectionKey: 'PART_4',
        title: 'Phần IV',
        itemType: 'short_essay',
        aiItemType: 'short_essay',
        count: 4,
        pointsPerItem: 1.0,
        shuffleItems: false,
        shuffleOptions: false,
      },
    ],
  };

  const matrix: ExamMatrixCell[] = buildMatrixFromPreset(samplePreset, ['Chương 1', 'Chương 2'], 'theory');
  assert.ok(matrix.every(cell => cell.visualMode === undefined));

  const turnedOff = applyMatrixVisualPreset(matrix, 'off');
  assert.ok(turnedOff.every(cell => cell.visualMode === 'off'));

  const boosted = applyMatrixVisualPreset(turnedOff, 'boost');
  const boostedCount = boosted
    .filter(cell => cell.visualMode === 'prefer')
    .reduce((sum, cell) => sum + cell.count, 0);
  assert.ok(boostedCount >= 5); // >= 25% of 20 items
  assert.ok(boosted.filter(cell => cell.type === 'short_essay').every(cell => cell.visualMode === undefined));

  const resetAuto = applyMatrixVisualPreset(boosted, 'auto');
  assert.ok(resetAuto.every(cell => cell.visualMode === undefined));
});
