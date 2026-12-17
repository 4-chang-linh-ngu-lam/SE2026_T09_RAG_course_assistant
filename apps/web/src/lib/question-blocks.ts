import type { QuestionBlock, VisualPlacement, VisualQuestionBlock } from './domain';
import { isVisualBlock, parseVisualBlockLenient } from './visual-geometry';

const isText = (value: unknown): value is string => typeof value === 'string';

/**
 * Lenient reading of ``item.blocks`` from an AI draft (raw JSON the review screen
 * shows as is): malformed entries are dropped instead of failing the whole list.
 */
export function asQuestionBlocks(value: unknown): QuestionBlock[] {
  if (!Array.isArray(value)) return [];
  const blocks: QuestionBlock[] = [];
  for (const entry of value) {
    if (!entry || typeof entry !== 'object') continue;
    const row = entry as Record<string, unknown>;
    const visual = parseVisualBlockLenient(row);
    if (visual) {
      blocks.push(visual);
      continue;
    }
    const caption = isText(row.caption) ? row.caption : '';
    if (row.kind === 'table' && Array.isArray(row.headers) && Array.isArray(row.rows)) {
      const headers = row.headers.filter(isText);
      const rows = row.rows
        .filter((cells): cells is unknown[] => Array.isArray(cells))
        .map(cells => cells.map(cell => (isText(cell) ? cell : '')));
      if (headers.length) blocks.push({ kind: 'table', caption, headers, rows });
    } else if (row.kind === 'note' && isText(row.text)) {
      blocks.push({ kind: 'note', caption, text: row.text });
    } else if (row.kind === 'image' && isText(row.document_id) && isText(row.document_version_id) && isText(row.block_id)) {
      const page = typeof row.page === 'number' && Number.isInteger(row.page) && row.page >= 1 ? row.page : undefined;
      blocks.push({
        kind: 'image', caption, documentId: row.document_id, documentVersionId: row.document_version_id,
        blockId: row.block_id, ...(page ? { page } : {}),
      });
    }
  }
  return blocks;
}

/** Wire form of question blocks (snake_case figure references, as Learning stores them). */
export function encodeQuestionBlocks(blocks: QuestionBlock[]): Record<string, unknown>[] {
  return blocks.map(block => {
    if (isVisualBlock(block)) return { ...block };
    if (block.kind !== 'image') return { ...block };
    return {
      kind: 'image', caption: block.caption, document_id: block.documentId,
      document_version_id: block.documentVersionId, block_id: block.blockId, ...(block.page ? { page: block.page } : {}),
    };
  });
}

/** Apply an interactive VisualBlockEditor commit, always updating alt (even when cleared). */
export function commitVisualBlock(input: {
  list: readonly QuestionBlock[];
  preview: VisualQuestionBlock;
  editIndex: number | null;
  placement: VisualPlacement;
  caption: string;
  alt: string;
  maxBlocks: number;
  /** With placement 'option': the option the figure belongs to (one figure per option). */
  optionId?: string | null;
}): QuestionBlock[] | null {
  const { list, preview, editIndex, placement, caption, alt, maxBlocks } = input;
  const optionId = placement === 'option' ? input.optionId?.trim() || '' : '';
  const { option_id: _dropped, ...unbound } = preview;
  const committed: VisualQuestionBlock = {
    ...unbound,
    placement,
    ...(optionId ? { option_id: optionId } : {}),
    caption: caption.trim(),
    alt: alt.trim(),
  } as VisualQuestionBlock;
  if (
    optionId &&
    list.some((item, idx) => idx !== editIndex && isVisualBlock(item) && item.option_id === optionId)
  ) {
    return null; // that option already has a figure
  }
  if (editIndex !== null && editIndex >= 0 && editIndex < list.length) {
    return list.map((item, idx) => (idx === editIndex ? committed : item));
  }
  if (list.length < maxBlocks) {
    return [...list, committed];
  }
  return null;
}

