import type {
  ChemStructureBlock,
  ChemStructureComputed,
  FunctionPlotAsymptote,
  FunctionPlotBlock,
  FunctionPlotComputed,
  VariationTableBlock,
  VariationTableComputed,
  VariationTablePos,
  VariationTableYCell,
  VisualOrigin,
  VisualPlacement,
  VisualQuestionBlock,
} from './domain';

const SPEC_HASH_RE = /^sha256:[0-9a-f]{64}$/;
const SAFE_ID_RE = /^[A-Za-z0-9_.:-]{1,64}$/;

const isRec = (v: unknown): v is Record<string, unknown> =>
  typeof v === 'object' && v !== null && !Array.isArray(v);
const isFiniteNum = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v);
const isStr = (v: unknown): v is string => typeof v === 'string';
const isPos = (v: unknown): v is VariationTablePos => v === 'bottom' || v === 'mid' || v === 'top';

function parseVariationComputed(raw: unknown): VariationTableComputed | null {
  if (!isRec(raw)) return null;
  const { xs, d_marks, signs, arrows, ys } = raw;
  if (!Array.isArray(xs) || xs.length < 2 || xs.length > 9) return null;
  if (!Array.isArray(d_marks) || !Array.isArray(signs) || !Array.isArray(arrows) || !Array.isArray(ys)) return null;
  const n = xs.length;
  const signOnly = Array.isArray(raw.rows) && raw.rows.length === 1 && raw.rows[0] === 'sign';
  const fn = raw.fn === 'f' || raw.fn === 'g' ? raw.fn : 'y';
  if (d_marks.length !== n || ys.length !== (signOnly ? 0 : n) || signs.length !== n - 1 || arrows.length !== n - 1) {
    return null;
  }

  const cleanXs: Array<{ tex: string; exact: string }> = [];
  for (const entry of xs) {
    if (!isRec(entry) || !isStr(entry.tex) || !entry.tex.trim() || !isStr(entry.exact)) return null;
    cleanXs.push({ tex: entry.tex, exact: entry.exact });
  }
  const cleanD: Array<'' | '0' | 'd'> = [];
  for (const dm of d_marks) {
    if (dm !== '' && dm !== '0' && dm !== 'd') return null;
    cleanD.push(dm);
  }
  const cleanSigns: Array<'+' | '-'> = [];
  for (const sgn of signs) {
    if (sgn !== '+' && sgn !== '-') return null;
    cleanSigns.push(sgn);
  }
  const cleanArrows: Array<'up' | 'down'> = [];
  for (const arr of arrows) {
    if (arr !== 'up' && arr !== 'down') return null;
    cleanArrows.push(arr);
  }
  const cleanYs: VariationTableYCell[] = [];
  for (let i = 0; i < ys.length; i += 1) {
    const cell = ys[i];
    if (!isRec(cell)) return null;
    if (cell.kind === 'jump') {
      if (cleanD[i] !== 'd' || !isRec(cell.left) || !isRec(cell.right)) return null;
      if (!isStr(cell.left.v) || !isPos(cell.left.pos) || !isStr(cell.right.v) || !isPos(cell.right.pos)) return null;
      cleanYs.push({
        kind: 'jump',
        left: { v: cell.left.v, pos: cell.left.pos },
        right: { v: cell.right.v, pos: cell.right.pos },
      });
    } else if (cell.kind === 'value' || cell.kind === 'inf') {
      if (cleanD[i] === 'd' || !isStr(cell.v) || !isPos(cell.pos)) return null;
      cleanYs.push({ kind: cell.kind, v: cell.v, pos: cell.pos });
    } else {
      return null;
    }
  }
  return {
    xs: cleanXs,
    d_marks: cleanD,
    signs: cleanSigns,
    arrows: cleanArrows,
    ys: cleanYs,
    ...(fn !== 'y' ? { fn } : {}),
    ...(signOnly ? { rows: ['sign'] as ['sign'] } : {}),
  };
}

