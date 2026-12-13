import assert from 'node:assert/strict';
import test from 'node:test';
import { buildMatrixFromPreset, type ExamMatrixCell, type ExamPreset, type ExamPresetSection } from '../src/lib/exam-studio';

const part = (sectionKey: string, aiItemType: ExamPresetSection['aiItemType'], count: number, pointsPerItem: number): ExamPresetSection => ({
  sectionKey,
  title: sectionKey,
  itemType: aiItemType === 'true_false_4' ? 'true_false' : aiItemType,
  aiItemType,
  count,
  pointsPerItem,
  shuffleItems: true,
  shuffleOptions: true,
});

// Same shape as hybrid_70_30 in services/rag/generation/tasks/quiz/presets.py.
const hybrid: ExamPreset = {
  id: 'hybrid_70_30',
  label: 'Hybrid',
  description: '',
  durationMinutes: 45,
  examFormat: 'HYBRID',
  scoringRules: {},
  totalItems: 24,
  totalPoints: 10,
  sections: [
    part('PART_1', 'single_choice', 16, 0.25),
    part('PART_2', 'true_false_4', 2, 1),
    part('PART_3', 'short_answer', 4, 0.25),
    part('PART_4', 'short_essay', 2, 1.5),
  ],
};

function levels(rows: ExamMatrixCell[], sectionKey: string) {
  const out: Record<string, number> = {};
  for (const row of rows.filter(r => r.sectionKey === sectionKey)) {
    const key = `${row.level}/${row.source}`;
    out[key] = (out[key] ?? 0) + row.count;
  }
  return out;
}

const total = (rows: ExamMatrixCell[]) => rows.reduce((sum, row) => sum + row.count, 0);
const points = (rows: ExamMatrixCell[]) => rows.reduce((sum, row) => sum + row.count * (row.points ?? 0), 0);

test('preset matrix mixes cognitive levels inside every part (mirrors presets.py)', () => {
  const rows = buildMatrixFromPreset(hybrid, ['Chương 1']);
  assert.deepEqual(levels(rows, 'PART_1'), { 'biet/theory': 6, 'hieu/theory': 5, 'van_dung/theory': 5 });
  assert.equal(total(rows), 24);
  assert.equal(points(rows), 10);

  const spread = buildMatrixFromPreset(hybrid, ['C1', 'C2', 'C3', 'C4', 'C5']);
  const perSection = new Map<string, number>();
  for (const row of spread) perSection.set(String(row.section), (perSection.get(String(row.section)) ?? 0) + row.count);
  assert.equal(total(spread), 24);
  assert.ok(Math.max(...perSection.values()) - Math.min(...perSection.values()) <= 1);
});

test('preset matrix takes exercises only for application levels and only where a section has exercises', () => {
  const mixed = buildMatrixFromPreset(hybrid, ['Bài 1'], 'mixed');
  assert.deepEqual(levels(mixed, 'PART_1'), { 'biet/theory': 6, 'hieu/theory': 5, 'van_dung/exercise': 5 });
  assert.ok(mixed.filter(r => r.sectionKey === 'PART_2').every(r => r.source === 'theory'));

  const exercise = buildMatrixFromPreset(hybrid, ['Bài 1'], 'exercise');
  assert.deepEqual(levels(exercise, 'PART_1'), { 'biet/theory': 6, 'van_dung/exercise': 10 });

  const gated = buildMatrixFromPreset(hybrid, ['Bài 1', 'Bài 2'], 'exercise', index => index === 1);
  assert.ok(gated.filter(r => r.section === 'Bài 1').every(r => r.source === 'theory'));
  assert.ok(gated.some(r => r.section === 'Bài 2' && r.source === 'exercise'));
  for (const rows of [mixed, exercise, gated]) {
    assert.equal(total(rows), 24);
    assert.equal(points(rows), 10);
    assert.ok(rows.filter(r => r.source === 'exercise').every(r => r.level === 'van_dung'));
  }
});