/** Display options of a ``function_plot`` (``spec.view``), as the editor holds them. */
export type PlotViewOptions = {
  asymptotes: boolean;
  keyPoints: boolean;
  guides: boolean;
  /** ``null`` = automatic window; otherwise the four bounds as typed. */
  window: { x0: string; x1: string; y0: string; y1: string } | null;
};

export const DEFAULT_PLOT_VIEW: PlotViewOptions = {
  asymptotes: true,
  keyPoints: true,
  guides: true,
  window: null,
};

/** Read ``spec.view`` back into editor options; anything unknown falls back to the defaults. */
export function readPlotView(view: unknown): PlotViewOptions {
  if (!view || typeof view !== 'object' || Array.isArray(view)) return { ...DEFAULT_PLOT_VIEW };
  const raw = view as Record<string, unknown>;
  const win = raw.window && typeof raw.window === 'object' ? (raw.window as Record<string, unknown>) : null;
  const bound = (key: string) => (win && typeof win[key] === 'number' ? String(win[key]) : '');
  return {
    asymptotes: raw.asymptotes !== false,
    keyPoints: raw.key_points !== false,
    guides: raw.guides !== false,
    window: win ? { x0: bound('x0'), x1: bound('x1'), y0: bound('y0'), y1: bound('y1') } : null,
  };
}

/**
 * Canonical ``spec.view`` for the build API: ``'auto'`` when every option is the default, else
 * only the non-default keys (the engine drops defaults too, so equal views hash equally).
 * Returns an error message instead when the custom window is not four finite numbers.
 */
export function buildPlotView(
  options: PlotViewOptions,
): { view: 'auto' | Record<string, unknown> } | { error: string } {
  const view: Record<string, unknown> = {};
  if (!options.asymptotes) view.asymptotes = false;
  if (!options.keyPoints) view.key_points = false;
  else if (!options.guides) view.guides = false;
  const win = options.window;
  if (win) {
    const texts = [win.x0, win.x1, win.y0, win.y1].map(v => v.trim().replace(',', '.'));
    const nums = texts.map(Number);
    if (texts.some(v => !v) || nums.some(n => !Number.isFinite(n))) {
      return { error: 'Khung nhìn cần đủ 4 số x min, x max, y min, y max.' };
    }
    const [x0, x1, y0, y1] = nums;
    if (x1 - x0 < 1 || y1 - y0 < 1) {
      return { error: 'Khung nhìn cần x min < x max và y min < y max (mỗi chiều rộng tối thiểu 1).' };
    }
    view.window = { x0, x1, y0, y1 };
  }
  return { view: Object.keys(view).length ? view : 'auto' };
}

/** One column of a teacher-declared variation / sign table (all values as typed). */
export type ManualTableColumn = {
  x: string;
  /** '' = f' defined and nonzero, '0' = f'(x) = 0, 'd' = undefined (||). Ends are always ''. */
  mark: '' | '0' | 'd';
  /** f(x); for a 'd' column the left and right one-sided values. */
  y: string;
  yLeft: string;
  yRight: string;
};

export type ManualTableDraft = {
  columns: ManualTableColumn[];
  /** Sign of f' on each interval between two columns (columns.length - 1 entries). */
  signs: Array<'+' | '-'>;
};

export const DEFAULT_MANUAL_TABLE: ManualTableDraft = {
  columns: [
    { x: '-inf', mark: '', y: '-inf', yLeft: '', yRight: '' },
    { x: '-1', mark: '0', y: '3', yLeft: '', yRight: '' },
    { x: '1', mark: '0', y: '-1', yLeft: '', yRight: '' },
    { x: '+inf', mark: '', y: '+inf', yLeft: '', yRight: '' },
  ],
  signs: ['+', '-', '+'],
};

/** Grow or shrink the table to ``count`` columns (2–9), keeping the last column last. */
export function resizeManualTable(draft: ManualTableDraft, count: number): ManualTableDraft {
  const n = Math.min(9, Math.max(2, Math.round(count)));
  const columns = draft.columns.slice();
  const signs = draft.signs.slice();
  while (columns.length < n) {
    const last = columns.pop()!;
    columns.push({ x: '', mark: '0', y: '', yLeft: '', yRight: '' }, last);
    signs.push(signs[signs.length - 1] === '+' ? '-' : '+');
  }
  while (columns.length > n) {
    columns.splice(columns.length - 2, 1);
    signs.pop();
  }
  columns[0] = { ...columns[0], mark: '' };
  columns[columns.length - 1] = { ...columns[columns.length - 1], mark: '' };
  return { columns, signs };
}

