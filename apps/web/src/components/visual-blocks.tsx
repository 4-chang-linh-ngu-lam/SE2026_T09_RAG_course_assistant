'use client';

import { useId, type CSSProperties } from 'react';
import type {
  ChemStructureBlock,
  FunctionPlotBlock,
  VariationTableBlock,
  VariationTablePos,
  VisualQuestionBlock,
} from '@/lib/domain';
import {
  asymptoteLineCoords,
  computeBondSegments,
  formatAtomLabel,
  plotProject,
} from '@/lib/visual-geometry';
import { MathText } from './math-text';

function wrapMath(raw: string): string {
  const trimmed = raw.trim();
  if (!trimmed) return '';
  return trimmed.includes('$') ? trimmed : `$${trimmed}$`;
}

function posToJustify(pos: VariationTablePos): CSSProperties['alignSelf'] {
  if (pos === 'top') return 'flex-start';
  if (pos === 'bottom') return 'flex-end';
  return 'center';
}

function VisualFallbackNote({ block }: { block: VisualQuestionBlock }) {
  const fallback = block.alt.trim() || block.caption.trim() || 'Hình minh họa';
  return (
    <aside className="question-block question-note" data-visual-kind={block.kind}>
      {block.caption ? <MathText as="p" text={block.caption} /> : <p>{fallback}</p>}
    </aside>
  );
}

