'use client';

import { useEffect, useState } from 'react';
import type {
  QuestionBlock,
  VisualOrigin,
  VisualPlacement,
  VisualQuestionBlock,
} from '@/lib/domain';
import type {
  VisualBlockCatalog,
  VisualCatalogChemCompound,
  VisualCatalogMathClass,
} from '@/lib/exam-studio';
import { adapter } from '@/lib/data';
import {
  assignVariantFigures,
  buildManualTableSpec,
  buildPlotView,
  commitVisualBlock,
  DEFAULT_MANUAL_TABLE,
  DEFAULT_PLOT_VIEW,
  readManualTable,
  readPlotView,
  resizeManualTable,
  type ManualTableDraft,
  type OptionRef,
  type PlotViewOptions,
} from '@/lib/question-blocks';
import { isVisualBlock } from '@/lib/visual-geometry';
import { Dialog, ErrorNotice } from '@/components/ui';
import { ManualTableGrid } from './manual-table-grid';
import { QuestionBlocks } from './question-blocks';

type VisualKind = 'variation_table' | 'function_plot' | 'chem_structure';
type MathClassId = VisualCatalogMathClass['id'];
type ChemStyle = 'condensed_2d' | 'skeletal' | 'expanded';
type TableSource = 'function' | 'manual';
type FnName = 'y' | 'f' | 'g';

const DEFAULT_MATH_CLASSES: readonly VisualCatalogMathClass[] = [
  { id: 'poly3', label: 'Hàm bậc 3', example: 'x^3 - 3*x + 2' },
  { id: 'poly4_even', label: 'Hàm bậc 4 trùng phương', example: 'x^4 - 2*x^2 + 1' },
  { id: 'rat_11', label: 'Hàm phân thức bậc 1/1', example: '(2*x + 1)/(x - 1)' },
  { id: 'rat_21', label: 'Hàm phân thức bậc 2/1', example: '(x^2 + 1)/(x - 1)' },
];

const FALLBACK_CHEM_COMPOUNDS: readonly VisualCatalogChemCompound[] = [
  { dictId: 'chem:lactic_acid', name: 'Axit lactic', formula: 'C3H6O3', smiles: 'CC(O)C(=O)O' },
  { dictId: 'chem:acetic_acid', name: 'Axit axetic', formula: 'C2H4O2', smiles: 'CC(=O)O' },
  { dictId: 'chem:benzene', name: 'Benzen', formula: 'C6H6', smiles: 'c1ccccc1' },
  { dictId: 'chem:aniline', name: 'Anilin', formula: 'C6H7N', smiles: 'Nc1ccccc1' },
  { dictId: 'chem:ethanol', name: 'Ancol etylic', formula: 'C2H6O', smiles: 'CCO' },
];

function filterChemCompounds(
  compounds: readonly VisualCatalogChemCompound[],
  rawQuery: string,
): readonly VisualCatalogChemCompound[] {
  const query = rawQuery.trim().toLocaleLowerCase('vi');
  if (!query) return compounds;
  return compounds.filter(
    c =>
      c.name.toLocaleLowerCase('vi').includes(query) ||
      c.formula.toLowerCase().includes(query) ||
      c.dictId.toLowerCase().includes(query),
  );
}

const KIND_LABELS: Record<QuestionBlock['kind'], string> = {
  variation_table: 'Bảng biến thiên',
  function_plot: 'Đồ thị hàm số',
  chem_structure: 'Công thức cấu tạo Hóa',
  table: 'Bảng số liệu',
  image: 'Hình từ tài liệu',
  note: 'Ghi chú',
};

const PLACEMENT_LABELS: Record<VisualPlacement, string> = {
  stem: 'Hiển thị trong đề bài',
  option: 'Kèm phương án trả lời',
  solution: 'Chỉ lời giải giáo viên (ẩn với HS)',
};

const ORIGIN_LABELS: Record<VisualOrigin, string> = {
  ai_spec: 'AI đề xuất',
  teacher: 'Giáo viên tạo',
  teacher_manual: 'Nhập thủ công',
};