/** Normalise one typed value: −/∞ spellings, decimal comma; the server re-checks everything. */
function manualValue(raw: string): string {
  const t = raw.trim().replace(/−/g, '-').replace(/\s+/g, '');
  if (t === '∞' || t === '+∞' || t === 'inf' || t === '+inf' || t === '+oo') return '+inf';
  if (t === '-∞' || t === '-inf' || t === '-oo') return '-inf';
  return t.replace(',', '.');
}

/** ``spec.manual`` for the build API, or the first missing cell as an error message. */
export function buildManualTableSpec(
  draft: ManualTableDraft,
  options: { signOnly: boolean },
): { manual: Record<string, unknown> } | { error: string } {
  const { columns, signs } = draft;
  const xs = columns.map(c => manualValue(c.x));
  const missingX = xs.findIndex(x => !x);
  if (missingX >= 0) return { error: `Cột ${missingX + 1}: chưa nhập giá trị x.` };
  const manual: Record<string, unknown> = {
    xs,
    signs: signs.slice(0, columns.length - 1),
    marks: columns.map((c, i) => (i === 0 || i === columns.length - 1 ? '' : c.mark)),
  };
  if (!options.signOnly) {
    const ys: unknown[] = [];
    for (let i = 0; i < columns.length; i += 1) {
      const c = columns[i];
      if (manual.marks && (manual.marks as string[])[i] === 'd') {
        const left = manualValue(c.yLeft);
        const right = manualValue(c.yRight);
        if (!left || !right) return { error: `Cột ${i + 1} (||): cần đủ giới hạn bên trái và bên phải.` };
        ys.push({ left, right });
      } else {
        const y = manualValue(c.y);
        if (!y) return { error: `Cột ${i + 1}: chưa nhập giá trị của hàm số.` };
        ys.push(y);
      }
    }
    manual.ys = ys;
  }
  return { manual };
}

/** Editor state back from a stored ``spec.manual``; null when the spec is not a manual table. */
export function readManualTable(spec: unknown): ManualTableDraft | null {
  if (!spec || typeof spec !== 'object') return null;
  const manual = (spec as Record<string, unknown>).manual;
  if (!manual || typeof manual !== 'object') return null;
  const m = manual as Record<string, unknown>;
  if (!Array.isArray(m.xs) || !Array.isArray(m.signs) || !Array.isArray(m.marks)) return null;
  const ys = Array.isArray(m.ys) ? m.ys : [];
  const columns: ManualTableColumn[] = m.xs.map((x, i) => {
    const mark = m.marks && (m.marks as unknown[])[i];
    const y = ys[i];
    const jump = y && typeof y === 'object' ? (y as Record<string, unknown>) : null;
    return {
      x: String(x),
      mark: mark === '0' || mark === 'd' ? mark : '',
      y: typeof y === 'string' ? y : '',
      yLeft: jump && typeof jump.left === 'string' ? jump.left : '',
      yRight: jump && typeof jump.right === 'string' ? jump.right : '',
    };
  });
  const signs = m.signs.map(s => (s === '-' ? '-' : '+')) as Array<'+' | '-'>;
  return { columns, signs };
}

/** An answer option a figure can be bound to: its stable id and the label shown for it. */
export type OptionRef = { id: string; label: string };

/** Option refs of a stored choice question (Learning ids; label falls back to A, B, C…). */
export function choiceOptionRefs(options?: ReadonlyArray<{ id: string; label?: string }> | null): OptionRef[] {
  return (options ?? []).map((o, i) => ({ id: o.id, label: o.label?.trim() || String.fromCharCode(65 + i) }));
}