function parsePlotComputed(raw: unknown): FunctionPlotComputed | null {
  if (!isRec(raw) || !isRec(raw.window) || !Array.isArray(raw.segments)) return null;
  const { x0, x1, y0, y1 } = raw.window;
  if (!isFiniteNum(x0) || !isFiniteNum(x1) || !isFiniteNum(y0) || !isFiniteNum(y1)) return null;
  if (!(x0 < x1 && y0 < y1) || raw.segments.length > 8) return null;

  const segments: Array<Array<[number, number]>> = [];
  let total = 0;
  for (const seg of raw.segments) {
    if (!Array.isArray(seg) || seg.length < 2) return null;
    const pts: Array<[number, number]> = [];
    for (const pt of seg) {
      if (!Array.isArray(pt) || pt.length !== 2 || !isFiniteNum(pt[0]) || !isFiniteNum(pt[1])) return null;
      pts.push([pt[0], pt[1]]);
      total += 1;
      if (total > 400) return null;
    }
    segments.push(pts);
  }

  const asymptotes: FunctionPlotAsymptote[] = [];
  if (Array.isArray(raw.asymptotes)) {
    for (const asym of raw.asymptotes.slice(0, 4)) {
      if (!isRec(asym)) return null;
      if (asym.type === 'v' && isFiniteNum(asym.x)) asymptotes.push({ type: 'v', x: asym.x });
      else if (asym.type === 'h' && isFiniteNum(asym.y)) asymptotes.push({ type: 'h', y: asym.y });
      else if (asym.type === 'oblique' && isFiniteNum(asym.slope) && isFiniteNum(asym.intercept)) {
        asymptotes.push({ type: 'oblique', slope: asym.slope, intercept: asym.intercept });
      } else {
        return null;
      }
    }
  }

  const points: FunctionPlotComputed['points'] = [];
  if (Array.isArray(raw.points)) {
    for (const pt of raw.points.slice(0, 12)) {
      if (!isRec(pt) || !isFiniteNum(pt.x) || !isFiniteNum(pt.y)) return null;
      points.push({ x: pt.x, y: pt.y, label: isStr(pt.label) ? pt.label : '', guides: Boolean(pt.guides) });
    }
  }

  const rawTicks = isRec(raw.ticks) ? raw.ticks : { x: [], y: [] };
  const ticks = {
    x: Array.isArray(rawTicks.x) ? rawTicks.x.filter(isFiniteNum).slice(0, 15) : [],
    y: Array.isArray(rawTicks.y) ? rawTicks.y.filter(isFiniteNum).slice(0, 15) : [],
  };
  const rawAxis = isRec(raw.axis_labels) ? raw.axis_labels : {};
  const axis_labels = {
    x: isStr(rawAxis.x) && rawAxis.x.trim() ? rawAxis.x : 'x',
    y: isStr(rawAxis.y) && rawAxis.y.trim() ? rawAxis.y : 'y',
    origin: isStr(rawAxis.origin) && rawAxis.origin.trim() ? rawAxis.origin : 'O',
  };

  return { window: { x0, x1, y0, y1 }, segments, asymptotes, points, ticks, axis_labels };
}

function parseChemComputed(raw: unknown): ChemStructureComputed | null {
  if (!isRec(raw) || !Array.isArray(raw.atoms) || !Array.isArray(raw.bonds) || !Array.isArray(raw.viewBox)) return null;
  if (raw.atoms.length < 1 || raw.atoms.length > 40 || raw.bonds.length > 60 || raw.viewBox.length !== 4) return null;
  const vb = raw.viewBox;
  if (!isFiniteNum(vb[0]) || !isFiniteNum(vb[1]) || !isFiniteNum(vb[2]) || !isFiniteNum(vb[3]) || vb[2] <= 0 || vb[3] <= 0) {
    return null;
  }
  const atoms: ChemStructureComputed['atoms'] = [];
  const ids = new Set<number>();
  for (const atom of raw.atoms) {
    if (!isRec(atom) || typeof atom.id !== 'number' || !Number.isInteger(atom.id) || atom.id < 0 || ids.has(atom.id)) {
      return null;
    }
    if (!isStr(atom.el) || !atom.el || !isFiniteNum(atom.x) || !isFiniteNum(atom.y)) return null;
    const charge = typeof atom.charge === 'number' && Number.isInteger(atom.charge) ? atom.charge : 0;
    const h = typeof atom.h === 'number' && Number.isInteger(atom.h) ? atom.h : 0;
    ids.add(atom.id);
    atoms.push({ id: atom.id, el: atom.el, x: atom.x, y: atom.y, charge, h });
  }
  const bonds: ChemStructureComputed['bonds'] = [];
  for (const bond of raw.bonds) {
    if (!isRec(bond) || typeof bond.a !== 'number' || typeof bond.b !== 'number') return null;
    if (!ids.has(bond.a) || !ids.has(bond.b) || bond.a === bond.b) return null;
    const order = bond.order === 2 || bond.order === 3 ? bond.order : 1;
    bonds.push({ a: bond.a, b: bond.b, order, aromatic: Boolean(bond.aromatic) });
  }
  const style = raw.style === 'expanded' || raw.style === 'skeletal' ? raw.style : 'condensed_2d';
  return {
    atoms,
    bonds,
    viewBox: [vb[0], vb[1], vb[2], vb[3]],
    formula: isStr(raw.formula) ? raw.formula : '',
    style,
    name: isStr(raw.name) ? raw.name : '',
  };
}