function readInitialSpec(block: VisualQuestionBlock | null): {
  kind: VisualKind;
  placement: VisualPlacement;
  caption: string;
  alt: string;
  mathClass: MathClassId;
  expr: string;
  chemMode: 'dict' | 'smiles';
  dictId: string;
  smiles: string;
  expectedFormula: string;
  chemStyle: ChemStyle;
  plotView: PlotViewOptions;
  tableSource: TableSource;
  signOnly: boolean;
  fnName: FnName;
  manualTable: ManualTableDraft;
  hasOriginalSpec: boolean;
} {
  const defaults = {
    kind: 'variation_table' as VisualKind,
    placement: 'stem' as VisualPlacement,
    caption: '',
    alt: '',
    mathClass: 'poly3' as MathClassId,
    expr: 'x^3 - 3*x + 2',
    chemMode: 'dict' as 'dict' | 'smiles',
    dictId: 'chem:lactic_acid',
    smiles: 'Clc1ccccc1',
    expectedFormula: '',
    chemStyle: 'condensed_2d' as ChemStyle,
    plotView: { ...DEFAULT_PLOT_VIEW },
    tableSource: 'function' as TableSource,
    signOnly: false,
    fnName: 'y' as FnName,
    manualTable: DEFAULT_MANUAL_TABLE,
    hasOriginalSpec: true,
  };
  if (!block) return defaults;
  // An "option" figure keeps that placement only while bound (option_id); else it is a stem figure.
  const placement: VisualPlacement =
    block.placement === 'solution' ? 'solution' : block.placement === 'option' && block.option_id ? 'option' : 'stem';

  const spec = (block.spec && typeof block.spec === 'object' ? block.spec : {}) as Record<
    string,
    unknown
  >;
  if (block.kind === 'chem_structure') {
    const rawDictId = typeof spec.dict_id === 'string' ? spec.dict_id : '';
    const rawSmiles = typeof spec.smiles === 'string' ? spec.smiles : '';
    const rawFormula =
      typeof spec.expected_formula === 'string'
        ? spec.expected_formula
        : block.computed.formula || '';
    const styleRaw = spec.style ?? block.computed.style;
    const chemStyle: ChemStyle =
      styleRaw === 'skeletal' || styleRaw === 'expanded' ? styleRaw : 'condensed_2d';
    return {
      ...defaults,
      kind: 'chem_structure',
      placement,
      caption: block.caption,
      alt: block.alt,
      chemMode: rawDictId || !rawSmiles ? 'dict' : 'smiles',
      dictId: rawDictId || defaults.dictId,
      smiles: rawSmiles || defaults.smiles,
      expectedFormula: rawFormula,
      chemStyle,
      hasOriginalSpec: Boolean(rawDictId || rawSmiles),
    };
  }

  const signOnly = Array.isArray(spec.rows) && spec.rows.length === 1 && spec.rows[0] === 'sign';
  const fnName: FnName = spec.fn === 'f' || spec.fn === 'g' ? spec.fn : 'y';
  const manualTable = block.kind === 'variation_table' ? readManualTable(spec) : null;
  if (manualTable) {
    return {
      ...defaults,
      kind: 'variation_table',
      placement,
      caption: block.caption,
      alt: block.alt,
      tableSource: 'manual',
      signOnly,
      fnName: spec.fn === 'y' || spec.fn === 'g' ? spec.fn : 'f',
      manualTable,
      hasOriginalSpec: true,
    };
  }

  const fnObj =
    spec.function && typeof spec.function === 'object'
      ? (spec.function as Record<string, unknown>)
      : {};
  const clsRaw = fnObj.class;
  const mathClass: MathClassId =
    clsRaw === 'poly4_even' || clsRaw === 'rat_11' || clsRaw === 'rat_21' ? clsRaw : 'poly3';
  const matched = DEFAULT_MATH_CLASSES.find(item => item.id === mathClass);
  const hasMathSpec = typeof fnObj.class === 'string' && typeof fnObj.expr === 'string' && Boolean(fnObj.expr.trim());
  const expr =
    typeof fnObj.expr === 'string' && fnObj.expr.trim()
      ? fnObj.expr
      : (matched?.example ?? defaults.expr);

  return {
    ...defaults,
    kind: block.kind,
    placement,
    caption: block.caption,
    alt: block.alt,
    mathClass,
    expr,
    plotView: block.kind === 'function_plot' ? readPlotView(spec.view) : { ...DEFAULT_PLOT_VIEW },
    signOnly,
    fnName,
    hasOriginalSpec: hasMathSpec,
  };
}