/**
 * Option refs of an AI draft, before Learning gives its options ids: ``answer:<i>`` is the
 * i-th correct answer and ``distractor:<i>`` the i-th distractor (Learning maps them on import).
 */
export function draftOptionRefs(item: {
  type?: string;
  correct_answer?: unknown;
  correct_answers?: unknown;
  distractors?: unknown;
} | null | undefined): OptionRef[] {
  if (!item || (item.type !== 'single_choice' && item.type !== 'multiple_choice')) return [];
  const corrects =
    item.type === 'single_choice'
      ? typeof item.correct_answer === 'string' ? [item.correct_answer] : []
      : Array.isArray(item.correct_answers) ? item.correct_answers : [];
  const distractors = Array.isArray(item.distractors) ? item.distractors : [];
  return [
    ...corrects.map((_, i) => ({
      id: `answer:${i}`,
      label: corrects.length > 1 ? `Đáp án đúng ${i + 1}` : 'Đáp án đúng',
    })),
    ...distractors.map((_, i) => ({ id: `distractor:${i}`, label: `Phương án nhiễu ${i + 1}` })),
  ];
}

/**
 * Split blocks into those printed with the stem and the figures of options, in option order.
 * A figure bound to an option the question does not have stays with the stem.
 */
export function splitOptionBlocks(
  blocks: readonly QuestionBlock[] | null | undefined,
  options: readonly OptionRef[] | null | undefined,
): { general: QuestionBlock[]; bound: Array<{ option: OptionRef; block: VisualQuestionBlock }> } {
  const general: QuestionBlock[] = [];
  const bound: Array<{ option: OptionRef; block: VisualQuestionBlock; order: number }> = [];
  const order = new Map((options ?? []).map((o, i) => [o.id, i]));
  for (const block of blocks ?? []) {
    const at = isVisualBlock(block) && block.option_id ? order.get(block.option_id) : undefined;
    if (at === undefined || !isVisualBlock(block)) {
      general.push(block);
    } else {
      bound.push({ option: options![at], block, order: at });
    }
  }
  bound.sort((a, b) => a.order - b.order);
  return { general, bound: bound.map(({ option, block }) => ({ option, block })) };
}

/**
 * Bind engine-made distractor figures to the options that have none yet (in option order),
 * skipping ``exceptId`` (the option of the figure they were made from). Returns the new list
 * and how many were placed; never exceeds ``maxBlocks``.
 */
export function assignVariantFigures(input: {
  list: readonly QuestionBlock[];
  variants: readonly VisualQuestionBlock[];
  options: readonly OptionRef[];
  exceptId?: string | null;
  maxBlocks: number;
}): { list: QuestionBlock[]; placed: number } {
  const taken = new Set(
    input.list.flatMap(b => (isVisualBlock(b) && b.option_id ? [b.option_id] : [])),
  );
  if (input.exceptId) taken.add(input.exceptId);
  const free = input.options.filter(o => !taken.has(o.id));
  const out = [...input.list];
  let placed = 0;
  for (const variant of input.variants) {
    const option = free[placed];
    if (!option || out.length >= input.maxBlocks) break;
    const { option_id: _ignored, ...rest } = variant;
    out.push({ ...rest, placement: 'option', option_id: option.id } as VisualQuestionBlock);
    placed += 1;
  }
  return { list: out, placed };
}

/**
 * An AI-draft option was removed: drop the figure bound to ``<kind>:<index>`` and shift the
 * refs of later options of the same kind down by one, so every figure keeps its option.
 */
export function dropDraftOptionRef(
  blocks: readonly QuestionBlock[],
  kind: 'answer' | 'distractor',
  index: number,
): QuestionBlock[] {
  const out: QuestionBlock[] = [];
  for (const block of blocks) {
    const m = isVisualBlock(block) ? /^(answer|distractor):(\d+)$/.exec(block.option_id ?? '') : null;
    if (!m || m[1] !== kind || Number(m[2]) < index) {
      out.push(block);
    } else if (Number(m[2]) > index) {
      out.push({ ...block, option_id: `${kind}:${Number(m[2]) - 1}` } as QuestionBlock);
    }
  }
  return out;
}
