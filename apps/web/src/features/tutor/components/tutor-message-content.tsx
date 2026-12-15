'use client';
import React, { type ReactNode } from 'react';
import { MathFormula } from '@/features/document/reader-content';

const VIETNAMESE_DIACRITICS_RE = /[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ]/i;

const INLINE_TOKEN_RE =
  /(\*\*[^*\n]+?\*\*|`[^`\n]+?`|\$(?!\d+(?:[.,]\d+)?\$)([^\s$][^$\n]*?[^\s$]|[^\s$])\$|\\\(([^\n]+?)\\\)|\\frac\{[^{}]+\}\{[^{}]+\}|\\sqrt\{[^{}]+\}|\\mathbb\{[^{}]+\}|\\text\{[^{}]+\}|\\[A-Za-z]+|\([A-Za-z0-9+\-*/\s]+\)\^\{[^{}]+\}|[A-Za-z0-9)\]}]+(?:\^\{[^{}]+\}|_\{[^{}]+\})+)/g;

function renderInlineSegment(segment: string, keyPrefix: string): ReactNode[] {
  const nodes: ReactNode[] = [];
  let last = 0;
  let tokenIdx = 0;
  // Use a fresh RegExp per call so recursive bold rendering never resets the outer cursor.
  const tokenRe = new RegExp(INLINE_TOKEN_RE.source, 'g');

  let match: RegExpExecArray | null;
  while ((match = tokenRe.exec(segment)) !== null) {
    const raw = match[0];
    if (!raw.length) {
      tokenRe.lastIndex += 1;
      continue;
    }
    const start = match.index;
    if (start > last) {
      nodes.push(segment.slice(last, start));
    }

    const key = `${keyPrefix}-${tokenIdx++}`;
    if (raw.startsWith('**') && raw.endsWith('**')) {
      nodes.push(<strong key={key}>{renderInlineSegment(raw.slice(2, -2), `${key}-b`)}</strong>);
    } else if (raw.startsWith('`') && raw.endsWith('`')) {
      nodes.push(
        <code key={key} className="tutor-inline-code">
          {raw.slice(1, -1)}
        </code>,
      );
    } else if (raw.startsWith('$') && raw.endsWith('$')) {
      const inner = match[2] ?? raw.slice(1, -1);
      if (VIETNAMESE_DIACRITICS_RE.test(inner)) {
        nodes.push(raw);
      } else {
        nodes.push(<MathFormula key={key} value={inner} />);
      }
    } else if (raw.startsWith('\\(') && raw.endsWith('\\)')) {
      const inner = match[3] ?? raw.slice(2, -2);
      nodes.push(<MathFormula key={key} value={inner} />);
    } else {
      nodes.push(<MathFormula key={key} value={raw} />);
    }

    last = start + raw.length;
  }

  if (last < segment.length) {
    nodes.push(segment.slice(last));
  }
  return nodes;
}

function renderLinesWithBreaks(lines: string[], keyPrefix: string): ReactNode[] {
  const out: ReactNode[] = [];
  lines.forEach((line, idx) => {
    if (idx > 0) out.push(<br key={`${keyPrefix}-br-${idx}`} />);
    out.push(...renderInlineSegment(line, `${keyPrefix}-l-${idx}`));
  });
  return out;
}

const BULLET_LINE_RE = /^\s*(?:[-*•])\s+(.+)$/;
const ORDERED_LINE_RE = /^\s*(\d+)[.)]\s+(.+)$/;

export function TutorMessageContent({ content }: { content: string }) {
  const normalized = content.replace(/\r\n/g, '\n').trim();
  if (!normalized) return null;

  const blocks = normalized.split(/\n{2,}/);

  return (
    <div className="msg-content-text msg-rich-content">
      {blocks.map((block, blockIdx) => {
        const trimmed = block.trim();
        if (!trimmed) return null;

        if (
          (trimmed.startsWith('$$') && trimmed.endsWith('$$') && trimmed.length > 4) ||
          (trimmed.startsWith('\\[') && trimmed.endsWith('\\]') && trimmed.length > 4)
        ) {
          const inner = trimmed.slice(2, -2).trim();
          return (
            <div key={blockIdx} className="tutor-display-math">
              <MathFormula value={inner} />
            </div>
          );
        }

        const lines = trimmed.split('\n');
        const allBullets = lines.length > 0 && lines.every(l => BULLET_LINE_RE.test(l));
        if (allBullets) {
          return (
            <ul key={blockIdx} className="tutor-msg-list">
              {lines.map((line, i) => {
                const body = line.replace(BULLET_LINE_RE, '$1');
                return <li key={i}>{renderInlineSegment(body, `b-${blockIdx}-${i}`)}</li>;
              })}
            </ul>
          );
        }

        const allOrdered = lines.length > 0 && lines.every(l => ORDERED_LINE_RE.test(l));
        if (allOrdered) {
          return (
            <ol key={blockIdx} className="tutor-msg-list tutor-msg-ordered">
              {lines.map((line, i) => {
                const body = line.replace(ORDERED_LINE_RE, '$2');
                return <li key={i}>{renderInlineSegment(body, `o-${blockIdx}-${i}`)}</li>;
              })}
            </ol>
          );
        }

        return (
          <p key={blockIdx} className="tutor-msg-paragraph">
            {renderLinesWithBreaks(lines, `p-${blockIdx}`)}
          </p>
        );
      })}
    </div>
  );
}
