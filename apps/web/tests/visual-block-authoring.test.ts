import assert from 'node:assert/strict';
import test from 'node:test';
import { aiOperations, findAiOperation } from '../src/lib/api/ai-operations';
import { buildEditedItemPayload, initDraftEditState } from '../src/features/exam-studio/review-edit';
import {
  assignVariantFigures,
  buildManualTableSpec,
  choiceOptionRefs,
  buildPlotView,
  commitVisualBlock,
  DEFAULT_MANUAL_TABLE,
  DEFAULT_PLOT_VIEW,
  draftOptionRefs,
  encodeQuestionBlocks,
  readManualTable,
  readPlotView,
  resizeManualTable,
  splitOptionBlocks,
  type ManualTableDraft,
} from '../src/lib/question-blocks';
import type { VisualQuestionBlock } from '../src/lib/domain';
import type { ExamDraftItem } from '../src/lib/exam-studio';

const SAMPLE_HASH = 'sha256:' + 'd'.repeat(64);
const SAMPLE_CLASS_UUID = '11111111-1111-4111-8111-111111111111';

const sampleVariation: VisualQuestionBlock = {
  id: 'blk_vt_edit',
  kind: 'variation_table',
  schema_version: 1,
  origin: 'teacher',
  placement: 'stem',
  spec: { function: { class: 'poly3', expr: 'x^3 - 3*x' } },
  computed: {
    xs: [
      { tex: '-\\infty', exact: '-inf' },
      { tex: '-1', exact: '-1' },
      { tex: '1', exact: '1' },
      { tex: '+\\infty', exact: '+inf' },
    ],
    d_marks: ['', '0', '0', ''],
    signs: ['+', '-', '+'],
    arrows: ['up', 'down', 'up'],
    ys: [
      { kind: 'inf', v: '-\\infty', pos: 'bottom' },
      { kind: 'value', v: '2', pos: 'top' },
      { kind: 'value', v: '-2', pos: 'bottom' },
      { kind: 'inf', v: '+\\infty', pos: 'top' },
    ],
  },
  engine: { name: 'lumi-visual', version: '1.0.0' },
  spec_hash: SAMPLE_HASH,
  caption: 'BBT mẫu',
  alt: 'Bảng biến thiên hàm bậc 3',
};

function makeDraft(item: Record<string, unknown>): ExamDraftItem {
  return {
    id: 'draft-v1',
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
  };
}

test('aiOperations registers visual-blocks catalog & build routes with strict UUID check', () => {
  assert.equal(aiOperations.getVisualBlockCatalog.method, 'GET');
  assert.equal(aiOperations.buildVisualBlock.method, 'POST');

  const catalogMatch = findAiOperation('GET', ['classes', SAMPLE_CLASS_UUID, 'quiz', 'visual-blocks', 'catalog']);
  assert.ok(catalogMatch && catalogMatch[0] === 'getVisualBlockCatalog');

  const buildMatch = findAiOperation('POST', ['classes', SAMPLE_CLASS_UUID, 'quiz', 'visual-blocks', 'build']);
  assert.ok(buildMatch && buildMatch[0] === 'buildVisualBlock');

  assert.equal(findAiOperation('POST', ['classes', 'not-a-uuid', 'quiz', 'visual-blocks', 'build']), undefined);
  assert.equal(findAiOperation('GET', ['classes', SAMPLE_CLASS_UUID, 'quiz', 'visual-blocks', 'build']), undefined);
});

test('exam review edit state supports adding/modifying visual blocks and preserving dropBlocks', () => {
  const draft = makeDraft({
    type: 'single_choice',
    stem: 'Quan sát bảng biến thiên sau.',
    correct_answer: 'A',
    distractors: [{ text: 'B' }, { text: 'C' }, { text: 'D' }],
    explanation: 'Giải thích.',
  });

  const init = initDraftEditState(draft)!;
  assert.deepEqual(init.blocks, []);
  assert.equal(init.blocksModified, false);
  assert.equal(init.hasBlocks, false);

  // Teacher inserts a visual block via VisualBlockEditor
  const withVisual = {
    ...init,
    blocks: [sampleVariation],
    blocksModified: true,
    hasBlocks: true,
    dropBlocks: false,
  };
  const encodedPayload = buildEditedItemPayload(draft.item!, withVisual);
  assert.equal(Array.isArray(encodedPayload.blocks), true);
  assert.equal((encodedPayload.blocks as Array<Record<string, unknown>>).length, 1);
  assert.equal((encodedPayload.blocks as Array<Record<string, unknown>>)[0].kind, 'variation_table');
  assert.equal((encodedPayload.blocks as Array<Record<string, unknown>>)[0].spec_hash, SAMPLE_HASH);

  // Setting dropBlocks overrides to []
  const droppedPayload = buildEditedItemPayload(draft.item!, { ...withVisual, dropBlocks: true });
  assert.deepEqual(droppedPayload.blocks, []);
});

