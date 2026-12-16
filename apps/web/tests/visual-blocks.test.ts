import assert from 'node:assert/strict';
import test from 'node:test';
import { encodeQuestion, publicQuestion } from '../src/lib/data/assessment-wire';
import { encodeQuestionBlocks, questionBlocks } from '../src/lib/data/learning-wire';
import { asQuestionBlocks } from '../src/lib/question-blocks';
import {
  asymptoteLineCoords,
  computeBondSegments,
  formatAtomLabel,
  isVisualBlock,
  plotProject,
} from '../src/lib/visual-geometry';

const VALID_HASH = 'sha256:' + 'a'.repeat(64);
const VALID_HASH_2 = 'sha256:' + 'b'.repeat(64);
const VALID_HASH_3 = 'sha256:' + 'c'.repeat(64);

const variationBlockTeacher = {
  id: 'blk_vt_1',
  kind: 'variation_table',
  schema_version: 1,
  origin: 'ai_spec',
  placement: 'stem',
  spec: { function: { class: 'rat_21', expr: '(x^2 + 1)/(x - 1)' } },
  computed: {
    xs: [
      { tex: '-\\infty', exact: '-inf' },
      { tex: '0', exact: '0' },
      { tex: '1', exact: '1' },
      { tex: '2', exact: '2' },
      { tex: '+\\infty', exact: '+inf' },
    ],
    d_marks: ['', '0', 'd', '0', ''],
    signs: ['+', '-', '-', '+'],
    arrows: ['up', 'down', 'down', 'up'],
    ys: [
      { kind: 'inf', v: '-\\infty', pos: 'bottom' },
      { kind: 'value', v: '-1', pos: 'top' },
      {
        kind: 'jump',
        left: { v: '-\\infty', pos: 'bottom' },
        right: { v: '+\\infty', pos: 'top' },
      },
      { kind: 'value', v: '3', pos: 'bottom' },
      { kind: 'inf', v: '+\\infty', pos: 'top' },
    ],
  },
  engine: { name: 'lumi-visual', version: '1.0.0' },
  spec_hash: VALID_HASH,
  caption: 'Bảng biến thiên của hàm số',
  alt: 'Bảng biến thiên có một điểm gián đoạn',
};

const plotBlockStudent = {
  id: 'blk_fp_1',
  kind: 'function_plot',
  schema_version: 1,
  origin: 'teacher',
  placement: 'stem',
  computed: {
    window: { x0: -4, x1: 4, y0: -6, y1: 6 },
    segments: [
      [
        [-3, -2],
        [0, 1],
      ],
      [
        [1.5, 4],
        [3, 5],
      ],
    ],
    asymptotes: [
      { type: 'v', x: 1 },
      { type: 'oblique', slope: 1, intercept: 1 },
    ],
    points: [{ x: 0, y: 1, label: 'A', guides: true }],
    ticks: { x: [-2, 1, 2], y: [-2, 1, 4] },
    axis_labels: { x: 'x', y: 'y', origin: 'O' },
  },
  spec_hash: VALID_HASH_2,
  caption: 'Đồ thị $(C)$',
  alt: 'Đồ thị hàm phân thức trên hệ trục Oxy',
};

const chemBlockStudent = {
  id: 'blk_chem_1',
  kind: 'chem_structure',
  schema_version: 1,
  origin: 'teacher',
  placement: 'stem',
  computed: {
    atoms: [
      { id: 0, el: 'C', x: 0, y: 0, charge: 0, h: 3 },
      { id: 1, el: 'O', x: 1, y: 0, charge: 0, h: 1 },
    ],
    bonds: [{ a: 0, b: 1, order: 1, aromatic: false }],
    viewBox: [-1, -1, 3, 2],
    formula: 'CH4O',
    style: 'condensed_2d',
    name: '',
  },
  spec_hash: VALID_HASH_3,
  caption: '',
  alt: 'Công thức cấu tạo hóa học có công thức phân tử CH4O.',
};

test('visual blocks decode cleanly for teacher and student shapes across all 3 kinds', () => {
  const decoded = questionBlocks([variationBlockTeacher, plotBlockStudent, chemBlockStudent]);
  assert.equal(decoded.length, 3);
  assert.deepEqual(
    decoded.map(b => b.kind),
    ['variation_table', 'function_plot', 'chem_structure'],
  );
  assert.equal(isVisualBlock(decoded[0]), true);

  // Teacher draft keeps optional spec/engine on round-trip
  const teacherEncoded = encodeQuestionBlocks([decoded[0]])[0];
  assert.equal(teacherEncoded.kind, 'variation_table');
  assert.ok('spec' in teacherEncoded);

  // Student publicQuestion carries no spec/engine when API stripped them
  const studentQ = publicQuestion({
    id: 'q-vis-1',
    type: 'single_choice',
    prompt: 'Cho bảng biến thiên và đồ thị dưới đây.',
    points: 0.25,
    options: [
      { id: 'a', text: 'A' },
      { id: 'b', text: 'B' },
    ],
    blocks: [plotBlockStudent, chemBlockStudent],
  });
  assert.equal(studentQ.blocks?.length, 2);
  const firstStudent = studentQ.blocks?.[0];
  assert.ok(firstStudent && isVisualBlock(firstStudent));
  assert.equal('spec' in firstStudent, false);
  assert.equal('engine' in firstStudent, false);

  const wire = encodeQuestion({
    id: 'q-vis-2',
    type: 'single_choice',
    prompt: 'Câu hỏi mẫu.',
    points: 0.25,
    options: [
      { id: 'a', text: 'A' },
      { id: 'b', text: 'B' },
    ],
    key: 'a',
    explanation: '',
    rubric: '',
    reviewed: true,
    aiProposed: false,
    manualGradingRequired: false,
    acceptedAnswers: [],
    tolerance: 0,
    topic: 'Hàm số',
    blocks: [decoded[1]],
  }) as Record<string, unknown>;
  assert.equal(Array.isArray(wire.blocks), true);
  assert.equal((wire.blocks as Array<Record<string, unknown>>)[0].kind, 'function_plot');
});

