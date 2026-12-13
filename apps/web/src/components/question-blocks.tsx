'use client';

import type { QuestionBlock } from '@/lib/domain';
import { MathText } from './math-text';
import { QuestionFigure } from './question-figure';

/** Tables, figures and notes printed with a question, in the same order as the exam PDF. */
export function QuestionBlocks({ blocks }: { blocks?: QuestionBlock[] | null }) {
  if (!blocks?.length) return null;
  return (
    <div className="question-blocks">
      {blocks.map((block, index) => {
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
        return (
          <aside key={index} className="question-block question-note">
            {block.caption && <strong>{block.caption}</strong>}
            <MathText as="p" text={block.text} />
          </aside>
        );
      })}
    </div>
  );
}