test('commitVisualBlock clears alt on edit and respects maxBlocks limit', () => {
  const updated = commitVisualBlock({
    list: [sampleVariation],
    preview: sampleVariation,
    editIndex: 0,
    placement: 'solution',
    caption: '  BBT cập nhật  ',
    alt: '   ',
    maxBlocks: 3,
  });
  assert.ok(updated && updated.length === 1);
  const block = updated[0] as VisualQuestionBlock;
  assert.equal(block.placement, 'solution');
  assert.equal(block.caption, 'BBT cập nhật');
  assert.equal(block.alt, '');
  assert.equal(encodeQuestionBlocks(updated)[0].alt, '');

  const overflow = commitVisualBlock({
    list: [sampleVariation, sampleVariation, sampleVariation],
    preview: sampleVariation,
    editIndex: null,
    placement: 'stem',
    caption: '',
    alt: 'Mới',
    maxBlocks: 3,
  });
  assert.equal(overflow, null);
});

test('buildPlotView sends only non-default plot options and "auto" otherwise', () => {
  assert.deepEqual(buildPlotView(DEFAULT_PLOT_VIEW), { view: 'auto' });
  assert.deepEqual(buildPlotView({ ...DEFAULT_PLOT_VIEW, asymptotes: false }), {
    view: { asymptotes: false },
  });
  // Hiding the points hides their guides too: only key_points is sent.
  assert.deepEqual(buildPlotView({ ...DEFAULT_PLOT_VIEW, keyPoints: false, guides: false }), {
    view: { key_points: false },
  });
  assert.deepEqual(
    buildPlotView({ ...DEFAULT_PLOT_VIEW, window: { x0: '-4', x1: '6', y0: '-2,5', y1: '8' } }),
    { view: { window: { x0: -4, x1: 6, y0: -2.5, y1: 8 } } },
  );
});

test('buildPlotView rejects an incomplete or inverted custom window', () => {
  const blank = buildPlotView({ ...DEFAULT_PLOT_VIEW, window: { x0: '', x1: '5', y0: '-5', y1: '5' } });
  assert.ok('error' in blank);
  const inverted = buildPlotView({ ...DEFAULT_PLOT_VIEW, window: { x0: '5', x1: '-5', y0: '-5', y1: '5' } });
  assert.ok('error' in inverted);
  const text = buildPlotView({ ...DEFAULT_PLOT_VIEW, window: { x0: 'a', x1: '5', y0: '-5', y1: '5' } });
  assert.ok('error' in text);
});

test('readPlotView round-trips the stored spec.view', () => {
  assert.deepEqual(readPlotView('auto'), DEFAULT_PLOT_VIEW);
  assert.deepEqual(readPlotView(undefined), DEFAULT_PLOT_VIEW);
  const stored = { asymptotes: false, window: { x0: -4, x1: 6, y0: -5, y1: 8 } };
  const options = readPlotView(stored);
  assert.deepEqual(options, {
    asymptotes: false,
    keyPoints: true,
    guides: true,
    window: { x0: '-4', x1: '6', y0: '-5', y1: '8' },
  });
  assert.deepEqual(buildPlotView(options), { view: stored });
});