/** Bảng biến thiên (variation table) rendered from validated `block.computed`. */
export function VariationTableVisual({ block }: { block: VariationTableBlock }) {
  const arrowId = useId();
  const { xs, d_marks: dMarks, signs, arrows, ys } = block.computed;
  const signOnly = block.computed.rows?.[0] === 'sign';
  const fn = block.computed.fn ?? 'y';
  const derivLabel = fn === 'y' ? "$y'$" : `$${fn}'(x)$`;
  const funcLabel = fn === 'y' ? '$y$' : `$${fn}(x)$`;

  if (
    xs.length < 2 ||
    dMarks.length !== xs.length ||
    ys.length !== (signOnly ? 0 : xs.length) ||
    signs.length !== xs.length - 1 ||
    arrows.length !== xs.length - 1
  ) {
    return <VisualFallbackNote block={block} />;
  }

  const colCount = 2 * xs.length - 1;
  const colTemplate = [
    '3.25rem',
    ...Array.from({ length: colCount }, (_, idx) =>
      idx % 2 === 0 ? 'minmax(2.4rem, auto)' : 'minmax(3.4rem, 1fr)',
    ),
  ].join(' ');

  return (
    <figure
      className="question-block question-variation-table"
      aria-label={block.alt || undefined}
      style={{ margin: '0.75rem 0' }}
    >
      <div
        className="question-table-scroll"
        style={{ overflowX: 'auto', WebkitOverflowScrolling: 'touch' }}
      >
        <div
          role="table"
          aria-label={block.alt || (signOnly ? 'Bảng xét dấu' : 'Bảng biến thiên')}
          style={{
            display: 'grid',
            gridTemplateColumns: colTemplate,
            border: '1px solid #cbd5e1',
            borderRadius: '0.375rem',
            backgroundColor: '#ffffff',
            color: '#0f172a',
            minWidth: `${Math.max(18, xs.length * 4.5)}rem`,
            fontSize: '0.92rem',
          }}
        >
          {/* Row 1: x */}
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              padding: '0.45rem 0.35rem',
              borderRight: '1px solid #cbd5e1',
              borderBottom: '1px solid #cbd5e1',
              fontWeight: 600,
              backgroundColor: '#f8fafc',
            }}
          >
            <MathText text="$x$" />
          </div>
          {Array.from({ length: colCount }, (_, colIdx) => {
            const isNode = colIdx % 2 === 0;
            const nodeIdx = colIdx / 2;
            return (
              <div
                key={`x-${colIdx}`}
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  padding: '0.45rem 0.35rem',
                  borderBottom: '1px solid #cbd5e1',
                }}
              >
                {isNode ? <MathText text={wrapMath(xs[nodeIdx].tex)} /> : null}
              </div>
            );
          })}

          {/* Row 2: y' / f'(x) */}
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              padding: '0.45rem 0.35rem',
              borderRight: '1px solid #cbd5e1',
              borderBottom: signOnly ? undefined : '1px solid #cbd5e1',
              fontWeight: 600,
              backgroundColor: '#f8fafc',
            }}
          >
            <MathText text={derivLabel} />
          </div>
          {Array.from({ length: colCount }, (_, colIdx) => {
            const isNode = colIdx % 2 === 0;
            const cellStyle: CSSProperties = {
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              position: 'relative',
              minHeight: '2.25rem',
              borderBottom: signOnly ? undefined : '1px solid #cbd5e1',
            };
            if (!isNode) {
              const segIdx = (colIdx - 1) / 2;
              return (
                <div key={`dy-${colIdx}`} style={cellStyle}>
                  <span>{signs[segIdx] === '-' ? '−' : '+'}</span>
                </div>
              );
            }
            const nodeIdx = colIdx / 2;
            const mark = dMarks[nodeIdx];
            return (
              <div key={`dy-${colIdx}`} style={cellStyle}>
                {mark === '0' ? <span>0</span> : null}
                {mark === 'd' ? (
                  <span
                    aria-hidden="true"
                    style={{
                      display: 'inline-block',
                      width: '4px',
                      alignSelf: 'stretch',
                      minHeight: '2.25rem',
                      borderLeft: '1.5px solid #0f172a',
                      borderRight: '1.5px solid #0f172a',
                    }}
                  />
                ) : null}
              </div>
            );
          })}

          {/* Row 3: y / f(x) — absent from a sign table */}
          {signOnly ? null : (<>
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              padding: '0.45rem 0.35rem',
              borderRight: '1px solid #cbd5e1',
              fontWeight: 600,
              backgroundColor: '#f8fafc',
            }}
          >
            <MathText text={funcLabel} />
          </div>
          {Array.from({ length: colCount }, (_, colIdx) => {
            const isNode = colIdx % 2 === 0;
            if (!isNode) {
              const segIdx = (colIdx - 1) / 2;
              const isUp = arrows[segIdx] === 'up';
              const markerId = `${arrowId}-${segIdx}`;
              return (
                <div
                  key={`y-${colIdx}`}
                  style={{
                    display: 'flex',
                    alignItems: 'stretch',
                    justifyContent: 'stretch',
                    minHeight: '5.5rem',
                    padding: '0.4rem 0.15rem',
                  }}
                >
                  <svg
                    viewBox="0 0 100 64"
                    preserveAspectRatio="none"
                    aria-hidden="true"
                    style={{ width: '100%', height: '100%', minHeight: '4.5rem', display: 'block' }}
                  >
                    <defs>
                      <marker
                        id={markerId}
                        viewBox="0 0 10 10"
                        refX="8"
                        refY="5"
                        markerWidth="6"
                        markerHeight="6"
                        orient="auto-start-reverse"
                      >
                        <path d="M 1 1 L 9 5 L 1 9 z" fill="#1e293b" />
                      </marker>
                    </defs>
                    <line
                      x1="6"
                      y1={isUp ? 54 : 10}
                      x2="94"
                      y2={isUp ? 10 : 54}
                      stroke="#1e293b"
                      strokeWidth="1.6"
                      markerEnd={`url(#${markerId})`}
                    />
                  </svg>
                </div>
              );
            }
            const nodeIdx = colIdx / 2;
            const yCell = ys[nodeIdx];
            if (yCell.kind === 'jump') {
              return (
                <div
                  key={`y-${colIdx}`}
                  style={{
                    display: 'flex',
                    alignItems: 'stretch',
                    justifyContent: 'center',
                    gap: '0.25rem',
                    minHeight: '5.5rem',
                    padding: '0.4rem 0.25rem',
                  }}
                >
                  <div style={{ display: 'flex', alignItems: posToJustify(yCell.left.pos) }}>
                    <MathText text={wrapMath(yCell.left.v)} />
                  </div>
                  <span
                    aria-hidden="true"
                    style={{
                      display: 'inline-block',
                      width: '4px',
                      alignSelf: 'stretch',
                      minHeight: '4.7rem',
                      borderLeft: '1.5px solid #0f172a',
                      borderRight: '1.5px solid #0f172a',
                      flexShrink: 0,
                    }}
                  />
                  <div style={{ display: 'flex', alignItems: posToJustify(yCell.right.pos) }}>
                    <MathText text={wrapMath(yCell.right.v)} />
                  </div>
                </div>
              );
            }
            return (
              <div
                key={`y-${colIdx}`}
                style={{
                  display: 'flex',
                  justifyContent: 'center',
                  alignItems: posToJustify(yCell.pos),
                  minHeight: '5.5rem',
                  padding: '0.4rem 0.3rem',
                }}
              >
                <MathText text={wrapMath(yCell.v)} />
              </div>
            );
          })}
          </>)}
        </div>
      </div>
      {block.caption ? <MathText as="figcaption" text={block.caption} /> : null}
    </figure>
  );
}