/** Lenient visual block decoder: returns null for invalid/unsupported blocks instead of throwing. */
export function parseVisualBlockLenient(entry: unknown): VisualQuestionBlock | null {
  if (!isRec(entry)) return null;
  if (entry.schema_version !== 1) return null;
  const id = isStr(entry.id) ? entry.id.trim() : '';
  const specHash = isStr(entry.spec_hash) ? entry.spec_hash.trim() : '';
  if (!SAFE_ID_RE.test(id) || !SPEC_HASH_RE.test(specHash)) return null;
  const origin: VisualOrigin =
    entry.origin === 'teacher' || entry.origin === 'teacher_manual' ? entry.origin : 'ai_spec';
  const placement: VisualPlacement =
    entry.placement === 'option' || entry.placement === 'solution' ? entry.placement : 'stem';
  const optionId =
    placement === 'option' && isStr(entry.option_id) && SAFE_ID_RE.test(entry.option_id.trim())
      ? entry.option_id.trim()
      : '';
  const caption = isStr(entry.caption) ? entry.caption : '';
  const alt = isStr(entry.alt) ? entry.alt : '';
  const spec = isRec(entry.spec) ? { ...entry.spec } : undefined;
  const engine =
    isRec(entry.engine) && isStr(entry.engine.name) && isStr(entry.engine.version)
      ? { name: entry.engine.name, version: entry.engine.version }
      : undefined;

  if (entry.kind === 'variation_table') {
    const computed = parseVariationComputed(entry.computed);
    if (!computed) return null;
    return {
      id,
      kind: 'variation_table',
      schema_version: 1,
      origin,
      placement,
      ...(optionId ? { option_id: optionId } : {}),
      computed,
      spec_hash: specHash,
      caption,
      alt,
      ...(spec ? { spec } : {}),
      ...(engine ? { engine } : {}),
    } satisfies VariationTableBlock;
  }
  if (entry.kind === 'function_plot') {
    const computed = parsePlotComputed(entry.computed);
    if (!computed) return null;
    return {
      id,
      kind: 'function_plot',
      schema_version: 1,
      origin,
      placement,
      ...(optionId ? { option_id: optionId } : {}),
      computed,
      spec_hash: specHash,
      caption,
      alt,
      ...(spec ? { spec } : {}),
      ...(engine ? { engine } : {}),
    } satisfies FunctionPlotBlock;
  }
  if (entry.kind === 'chem_structure') {
    const computed = parseChemComputed(entry.computed);
    if (!computed) return null;
    return {
      id,
      kind: 'chem_structure',
      schema_version: 1,
      origin,
      placement,
      ...(optionId ? { option_id: optionId } : {}),
      computed,
      spec_hash: specHash,
      caption,
      alt,
      ...(spec ? { spec } : {}),
      ...(engine ? { engine } : {}),
    } satisfies ChemStructureBlock;
  }
  return null;
}

export function isVisualBlock(block: { kind: string }): block is VisualQuestionBlock {
  return block.kind === 'variation_table' || block.kind === 'function_plot' || block.kind === 'chem_structure';
}

export function plotProject(
  x: number,
  y: number,
  win: FunctionPlotComputed['window'],
  svgW: number,
  svgH: number,
  pad = 28,
): [number, number] {
  const innerW = Math.max(svgW - 2 * pad, 1);
  const innerH = Math.max(svgH - 2 * pad, 1);
  const px = pad + ((x - win.x0) / (win.x1 - win.x0)) * innerW;
  const py = pad + ((win.y1 - y) / (win.y1 - win.y0)) * innerH;
  return [Number(px.toFixed(2)), Number(py.toFixed(2))];
}