test('buildManualTableSpec sends the declared table and names the first missing cell', () => {
  const built = buildManualTableSpec(DEFAULT_MANUAL_TABLE, { signOnly: false });
  assert.deepEqual(built, {
    manual: {
      xs: ['-inf', '-1', '1', '+inf'],
      signs: ['+', '-', '+'],
      marks: ['', '0', '0', ''],
      ys: ['-inf', '3', '-1', '+inf'],
    },
  });
  const signOnly = buildManualTableSpec(DEFAULT_MANUAL_TABLE, { signOnly: true });
  assert.ok('manual' in signOnly && !('ys' in signOnly.manual));

  const jump: ManualTableDraft = {
    columns: [
      { x: '−∞', mark: '', y: '2', yLeft: '', yRight: '' },
      { x: '1', mark: 'd', y: '', yLeft: '-∞', yRight: '+∞' },
      { x: '+∞', mark: '', y: '2,5', yLeft: '', yRight: '' },
    ],
    signs: ['-', '-'],
  };
  assert.deepEqual(buildManualTableSpec(jump, { signOnly: false }), {
    manual: {
      xs: ['-inf', '1', '+inf'],
      signs: ['-', '-'],
      marks: ['', 'd', ''],
      ys: ['2', { left: '-inf', right: '+inf' }, '2.5'],
    },
  });
  const missing = buildManualTableSpec(
    { ...jump, columns: [jump.columns[0], { ...jump.columns[1], yRight: '' }, jump.columns[2]] },
    { signOnly: false },
  );
  assert.ok('error' in missing && missing.error.includes('Cột 2'));
});

test('resizeManualTable keeps the borders unmarked and readManualTable round-trips', () => {
  const grown = resizeManualTable(DEFAULT_MANUAL_TABLE, 6);
  assert.equal(grown.columns.length, 6);
  assert.equal(grown.signs.length, 5);
  assert.equal(grown.columns[5].x, '+inf');
  const shrunk = resizeManualTable(DEFAULT_MANUAL_TABLE, 2);
  assert.deepEqual(shrunk.columns.map(c => [c.x, c.mark]), [['-inf', ''], ['+inf', '']]);
  assert.equal(resizeManualTable(DEFAULT_MANUAL_TABLE, 20).columns.length, 9);

  const spec = buildManualTableSpec(DEFAULT_MANUAL_TABLE, { signOnly: false });
  assert.ok('manual' in spec);
  assert.deepEqual(readManualTable(spec), DEFAULT_MANUAL_TABLE);
  assert.equal(readManualTable({ function: { class: 'poly3', expr: 'x^3' } }), null);
});

test('option figures: refs, split in option order, one per option, variants fill free options', () => {
  const plot = (id: string, optionId?: string): VisualQuestionBlock =>
    ({
      id,
      kind: 'function_plot',
      schema_version: 1,
      origin: 'teacher',
      placement: optionId ? 'option' : 'stem',
      ...(optionId ? { option_id: optionId } : {}),
      computed: { window: { x0: -1, x1: 1, y0: -1, y1: 1 }, ticks: { x: [], y: [] }, segments: [], asymptotes: [], points: [] },
      spec_hash: 'sha256:' + '0'.repeat(64),
      caption: '',
      alt: '',
    }) as unknown as VisualQuestionBlock;
  const options = choiceOptionRefs([{ id: 'o1', label: 'A' }, { id: 'o2', label: '' }, { id: 'o3', label: 'C' }]);
  assert.deepEqual(options.map(o => o.label), ['A', 'B', 'C']);
  assert.deepEqual(
    draftOptionRefs({ type: 'single_choice', correct_answer: 'x', distractors: [{ text: 'y' }, { text: 'z' }] }).map(o => o.id),
    ['answer:0', 'distractor:0', 'distractor:1'],
  );
  assert.deepEqual(draftOptionRefs({ type: 'short_answer' }), []);

  const { general, bound } = splitOptionBlocks([plot('s'), plot('c', 'o3'), plot('a', 'o1'), plot('x', 'zz')], options);
  assert.deepEqual(general.map(b => (b as VisualQuestionBlock).id), ['s', 'x']);
  assert.deepEqual(bound.map(b => [b.option.label, b.block.id]), [['A', 'a'], ['C', 'c']]);

  const list = [plot('a', 'o1')];
  assert.equal(
    commitVisualBlock({ list, preview: plot('b'), editIndex: null, placement: 'option', caption: '', alt: '', maxBlocks: 10, optionId: 'o1' }),
    null,
  );
  const committed = commitVisualBlock({ list, preview: plot('b', 'o9'), editIndex: null, placement: 'stem', caption: '', alt: '', maxBlocks: 10, optionId: 'o2' });
  assert.ok(committed && !('option_id' in committed[1]));

  const filled = assignVariantFigures({ list, variants: [plot('v1'), plot('v2'), plot('v3')], options, exceptId: 'o1', maxBlocks: 10 });
  assert.equal(filled.placed, 2);
  assert.deepEqual(filled.list.map(b => (b as VisualQuestionBlock).option_id), ['o1', 'o2', 'o3']);
});