/** Vietnamese-style Oxy coordinate plot rendered strictly via pure SVG. */
export function FunctionPlotVisual({ block }: { block: FunctionPlotBlock }) {
  const uid = useId();
  const clipId = `${uid}-clip`;
  const axisArrowId = `${uid}-axis-arrow`;
  const { window: win, segments, asymptotes, points, ticks, axis_labels: axisLabels } = block.computed;

  if (segments.length === 0 && asymptotes.length === 0 && points.length === 0) {
    return <VisualFallbackNote block={block} />;
  }

  const svgW = 360;
  const svgH = 270;
  const pad = 28;
  const xAxisVisible = win.y0 <= 0 && 0 <= win.y1;
  const yAxisVisible = win.x0 <= 0 && 0 <= win.x1;
  const originVisible = xAxisVisible && yAxisVisible;
  const [, xAxisY] = plotProject(win.x0, xAxisVisible ? 0 : win.y0, win, svgW, svgH, pad);
  const [yAxisX] = plotProject(yAxisVisible ? 0 : win.x0, win.y0, win, svgW, svgH, pad);

  const formatTick = (n: number): string => (Number.isInteger(n) ? String(n) : String(Number(n.toFixed(2))));

  return (
    <figure className="question-block question-function-plot" style={{ margin: '0.75rem 0' }}>
      <svg
        viewBox={`0 0 ${svgW} ${svgH}`}
        role="img"
        aria-label={block.alt || 'Đồ thị hàm số'}
        style={{
          width: '100%',
          maxWidth: '420px',
          height: 'auto',
          display: 'block',
          backgroundColor: '#ffffff',
          border: '1px solid #e2e8f0',
          borderRadius: '0.375rem',
        }}
      >
        <defs>
          <clipPath id={clipId}>
            <rect x={pad} y={pad} width={svgW - 2 * pad} height={svgH - 2 * pad} />
          </clipPath>
          <marker
            id={axisArrowId}
            viewBox="0 0 10 10"
            refX="8"
            refY="5"
            markerWidth="6"
            markerHeight="6"
            orient="auto"
          >
            <path d="M 1 2 L 9 5 L 1 8 z" fill="#334155" />
          </marker>
        </defs>

        {/* Subtle grid lines along ticks */}
        {ticks.x.map((tx, idx) => {
          const [gx] = plotProject(tx, 0, win, svgW, svgH, pad);
          return (
            <line
              key={`gx-${idx}`}
              x1={gx}
              y1={pad}
              x2={gx}
              y2={svgH - pad}
              stroke="#f1f5f9"
              strokeWidth="1"
            />
          );
        })}
        {ticks.y.map((ty, idx) => {
          const [, gy] = plotProject(0, ty, win, svgW, svgH, pad);
          return (
            <line
              key={`gy-${idx}`}
              x1={pad}
              y1={gy}
              x2={svgW - pad}
              y2={gy}
              stroke="#f1f5f9"
              strokeWidth="1"
            />
          );
        })}

        {/* Ox and Oy axes */}
        {xAxisVisible ? (
          <g>
            <line
              x1={pad - 6}
              y1={xAxisY}
              x2={svgW - pad + 10}
              y2={xAxisY}
              stroke="#334155"
              strokeWidth="1.25"
              markerEnd={`url(#${axisArrowId})`}
            />
            <text
              x={svgW - pad + 12}
              y={xAxisY + 13}
              fontSize="12"
              fontStyle="italic"
              fontFamily="Georgia, serif"
              fill="#0f172a"
            >
              {axisLabels.x}
            </text>
          </g>
        ) : null}

        {yAxisVisible ? (
          <g>
            <line
              x1={yAxisX}
              y1={svgH - pad + 6}
              x2={yAxisX}
              y2={pad - 10}
              stroke="#334155"
              strokeWidth="1.25"
              markerEnd={`url(#${axisArrowId})`}
            />
            <text
              x={yAxisX + 7}
              y={pad - 8}
              fontSize="12"
              fontStyle="italic"
              fontFamily="Georgia, serif"
              fill="#0f172a"
            >
              {axisLabels.y}
            </text>
          </g>
        ) : null}

        {originVisible ? (
          <text
            x={yAxisX - 11}
            y={xAxisY + 13}
            fontSize="11"
            fontStyle="italic"
            fontFamily="Georgia, serif"
            fill="#334155"
          >
            {axisLabels.origin}
          </text>
        ) : null}

        {/* Tick marks and labels */}
        {xAxisVisible
          ? ticks.x
              .filter(tx => !(originVisible && Math.abs(tx) < 1e-9))
              .map((tx, idx) => {
                const [px] = plotProject(tx, 0, win, svgW, svgH, pad);
                return (
                  <g key={`tx-${idx}`}>
                    <line x1={px} y1={xAxisY - 3} x2={px} y2={xAxisY + 3} stroke="#475569" strokeWidth="1" />
                    <text
                      x={px}
                      y={xAxisY + 14}
                      fontSize="10"
                      textAnchor="middle"
                      fill="#475569"
                    >
                      {formatTick(tx)}
                    </text>
                  </g>
                );
              })
          : null}

        {yAxisVisible
          ? ticks.y
              .filter(ty => !(originVisible && Math.abs(ty) < 1e-9))
              .map((ty, idx) => {
                const [, py] = plotProject(0, ty, win, svgW, svgH, pad);
                return (
                  <g key={`ty-${idx}`}>
                    <line x1={yAxisX - 3} y1={py} x2={yAxisX + 3} y2={py} stroke="#475569" strokeWidth="1" />
                    <text
                      x={yAxisX - 6}
                      y={py + 3}
                      fontSize="10"
                      textAnchor="end"
                      fill="#475569"
                    >
                      {formatTick(ty)}
                    </text>
                  </g>
                );
              })
          : null}

        {/* Clipped curves, asymptotes, projection guides and points */}
        <g clipPath={`url(#${clipId})`}>
          {asymptotes.map((asym, idx) => {
            const coords = asymptoteLineCoords(asym, win);
            if (!coords) return null;
            const [p1x, p1y] = plotProject(coords[0], coords[1], win, svgW, svgH, pad);
            const [p2x, p2y] = plotProject(coords[2], coords[3], win, svgW, svgH, pad);
            return (
              <line
                key={`asym-${idx}`}
                x1={p1x}
                y1={p1y}
                x2={p2x}
                y2={p2y}
                stroke="#64748b"
                strokeWidth="1.25"
                strokeDasharray="5 4"
              />
            );
          })}

          {points.map((pt, idx) => {
            if (!pt.guides) return null;
            const [px, py] = plotProject(pt.x, pt.y, win, svgW, svgH, pad);
            return (
              <g key={`guide-${idx}`} stroke="#94a3b8" strokeWidth="1" strokeDasharray="3 3">
                {xAxisVisible ? <line x1={px} y1={py} x2={px} y2={xAxisY} /> : null}
                {yAxisVisible ? <line x1={px} y1={py} x2={yAxisX} y2={py} /> : null}
              </g>
            );
          })}

          {segments.map((seg, idx) => {
            const pointAttr = seg
              .map(([sx, sy]) => {
                const [px, py] = plotProject(sx, sy, win, svgW, svgH, pad);
                return `${px},${py}`;
              })
              .join(' ');
            return (
              <polyline
                key={`seg-${idx}`}
                fill="none"
                stroke="#1d4ed8"
                strokeWidth="2.2"
                strokeLinecap="round"
                strokeLinejoin="round"
                points={pointAttr}
              />
            );
          })}

          {points.map((pt, idx) => {
            const [px, py] = plotProject(pt.x, pt.y, win, svgW, svgH, pad);
            return (
              <g key={`pt-${idx}`}>
                <circle cx={px} cy={py} r="3.2" fill="#1e293b" />
                {pt.label ? (
                  <text
                    x={px + 6}
                    y={py - 6}
                    fontSize="11"
                    fontWeight="600"
                    fill="#0f172a"
                  >
                    {pt.label}
                  </text>
                ) : null}
              </g>
            );
          })}
        </g>
      </svg>
      {block.caption ? <MathText as="figcaption" text={block.caption} /> : null}
    </figure>
  );
}