export function VisualBlockEditor({
  classId,
  blocks,
  onChange,
  disabled = false,
  maxBlocks = 10,
  allowRemoveNonVisual = true,
  options,
}: {
  classId: string;
  blocks?: QuestionBlock[] | null;
  onChange(next: QuestionBlock[]): void;
  disabled?: boolean;
  maxBlocks?: number;
  allowRemoveNonVisual?: boolean;
  /** Answer options of the question: figures can then be bound to one of them. */
  options?: readonly OptionRef[] | null;
}) {
  const list = blocks ?? [];
  const optionList = options ?? [];
  const builderPort = adapter.examStudio?.buildVisualBlock;
  const variantsPort = adapter.examStudio?.buildVisualVariants;
  const catalogPort = adapter.examStudio?.getVisualCatalog;

  const [open, setOpen] = useState(false);
  const [editIndex, setEditIndex] = useState<number | null>(null);
  const [kind, setKind] = useState<VisualKind>('variation_table');
  const [placement, setPlacement] = useState<VisualPlacement>('stem');
  const [optionId, setOptionId] = useState('');
  const [caption, setCaption] = useState('');
  const [alt, setAlt] = useState('');
  const [mathClass, setMathClass] = useState<MathClassId>('poly3');
  const [expr, setExpr] = useState('x^3 - 3*x + 2');
  const [chemMode, setChemMode] = useState<'dict' | 'smiles'>('dict');
  const [dictId, setDictId] = useState('chem:lactic_acid');
  const [chemSearch, setChemSearch] = useState('');
  const [smiles, setSmiles] = useState('Clc1ccccc1');
  const [expectedFormula, setExpectedFormula] = useState('');
  const [chemStyle, setChemStyle] = useState<ChemStyle>('condensed_2d');
  const [plotView, setPlotView] = useState<PlotViewOptions>({ ...DEFAULT_PLOT_VIEW });
  const [tableSource, setTableSource] = useState<TableSource>('function');
  const [signOnly, setSignOnly] = useState(false);
  const [fnName, setFnName] = useState<FnName>('y');
  const [manualTable, setManualTable] = useState<ManualTableDraft>(DEFAULT_MANUAL_TABLE);

  const [catalog, setCatalog] = useState<VisualBlockCatalog | null>(null);
  const [catalogLoading, setCatalogLoading] = useState(false);
  const [catalogError, setCatalogError] = useState<string | null>(null);
  const [hasOriginalSpec, setHasOriginalSpec] = useState(true);
  const [building, setBuilding] = useState(false);
  const [buildError, setBuildError] = useState<string | null>(null);
  const [preview, setPreview] = useState<VisualQuestionBlock | null>(null);

  useEffect(() => {
    if (!open || catalog || !catalogPort) return;
    const controller = new AbortController();
    setCatalogLoading(true);
    setCatalogError(null);
    void catalogPort({ classId, signal: controller.signal })
      .then(data => {
        if (!controller.signal.aborted) {
          setCatalog(data);
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) {
          setCatalogError(
            'Không tải được danh mục đầy đủ từ máy chủ — đang dùng 5 chất mẫu; bạn vẫn có thể nhập SMILES tự do.',
          );
        }
      })
      .finally(() => {
        setCatalogLoading(false);
      });
    return () => {
      controller.abort();
      setCatalogLoading(false);
    };
  }, [open, catalog, catalogPort, classId]);

  function openCreateDialog() {
    const init = readInitialSpec(null);
    setEditIndex(null);
    setHasOriginalSpec(true);
    setKind(init.kind);
    setPlacement(init.placement);
    setOptionId(optionList.find(o => !boundOptionIds(null).has(o.id))?.id ?? '');
    setCaption(init.caption);
    setAlt(init.alt);
    setMathClass(init.mathClass);
    setExpr(init.expr);
    setChemMode(init.chemMode);
    setDictId(init.dictId);
    setChemSearch('');
    setSmiles(init.smiles);
    setExpectedFormula(init.expectedFormula);
    setChemStyle(init.chemStyle);
    setPlotView(init.plotView);
    setTableSource(init.tableSource);
    setSignOnly(init.signOnly);
    setFnName(init.fnName);
    setManualTable(init.manualTable);
    setPreview(null);
    setBuildError(null);
    setOpen(true);
  }

  function openEditDialog(index: number, block: VisualQuestionBlock) {
    const init = readInitialSpec(block);
    setEditIndex(index);
    setHasOriginalSpec(init.hasOriginalSpec);
    setKind(init.kind);
    setPlacement(
      init.placement === 'option' && !optionList.some(o => o.id === block.option_id) ? 'stem' : init.placement,
    );
    setOptionId(block.option_id ?? '');
    setCaption(init.caption);
    setAlt(init.alt);
    setMathClass(init.mathClass);
    setExpr(init.expr);
    setChemMode(init.chemMode);
    setDictId(init.dictId);
    setChemSearch('');
    setSmiles(init.smiles);
    setExpectedFormula(init.expectedFormula);
    setChemStyle(init.chemStyle);
    setPlotView(init.plotView);
    setTableSource(init.tableSource);
    setSignOnly(init.signOnly);
    setFnName(init.fnName);
    setManualTable(init.manualTable);
    setPreview(block);
    setBuildError(null);
    setOpen(true);
  }

  function currentSpec(): Record<string, unknown> | { error: string } {
    if (kind === 'chem_structure') {
      return {
        ...(chemMode === 'dict' ? { dict_id: dictId.trim() } : { smiles: smiles.trim() }),
        style: chemStyle,
        ...(expectedFormula.trim() ? { expected_formula: expectedFormula.trim() } : {}),
      };
    }
    if (kind === 'variation_table' && tableSource === 'manual') {
      const built = buildManualTableSpec(manualTable, { signOnly });
      if ('error' in built) return built;
      return { manual: built.manual, fn: fnName, ...(signOnly ? { rows: ['sign'] } : {}) };
    }
    const fn = { class: mathClass, expr: expr.trim() };
    if (kind === 'variation_table') {
      return {
        function: fn,
        ...(signOnly ? { rows: ['sign'] } : {}),
        ...(fnName !== 'y' ? { fn: fnName } : {}),
      };
    }
    if (kind !== 'function_plot') return { function: fn };
    const built = buildPlotView(plotView);
    if ('error' in built) return built;
    return built.view === 'auto' ? { function: fn } : { function: fn, view: built.view };
  }

  async function handleBuildPreview() {
    if (!builderPort || building) return;
    const spec = currentSpec();
    if ('error' in spec && typeof spec.error === 'string') {
      setPreview(null);
      setBuildError(spec.error);
      return;
    }
    setBuilding(true);
    setBuildError(null);
    try {
      const existing =
        editIndex !== null && list[editIndex] && isVisualBlock(list[editIndex])
          ? list[editIndex]
          : null;
      const built = await builderPort({
        classId,
        kind,
        spec,
        placement,
        caption: caption.trim(),
        alt: alt.trim(),
        ...(existing ? { blockId: existing.id } : {}),
      });
      setPreview(built);
    } catch (err) {
      setPreview(null);
      setBuildError(
        err instanceof Error ? err.message : 'Chưa thể tạo hình minh họa từ thông số đã nhập.',
      );
    } finally {
      setBuilding(false);
    }
  }

  /** Option ids that already have a figure, apart from the block being edited. */
  function boundOptionIds(exceptIndex: number | null): Set<string> {
    return new Set(
      list.flatMap((b, i) => (i !== exceptIndex && isVisualBlock(b) && b.option_id ? [b.option_id] : [])),
    );
  }

  function committedList(): QuestionBlock[] | null {
    if (!preview) return null;
    const next = commitVisualBlock({ list, preview, editIndex, placement, caption, alt, maxBlocks, optionId });
    if (!next) {
      setBuildError(
        placement === 'option' && boundOptionIds(editIndex).has(optionId)
          ? 'Phương án này đã có hình. Mỗi phương án chỉ gắn một hình.'
          : 'Câu hỏi đã đủ số hình tối đa.',
      );
    }
    return next;
  }

  function handleCommitBlock() {
    const next = committedList();
    if (!next) return;
    onChange(next);
    setOpen(false);
  }

  /** Insert this figure, then engine-made distractor figures for the options still without one. */
  async function handleCommitWithVariants() {
    const next = committedList();
    if (!next || !variantsPort || kind === 'chem_structure') return;
    const free = optionList.filter(o => o.id !== optionId && !boundOptionIds(editIndex).has(o.id));
    if (free.length === 0) {
      onChange(next);
      setOpen(false);
      return;
    }
    setBuilding(true);
    setBuildError(null);
    try {
      const spec = currentSpec();
      if ('error' in spec) throw new Error(String(spec.error));
      const variants = await variantsPort({ classId, kind, spec, count: Math.min(4, free.length) });
      // Fewer figures than free options is fine: some functions have few distinct transforms.
      const { list: filled } = assignVariantFigures({
        list: next,
        variants: variants.map(v => ({ ...v.block, caption: '', alt: '' })),
        options: optionList,
        exceptId: optionId,
        maxBlocks,
      });
      onChange(filled);
      setOpen(false);
    } catch (err) {
      setBuildError(err instanceof Error ? err.message : 'Chưa thể tạo hình nhiễu cho các phương án.');
    } finally {
      setBuilding(false);
    }
  }

  const mathClasses = catalog?.mathClasses.length ? catalog.mathClasses : DEFAULT_MATH_CLASSES;
  const chemCompounds: readonly VisualCatalogChemCompound[] = catalog?.chemCompounds ?? [];
  const availableChem = chemCompounds.length > 0 ? chemCompounds : FALLBACK_CHEM_COMPOUNDS;
  const filteredChem = filterChemCompounds(availableChem, chemSearch);
  const dictEmpty = kind === 'chem_structure' && chemMode === 'dict' && filteredChem.length === 0;

  return (
    <div className="visual-block-editor" style={{ margin: '0.5rem 0' }}>
      {list.length > 0 && (
        <div
          style={{
            display: 'flex',
            flexDirection: 'column',
            gap: '0.65rem',
            marginBottom: '0.5rem',
          }}
        >
          {list.map((block, idx) => {
            const visual = isVisualBlock(block);
            return (
              <div
                key={visual ? `${block.id}-${idx}` : `blk-${idx}`}
                style={{
                  border: '1px solid #cbd5e1',
                  borderRadius: '0.375rem',
                  padding: '0.6rem',
                  backgroundColor: '#f8fafc',
                }}
              >
                <div
                  style={{
                    display: 'flex',
                    flexWrap: 'wrap',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    gap: '0.4rem',
                    marginBottom: '0.35rem',
                  }}
                >
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.35rem', alignItems: 'center' }}>
                    <span className="badge info">{KIND_LABELS[block.kind]}</span>
                    {visual && (
                      <>
                        <span className={block.placement === 'solution' ? 'badge warning' : 'badge'}>
                          {block.option_id
                            ? `Hình của phương án ${optionList.find(o => o.id === block.option_id)?.label ?? '(đã xóa)'}`
                            : PLACEMENT_LABELS[block.placement]}
                        </span>
                        <span className="badge">{ORIGIN_LABELS[block.origin]}</span>
                      </>
                    )}
                  </div>
                  <div style={{ display: 'flex', gap: '0.35rem' }}>
                    {visual && builderPort && (
                      <button
                        type="button"
                        className="button small"
                        disabled={disabled}
                        onClick={() => openEditDialog(idx, block)}
                      >
                        Sửa hình
                      </button>
                    )}
                    {(visual || allowRemoveNonVisual) && (
                      <button
                        type="button"
                        className="button small"
                        disabled={disabled}
                        onClick={() => onChange(list.filter((_, i) => i !== idx))}
                      >
                        Xóa khối
                      </button>
                    )}
                  </div>
                </div>
                <QuestionBlocks blocks={[block]} />
              </div>
            );
          })}
        </div>
      )}

      {builderPort && !disabled && (
        <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '0.5rem' }}>
          <button
            type="button"
            className="button small"
            disabled={list.length >= maxBlocks}
            onClick={openCreateDialog}
          >
            + Thêm hình minh họa (BBT / Đồ thị / Hóa học)
          </button>
          {list.length >= maxBlocks && (
            <span className="muted">Đã đạt tối đa {maxBlocks} bảng/hình cho mỗi câu.</span>
          )}
        </div>
      )}

      <Dialog
        open={open}
        onClose={() => {
          if (!building) setOpen(false);
        }}
        title={editIndex !== null ? 'Chỉnh sửa hình minh họa' : 'Tạo & chèn hình minh họa chuẩn'}
        busy={building}
        className="as-wide-dialog"
      >
        <div style={{ display: 'flex', flexDirection: 'column', gap: '0.75rem', width: 'min(44rem, 100%)' }}>
          {editIndex !== null && !hasOriginalSpec && (
            <p className="notice warning" style={{ margin: 0 }}>
              Hình này không còn thông số nguồn (spec); nếu bấm Tạo &amp; Xem trước lại, hệ thống sẽ dựng mới theo thông số đang chọn bên dưới.
            </p>
          )}
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.4rem' }} role="tablist" aria-label="Loại hình minh họa">
            {(
              [
                ['variation_table', 'Bảng biến thiên'],
                ['function_plot', 'Đồ thị hàm số'],
                ['chem_structure', 'Công thức cấu tạo Hóa'],
              ] as const
            ).map(([k, label]) => (
              <button
                key={k}
                type="button"
                role="tab"
                aria-selected={kind === k}
                className={kind === k ? 'button small primary' : 'button small'}
                disabled={building || editIndex !== null}
                onClick={() => {
                  setKind(k);
                  setPreview(null);
                  setBuildError(null);
                }}
              >
                {label}
              </button>
            ))}
          </div>

          {kind !== 'chem_structure' ? (
            <>
              {kind === 'variation_table' && (
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(12rem, 1fr))', gap: '0.5rem' }}>
                  <label>
                    Nguồn bảng
                    <select
                      className="input"
                      value={tableSource}
                      disabled={building}
                      onChange={e => {
                        const next = e.target.value === 'manual' ? 'manual' : 'function';
                        setTableSource(next);
                        if (next === 'manual' && fnName === 'y') setFnName('f');
                        setPreview(null);
                        setBuildError(null);
                      }}
                    >
                      <option value="function">Tính từ biểu thức hàm số</option>
                      <option value="manual">Nhập tay (hàm f trừu tượng, giá trị tự đặt)</option>
                    </select>
                  </label>
                  <label>
                    Loại bảng
                    <select
                      className="input"
                      value={signOnly ? 'sign' : 'full'}
                      disabled={building}
                      onChange={e => {
                        setSignOnly(e.target.value === 'sign');
                        setPreview(null);
                      }}
                    >
                      <option value="full">Bảng biến thiên</option>
                      <option value="sign">Chỉ bảng xét dấu đạo hàm</option>
                    </select>
                  </label>
                  <label>
                    Tên hàm trên bảng
                    <select
                      className="input"
                      value={fnName}
                      disabled={building}
                      onChange={e => {
                        const v = e.target.value;
                        setFnName(v === 'f' || v === 'g' ? v : 'y');
                        setPreview(null);
                      }}
                    >
                      <option value="y">y&apos; và y</option>
                      <option value="f">f&apos;(x) và f(x)</option>
                      <option value="g">g&apos;(x) và g(x)</option>
                    </select>
                  </label>
                </div>
              )}

              {kind === 'variation_table' && tableSource === 'manual' ? (
                <ManualTableGrid
                  value={manualTable}
                  signOnly={signOnly}
                  fnName={fnName}
                  disabled={building}
                  onChange={next => {
                    setManualTable(next);
                    setPreview(null);
                  }}
                />
              ) : (
              <>
              <label>
                Dạng hàm số hỗ trợ
                <select
                  className="input"
                  value={mathClass}
                  disabled={building}
                  onChange={e => {
                    const cls = e.target.value as MathClassId;
                    setMathClass(cls);
                    const found = mathClasses.find(item => item.id === cls);
                    if (found) setExpr(found.example);
                    setPreview(null);
                  }}
                >
                  {mathClasses.map(item => (
                    <option key={item.id} value={item.id}>
                      {item.label} ({item.id})
                    </option>
                  ))}
                </select>
              </label>

              <div>
                <span className="muted" style={{ display: 'block', marginBottom: '0.25rem' }}>
                  Chọn nhanh mẫu hàm chuẩn THPT:
                </span>
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.35rem' }}>
                  {mathClasses.map(item => (
                    <button
                      key={`sample-${item.id}`}
                      type="button"
                      className="button small"
                      disabled={building}
                      onClick={() => {
                        setMathClass(item.id);
                        setExpr(item.example);
                        setPreview(null);
                        setBuildError(null);
                      }}
                    >
                      {item.example}
                    </button>
                  ))}
                </div>
              </div>

              <label>
                Biểu thức hàm số y = (dùng * cho nhân, ^ cho lũy thừa)
                <input
                  className="input"
                  value={expr}
                  disabled={building}
                  placeholder="Ví dụ: (x^2 + 1)/(x - 1)"
                  onChange={e => {
                    setExpr(e.target.value);
                    setPreview(null);
                  }}
                />
              </label>
              </>
              )}

              {kind === 'function_plot' && (
                <fieldset style={{ border: '1px solid #e2e8f0', borderRadius: '0.375rem', padding: '0.5rem 0.75rem' }}>
                  <legend className="muted">Hiển thị trên đồ thị</legend>
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.25rem 1rem' }}>
                    <label style={{ display: 'flex', alignItems: 'center', gap: '0.35rem' }}>
                      <input
                        type="checkbox"
                        checked={plotView.asymptotes}
                        disabled={building}
                        onChange={e => {
                          setPlotView({ ...plotView, asymptotes: e.target.checked });
                          setPreview(null);
                        }}
                      />
                      Đường tiệm cận (nét đứt)
                    </label>
                    <label style={{ display: 'flex', alignItems: 'center', gap: '0.35rem' }}>
                      <input
                        type="checkbox"
                        checked={plotView.keyPoints}
                        disabled={building}
                        onChange={e => {
                          setPlotView({ ...plotView, keyPoints: e.target.checked });
                          setPreview(null);
                        }}
                      />
                      Điểm cực trị &amp; giao trục tung
                    </label>
                    <label style={{ display: 'flex', alignItems: 'center', gap: '0.35rem' }}>
                      <input
                        type="checkbox"
                        checked={plotView.keyPoints && plotView.guides}
                        disabled={building || !plotView.keyPoints}
                        onChange={e => {
                          setPlotView({ ...plotView, guides: e.target.checked });
                          setPreview(null);
                        }}
                      />
                      Đường gióng tới hai trục
                    </label>
                    <label style={{ display: 'flex', alignItems: 'center', gap: '0.35rem' }}>
                      <input
                        type="checkbox"
                        checked={plotView.window !== null}
                        disabled={building}
                        onChange={e => {
                          setPlotView({
                            ...plotView,
                            window: e.target.checked ? { x0: '-5', x1: '5', y0: '-5', y1: '5' } : null,
                          });
                          setPreview(null);
                        }}
                      />
                      Tự đặt khung nhìn
                    </label>
                  </div>
                  <p className="muted" style={{ margin: '0.35rem 0 0', fontSize: '0.85em' }}>
                    Bỏ hiện tiệm cận / điểm cực trị khi chính câu hỏi yêu cầu học sinh tìm chúng.
                  </p>
                  {plotView.window && (
                    <div
                      style={{
                        display: 'grid',
                        gridTemplateColumns: 'repeat(auto-fit, minmax(6rem, 1fr))',
                        gap: '0.5rem',
                        marginTop: '0.5rem',
                      }}
                    >
                      {(
                        [
                          ['x0', 'x min'],
                          ['x1', 'x max'],
                          ['y0', 'y min'],
                          ['y1', 'y max'],
                        ] as const
                      ).map(([key, label]) => (
                        <label key={key}>
                          {label}
                          <input
                            className="input"
                            inputMode="decimal"
                            value={plotView.window ? plotView.window[key] : ''}
                            disabled={building}
                            onChange={e => {
                              if (!plotView.window) return;
                              setPlotView({ ...plotView, window: { ...plotView.window, [key]: e.target.value } });
                              setPreview(null);
                            }}
                          />
                        </label>
                      ))}
                    </div>
                  )}
                </fieldset>
              )}
            </>
          ) : (
            <>
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.4rem' }}>
                <button
                  type="button"
                  className={chemMode === 'dict' ? 'button small primary' : 'button small'}
                  disabled={building}
                  onClick={() => {
                    setChemMode('dict');
                    setPreview(null);
                  }}
                >
                  {chemCompounds.length > 0
                    ? `Chọn từ điển Hóa học (${chemCompounds.length} chất)`
                    : 'Chọn từ điển Hóa học THPT'}
                </button>
                <button
                  type="button"
                  className={chemMode === 'smiles' ? 'button small primary' : 'button small'}
                  disabled={building}
                  onClick={() => {
                    setChemMode('smiles');
                    setPreview(null);
                  }}
                >
                  Nhập SMILES tự do
                </button>
              </div>

              {chemMode === 'dict' ? (
                <>
                  {catalogError && (
                    <p className="notice warning" style={{ margin: 0 }}>
                      {catalogError}
                    </p>
                  )}
                  <label>
                    Tìm chất trong từ điển Hóa học THPT
                    <input
                      className="input"
                      value={chemSearch}
                      disabled={building}
                      placeholder="Tìm theo tên hoặc công thức (vd: axit lactic, C6H6, anilin)..."
                      onChange={e => {
                        const nextQuery = e.target.value;
                        setChemSearch(nextQuery);
                        const nextFiltered = filterChemCompounds(availableChem, nextQuery);
                        if (nextFiltered.length > 0 && !nextFiltered.some(c => c.dictId === dictId)) {
                          setDictId(nextFiltered[0].dictId);
                          setPreview(null);
                        }
                      }}
                    />
                  </label>
                  <label>
                    Chất hữu cơ
                    <select
                      className="input"
                      value={filteredChem.length > 0 ? dictId : ''}
                      disabled={building || catalogLoading}
                      onChange={e => {
                        setDictId(e.target.value);
                        setPreview(null);
                      }}
                    >
                      {filteredChem.length > 0 ? (
                        filteredChem.map(c => (
                          <option key={c.dictId} value={c.dictId}>
                            {c.name} ({c.formula}) — {c.smiles}
                          </option>
                        ))
                      ) : (
                        <option value="" disabled>
                          {`Không tìm thấy chất khớp "${chemSearch.trim()}"`}
                        </option>
                      )}
                    </select>
                  </label>
                </>
              ) : (
                <label>
                  Chuỗi SMILES (hỗ trợ mạch nhánh & vòng đơn, không dùng %)
                  <input
                    className="input"
                    value={smiles}
                    disabled={building}
                    placeholder="Ví dụ: Clc1ccccc1 hoặc CC(C)(C)C"
                    onChange={e => {
                      setSmiles(e.target.value);
                      setPreview(null);
                    }}
                  />
                </label>
              )}

              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(12rem, 1fr))', gap: '0.5rem' }}>
                <label>
                  Kiểu hiển thị cấu tạo
                  <select
                    className="input"
                    value={chemStyle}
                    disabled={building}
                    onChange={e => {
                      setChemStyle(e.target.value as ChemStyle);
                      setPreview(null);
                    }}
                  >
                    <option value="condensed_2d">Thu gọn kèm nhóm H (CH₃, OH, NH₂)</option>
                    <option value="skeletal">Công thức khung cacbon (skeletal)</option>
                    <option value="expanded">Đầy đủ nguyên tử</option>
                  </select>
                </label>
                <label>
                  Công thức phân tử kiểm tra chéo (tùy chọn)
                  <input
                    className="input"
                    value={expectedFormula}
                    disabled={building}
                    placeholder="Ví dụ: C6H5Cl hoặc C3H6O3"
                    onChange={e => {
                      setExpectedFormula(e.target.value);
                      setPreview(null);
                    }}
                  />
                </label>
              </div>
            </>
          )}

          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(12rem, 1fr))', gap: '0.5rem' }}>
            <label>
              Vị trí hiển thị & bảo mật với học sinh
              <select
                className="input"
                value={placement}
                disabled={building}
                onChange={e => setPlacement(e.target.value as VisualPlacement)}
              >
                <option value="stem">Trong đề bài (hiện cho cả GV & HS)</option>
                {optionList.length > 0 && <option value="option">Hình của một phương án trả lời</option>}
                <option value="solution">Chỉ lời giải giáo viên (ẩn hoàn toàn với HS)</option>
              </select>
            </label>
            {placement === 'option' && optionList.length > 0 && (
              <label>
                Gắn với phương án
                <select
                  className="input"
                  value={optionId}
                  disabled={building}
                  onChange={e => setOptionId(e.target.value)}
                >
                  <option value="">(chọn phương án)</option>
                  {optionList.map(o => (
                    <option key={o.id} value={o.id} disabled={boundOptionIds(editIndex).has(o.id)}>
                      {o.label}
                      {boundOptionIds(editIndex).has(o.id) ? ' (đã có hình)' : ''}
                    </option>
                  ))}
                </select>
              </label>
            )}
            <label>
              Chú thích dưới hình (tùy chọn)
              <input
                className="input"
                maxLength={300}
                value={caption}
                disabled={building}
                placeholder="Ví dụ: Bảng biến thiên hàm số $y = f(x)$"
                onChange={e => setCaption(e.target.value)}
              />
            </label>
          </div>

          {placement === 'solution' && (
            <p className="notice warning" style={{ margin: 0 }}>
              Hình đặt ở mục Lời giải sẽ chỉ hiển thị cho giáo viên và khi xuất PDF đáp án (bị ẩn hoàn toàn với học sinh).
            </p>
          )}

          <label>
            Mô tả thay thế khi in / đọc màn hình (tránh ghi tên đáp án)
            <input
              className="input"
              maxLength={400}
              value={alt}
              disabled={building}
              placeholder="Để trống để hệ thống tự tạo mô tả an toàn không lộ đáp án"
              onChange={e => setAlt(e.target.value)}
            />
          </label>

          <ErrorNotice message={buildError} />

          <div className="actions" style={{ display: 'flex', flexWrap: 'wrap', gap: '0.5rem' }}>
            <button
              type="button"
              className="button primary"
              disabled={building || dictEmpty}
              onClick={() => void handleBuildPreview()}
            >
              {building ? 'Đang tính toán & vẽ hình…' : 'Tạo & Xem trước hình SVG'}
            </button>
            <button
              type="button"
              className="button"
              disabled={building}
              onClick={() => setOpen(false)}
            >
              Hủy
            </button>
          </div>

          {preview && (
            <section
              style={{
                border: '1px solid #93c5fd',
                borderRadius: '0.375rem',
                padding: '0.75rem',
                backgroundColor: '#eff6ff',
              }}
            >
              <strong style={{ display: 'block', marginBottom: '0.4rem' }}>
                Xem trước thực tế (đã ký spec_hash & kiểm định Engine):
              </strong>
              <QuestionBlocks blocks={[{ ...preview, placement, caption: caption.trim(), alt: alt.trim() }]} />
              <div style={{ marginTop: '0.5rem' }}>
                <button
                  type="button"
                  className="button primary"
                  disabled={
                    building ||
                    (editIndex === null && list.length >= maxBlocks) ||
                    (placement === 'option' && !optionId)
                  }
                  onClick={handleCommitBlock}
                >
                  {editIndex !== null ? 'Cập nhật hình trong câu hỏi' : 'Chèn hình này vào câu hỏi'}
                </button>
                {placement === 'option' &&
                  optionId &&
                  variantsPort &&
                  kind !== 'chem_structure' &&
                  !(kind === 'variation_table' && tableSource === 'manual') &&
                  optionList.some(o => o.id !== optionId && !boundOptionIds(editIndex).has(o.id)) && (
                    <button
                      type="button"
                      className="button"
                      style={{ marginLeft: '0.5rem' }}
                      disabled={building || (editIndex === null && list.length >= maxBlocks)}
                      title="Hệ thống tạo hình của -f(x), f(-x), f(x) ± 2… cho các phương án còn trống"
                      onClick={() => void handleCommitWithVariants()}
                    >
                      Chèn và tạo hình nhiễu cho các phương án còn lại
                    </button>
                  )}
              </div>
            </section>
          )}
        </div>
      </Dialog>
    </div>
  );
}
