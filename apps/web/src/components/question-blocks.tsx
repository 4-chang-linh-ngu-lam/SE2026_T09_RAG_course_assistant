'use client';

import type { QuestionBlock } from '@/lib/domain';
import { splitOptionBlocks, type OptionRef } from '@/lib/question-blocks';
import { isVisualBlock } from '@/lib/visual-geometry';
import { MathText } from './math-text';
import { QuestionFigure } from './question-figure';
import { VisualBlockRenderer } from './visual-blocks';

/**
 * Tables, figures and notes printed with a question, in the same order as the exam PDF.
 * Figures bound to an answer option (`option_id`) follow, each under its option's label, when
 * `options` is given; the label is looked up by id, so it stays right after shuffling.
 */
export function QuestionBlocks({
  blocks,
  options,
}: {
  blocks?: QuestionBlock[] | null;
  options?: readonly OptionRef[] | null;
}) {
  if (!blocks?.length) return null;
  const { general, bound } = splitOptionBlocks(blocks, options);
  return (
    <div className="question-blocks">
      {general.map((block, index) => {
        if (block.kind === 'image') {
          return <QuestionFigure key={index} block={block} />;
        }
        if (block.kind === 'table') {
          return (
            <figure key={index} className="question-block question-table">
              {block.caption && <MathText as="figcaption" text={block.caption} />}
              <div className="question-table-scroll">
                <table>
                  <thead>
                    <tr>
                      {block.headers.map((header, col) => (
                        <th key={col} scope="col"><MathText text={header} /></th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {block.rows.map((row, r) => (
                      <tr key={r}>
                        {row.map((cell, col) => (
                          <td key={col}><MathText text={cell} /></td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </figure>
          );
        }
        if (isVisualBlock(block)) {
          if (block.placement === 'solution') {
            return (
              <div
                key={index}
                className="question-block-solution"
                style={{
                  borderLeft: '3px solid #f59e0b',
                  paddingLeft: '0.6rem',
                  margin: '0.35rem 0',
                }}
              >
                <span className="badge warning" style={{ marginBottom: '0.25rem' }}>
                  Chỉ lời giải giáo viên (ẩn với học sinh)
                </span>
                <VisualBlockRenderer block={block} />
              </div>
            );
          }
          return <VisualBlockRenderer key={index} block={block} />;
        }
        return (
          <aside key={index} className="question-block question-note">
            {block.caption && <strong>{block.caption}</strong>}
            <MathText as="p" text={block.text} />
          </aside>
        );
      })}
      {bound.length > 0 && (
        <div
          className="question-option-figures"
          style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(14rem, 1fr))', gap: '0.75rem' }}
        >
          {bound.map(({ option, block }) => (
            <div key={block.id} className="question-option-figure">
              <strong>
                <MathText text={option.label.length <= 2 ? `${option.label}.` : option.label} />
              </strong>
              <VisualBlockRenderer block={block} />
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