/** 2D chemical structural formula rendered strictly from validated `block.computed`. */
export function ChemStructureVisual({ block }: { block: ChemStructureBlock }) {
  const { atoms, bonds, viewBox, style } = block.computed;
  if (atoms.length === 0) {
    return <VisualFallbackNote block={block} />;
  }

  const scale = 44;
  const vbX = viewBox[0] * scale;
  const vbY = -(viewBox[1] + viewBox[3]) * scale;
  const vbW = viewBox[2] * scale;
  const vbH = viewBox[3] * scale;

  const atomById = new Map(atoms.map(atom => [atom.id, atom]));
  const degreeById = new Map<number, number>();
  for (const bond of bonds) {
    degreeById.set(bond.a, (degreeById.get(bond.a) ?? 0) + 1);
    degreeById.set(bond.b, (degreeById.get(bond.b) ?? 0) + 1);
  }

  return (
    <figure className="question-block question-chem-structure" style={{ margin: '0.75rem 0' }}>
      <svg
        viewBox={`${vbX.toFixed(2)} ${vbY.toFixed(2)} ${vbW.toFixed(2)} ${vbH.toFixed(2)}`}
        role="img"
        aria-label={block.alt || 'Công thức cấu tạo hóa học'}
        style={{
          width: '100%',
          maxWidth: '340px',
          maxHeight: '220px',
          height: 'auto',
          display: 'block',
          backgroundColor: '#ffffff',
          border: '1px solid #e2e8f0',
          borderRadius: '0.375rem',
          padding: '0.25rem',
        }}
      >
        {/* Bonds */}
        {bonds.map((bond, bIdx) => {
          const atomA = atomById.get(bond.a);
          const atomB = atomById.get(bond.b);
          if (!atomA || !atomB) return null;
          const segs = computeBondSegments(
            atomA.x,
            atomA.y,
            atomB.x,
            atomB.y,
            bond.order,
            bond.aromatic,
          );
          return (
            <g key={`bond-${bIdx}`}>
              {segs.map((seg, sIdx) => (
                <line
                  key={`b-${bIdx}-s-${sIdx}`}
                  x1={(seg.x1 * scale).toFixed(2)}
                  y1={(-seg.y1 * scale).toFixed(2)}
                  x2={(seg.x2 * scale).toFixed(2)}
                  y2={(-seg.y2 * scale).toFixed(2)}
                  stroke="#0f172a"
                  strokeWidth="1.8"
                  strokeLinecap="round"
                  strokeDasharray={seg.dashed ? '4 3' : undefined}
                />
              ))}
            </g>
          );
        })}

        {/* Atom labels */}
        {atoms.map(atom => {
          const isTerminalOrIsolated = (degreeById.get(atom.id) ?? 0) <= 1;
          const label = formatAtomLabel(atom, style, isTerminalOrIsolated);
          if (!label) return null;
          const cx = atom.x * scale;
          const cy = -atom.y * scale;
          const labelChars =
            label.symbol.length +
            (label.hCount >= 1 ? 1 : 0) +
            (label.hCount > 1 ? 0.7 : 0) +
            label.chargeText.length * 0.7;
          const haloRx = Math.max(9.5, labelChars * 4.5 + 3);
          return (
            <g key={`atom-${atom.id}`}>
              <ellipse cx={cx.toFixed(2)} cy={cy.toFixed(2)} rx={haloRx.toFixed(2)} ry="10" fill="#ffffff" />
              <text
                x={cx.toFixed(2)}
                y={cy.toFixed(2)}
                textAnchor="middle"
                dominantBaseline="central"
                fontSize="12.5"
                fontWeight="600"
                fontFamily="ui-sans-serif, system-ui, sans-serif"
                fill="#0f172a"
              >
                <tspan>{label.symbol}</tspan>
                {label.hCount >= 1 ? <tspan>H</tspan> : null}
                {label.hCount > 1 ? (
                  <tspan dy="3" fontSize="9">
                    {label.hCount}
                  </tspan>
                ) : null}
                {label.chargeText ? (
                  <tspan dy={label.hCount > 1 ? -7 : -4} fontSize="9">
                    {label.chargeText}
                  </tspan>
                ) : null}
              </text>
            </g>
          );
        })}
      </svg>
      {block.caption ? <MathText as="figcaption" text={block.caption} /> : null}
    </figure>
  );
}

/** Dispatches validated Wave 3 visual blocks while leaving image/table/note intact. */
export function VisualBlockRenderer({ block }: { block: VisualQuestionBlock }) {
  if (block.kind === 'variation_table') {
    return <VariationTableVisual block={block} />;
  }
  if (block.kind === 'function_plot') {
    return <FunctionPlotVisual block={block} />;
  }
  return <ChemStructureVisual block={block} />;
}