test('malformed visual blocks are skipped leniently without crashing valid blocks', () => {
  const tooManyPts = Array.from({ length: 401 }, (_, i) => [i * 0.01, i * 0.01]);
  const badHash = { ...chemBlockStudent, spec_hash: 'bad-hash' };
  const badVersion = { ...chemBlockStudent, schema_version: 2 };
  const badVariationLens = {
    ...variationBlockTeacher,
    computed: {
      ...variationBlockTeacher.computed,
      signs: ['+'],
    },
  };
  const jumpWithoutDMark = {
    ...variationBlockTeacher,
    computed: {
      ...variationBlockTeacher.computed,
      d_marks: ['', '0', '0', '0', ''],
    },
  };
  const invertedWindowPlot = {
    ...plotBlockStudent,
    computed: {
      ...plotBlockStudent.computed,
      window: { x0: 4, x1: -4, y0: -2, y1: 2 },
    },
  };
  const nanWindowPlot = {
    ...plotBlockStudent,
    computed: {
      ...plotBlockStudent.computed,
      window: { x0: -4, x1: Number.NaN, y0: -2, y1: 2 },
    },
  };
  const overflowPointsPlot = {
    ...plotBlockStudent,
    computed: {
      ...plotBlockStudent.computed,
      segments: [tooManyPts],
    },
  };
  const danglingBondChem = {
    ...chemBlockStudent,
    computed: {
      ...chemBlockStudent.computed,
      bonds: [{ a: 0, b: 99, order: 1, aromatic: false }],
    },
  };
  const nonPositiveViewBoxChem = {
    ...chemBlockStudent,
    computed: {
      ...chemBlockStudent.computed,
      viewBox: [0, 0, 0, 2],
    },
  };

  const surviving = asQuestionBlocks([
    badHash,
    badVersion,
    badVariationLens,
    jumpWithoutDMark,
    invertedWindowPlot,
    nanWindowPlot,
    overflowPointsPlot,
    danglingBondChem,
    nonPositiveViewBoxChem,
    chemBlockStudent,
  ]);
  assert.equal(surviving.length, 1);
  assert.equal(surviving[0].kind, 'chem_structure');

  // Wire decoder skips malformed visual blocks too instead of throwing.
  assert.equal(questionBlocks([badHash, plotBlockStudent]).length, 1);
});

test('visual geometry helpers project plots, asymptotes, bonds, and atom labels deterministically', () => {
  const win = { x0: -4, x1: 4, y0: -2, y1: 6 };
  const [ox, oy] = plotProject(0, 0, win, 360, 270, 28);
  assert.equal(ox, 180);
  // y=0 is 6 units below y1=6 over total height 8 -> 28 + 0.75*(270-56) = 188.5
  assert.equal(oy, 188.5);

  assert.deepEqual(asymptoteLineCoords({ type: 'v', x: 1 }, win), [1, -2, 1, 6]);
  assert.equal(asymptoteLineCoords({ type: 'v', x: 9 }, win), null);
  assert.deepEqual(asymptoteLineCoords({ type: 'h', y: 2 }, win), [-4, 2, 4, 2]);
  assert.equal(asymptoteLineCoords({ type: 'h', y: -5 }, win), null);
  const ob = asymptoteLineCoords({ type: 'oblique', slope: 1, intercept: 1 }, win);
  assert.ok(ob && ob.length === 4);

  assert.equal(computeBondSegments(0, 0, 1, 0, 1, false).length, 1);
  const dbl = computeBondSegments(0, 0, 1, 0, 2, false);
  assert.equal(dbl.length, 2);
  assert.equal(Boolean(dbl[1].dashed), false);
  const arom = computeBondSegments(0, 0, 1, 0, 1, true);
  assert.equal(arom.length, 2);
  assert.equal(arom[1].dashed, true);
  assert.equal(computeBondSegments(0, 0, 1, 0, 3, false).length, 3);

  const internalC = { id: 1, el: 'C', x: 0, y: 0, charge: 0, h: 2 };
  const terminalC = { id: 0, el: 'C', x: 0, y: 0, charge: 0, h: 3 };
  const isolatedCh4 = { id: 4, el: 'C', x: 0, y: 0, charge: 0, h: 4 };
  const chargedN = { id: 2, el: 'N', x: 1, y: 0, charge: 1, h: 3 };
  const anionO = { id: 3, el: 'O', x: 2, y: 0, charge: -2, h: 0 };

  assert.equal(formatAtomLabel(internalC, 'skeletal', false), null);
  assert.equal(formatAtomLabel(terminalC, 'skeletal', false), null);
  assert.deepEqual(formatAtomLabel(isolatedCh4, 'skeletal', true), { symbol: 'C', hCount: 4, chargeText: '' });
  assert.deepEqual(formatAtomLabel(internalC, 'condensed_2d', false), { symbol: 'C', hCount: 2, chargeText: '' });
  assert.deepEqual(formatAtomLabel(chargedN, 'condensed_2d', true), { symbol: 'N', hCount: 3, chargeText: '+' });
  assert.deepEqual(formatAtomLabel(anionO, 'condensed_2d', true), { symbol: 'O', hCount: 0, chargeText: '2-' });
});