/** Clip an asymptote line segment strictly inside the plot window. */
export function asymptoteLineCoords(
  asym: FunctionPlotAsymptote,
  win: FunctionPlotComputed['window'],
): [number, number, number, number] | null {
  if (asym.type === 'v') {
    if (asym.x < win.x0 || asym.x > win.x1) return null;
    return [asym.x, win.y0, asym.x, win.y1];
  }
  if (asym.type === 'h') {
    if (asym.y < win.y0 || asym.y > win.y1) return null;
    return [win.x0, asym.y, win.x1, asym.y];
  }
  const { slope, intercept } = asym;
  const candidates: Array<[number, number]> = [];
  const yAtX0 = slope * win.x0 + intercept;
  if (yAtX0 >= win.y0 && yAtX0 <= win.y1) candidates.push([win.x0, yAtX0]);
  const yAtX1 = slope * win.x1 + intercept;
  if (yAtX1 >= win.y0 && yAtX1 <= win.y1) candidates.push([win.x1, yAtX1]);
  if (Math.abs(slope) > 1e-9) {
    const xAtY0 = (win.y0 - intercept) / slope;
    if (xAtY0 > win.x0 && xAtY0 < win.x1) candidates.push([xAtY0, win.y0]);
    const xAtY1 = (win.y1 - intercept) / slope;
    if (xAtY1 > win.x0 && xAtY1 < win.x1) candidates.push([xAtY1, win.y1]);
  }
  if (candidates.length < 2) return null;
  const first = candidates[0];
  const last = candidates[candidates.length - 1];
  return [first[0], first[1], last[0], last[1]];
}

export type BondSegment = { x1: number; y1: number; x2: number; y2: number; dashed?: boolean };

export function computeBondSegments(
  ax: number,
  ay: number,
  bx: number,
  by: number,
  order: 1 | 2 | 3,
  aromatic: boolean,
  offset = 0.085,
): BondSegment[] {
  const dx = bx - ax;
  const dy = by - ay;
  const len = Math.hypot(dx, dy);
  if (len < 1e-6) return [];
  const nx = -dy / len;
  const ny = dx / len;
  if (order === 1 && !aromatic) {
    return [{ x1: ax, y1: ay, x2: bx, y2: by }];
  }
  if (order === 2) {
    const shift = offset * 0.65;
    return [
      { x1: ax + nx * shift, y1: ay + ny * shift, x2: bx + nx * shift, y2: by + ny * shift },
      {
        x1: ax - nx * shift,
        y1: ay - ny * shift,
        x2: bx - nx * shift,
        y2: by - ny * shift,
        ...(aromatic ? { dashed: true } : {}),
      },
    ];
  }
  if (aromatic) {
    const shift = offset * 0.75;
    return [
      { x1: ax, y1: ay, x2: bx, y2: by },
      { x1: ax + nx * shift, y1: ay + ny * shift, x2: bx + nx * shift, y2: by + ny * shift, dashed: true },
    ];
  }
  return [
    { x1: ax, y1: ay, x2: bx, y2: by },
    { x1: ax + nx * offset, y1: ay + ny * offset, x2: bx + nx * offset, y2: by + ny * offset },
    { x1: ax - nx * offset, y1: ay - ny * offset, x2: bx - nx * offset, y2: by - ny * offset },
  ];
}

export function formatAtomLabel(
  atom: ChemStructureComputed['atoms'][number],
  style: ChemStructureComputed['style'],
  isTerminalOrIsolated: boolean,
): { symbol: string; hCount: number; chargeText: string } | null {
  if (style === 'skeletal' && atom.el === 'C' && atom.charge === 0 && !isTerminalOrIsolated) {
    return null;
  }
  const chargeText =
    atom.charge === 0
      ? ''
      : atom.charge > 0
        ? atom.charge === 1
          ? '+'
          : `${atom.charge}+`
        : atom.charge === -1
          ? '-'
          : `${Math.abs(atom.charge)}-`;
  return { symbol: atom.el, hCount: atom.h, chargeText };
}
