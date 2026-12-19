'use client';
import React, { memo, type ReactNode } from 'react';
import { MathText } from '@/components/math-text';

const VIETNAMESE_DIACRITICS_RE = /[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ]/i;
const CURRENCY_PROSE_RE = /^\d+(?:[.,]\d+)?(?:\s+[A-Za-z]{2,})*$/;

const SUBSCRIPT_MAP: Record<string, string> = {
  '₀': '0', '₁': '1', '₂': '2', '₃': '3', '₄': '4',
  '₅': '5', '₆': '6', '₇': '7', '₈': '8', '₉': '9',
  '₊': '+', '₋': '-', 'ₙ': 'n', 'ᵢ': 'i', 'ₓ': 'x',
};
const SUPERSCRIPT_MAP: Record<string, string> = {
  '⁰': '0', '¹': '1', '²': '2', '³': '3', '⁴': '4',
  '⁵': '5', '⁶': '6', '⁷': '7', '⁸': '8', '⁹': '9',
  '⁺': '+', '⁻': '-', 'ⁿ': 'n',
};

function normalizeUnicodeMath(expr: string): string {
  return expr
    .replace(/[₀₁₂₃₄₅₆₇₈₉₊₋ₙᵢₓ]+/g, m => `_{${Array.from(m, ch => SUBSCRIPT_MAP[ch] ?? ch).join('')}}`)
    .replace(/[⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻ⁿ]+/g, m => `^{${Array.from(m, ch => SUPERSCRIPT_MAP[ch] ?? ch).join('')}}`)
    .replace(/≤/g, '\\le ')
    .replace(/≥/g, '\\ge ')
    .replace(/≠/g, '\\ne ')
    .replace(/∞/g, '\\infty ')
    .replace(/→/g, '\\to ')
    .replace(/⇒/g, '\\Rightarrow ')
    .replace(/±/g, '\\pm ')
    .replace(/∈/g, '\\in ')
    .replace(/∉/g, '\\notin ')
    .replace(/∀/g, '\\forall ')
    .replace(/∃/g, '\\exists ')
    .replace(/×/g, '\\times ')
    .replace(/·/g, '\\cdot ')
    .replace(/\\(?:t)?frac(?=\s*\{)/g, '\\dfrac');
}

const INLINE_TOKEN_PATTERN =
  '(\\*\\*[^*\\n]+?\\*\\*|`[^`\\n]+?`|\\$\\$[^$\\n]+?\\$\\$|\\$(?!\\d+(?:[.,]\\d+)?\\$)[^$\\n]+?\\$|\\\\\\([^\\n]+?\\\\\\)|\\\\(?:frac|tfrac|dfrac)\\{(?:[^{}]|\\{[^{}]*\\})+\\}\\{(?:[^{}]|\\{[^{}]*\\})+\\}|\\\\sqrt\\{(?:[^{}]|\\{[^{}]*\\})+\\}|\\\\mathbb\\{[^{}]+\\}|\\\\(?:text|mathrm)\\{[^{}]+\\}|\\\\[A-Za-z]+|\\([A-Za-z0-9+\\-*/\\s]+\\)\\^\\{(?:[^{}]|\\{[^{}]*\\})+\\}|[A-Za-z0-9)\\]}]+(?:\\^\\{(?:[^{}]|\\{[^{}]*\\})+\\}|_\\{(?:[^{}]|\\{[^{}]*\\})+\\})+|(?:[A-Za-z][\'′]?\\([^\\n()]{1,24}\\)|[A-Za-z0-9)][₀₁₂₃₄₅₆₇₈₉⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻]+)(?:\\s*(?:[<>≤≥≠=±+\\-*/]|->|→)\\s*(?:[A-Za-z][\'′]?\\([^\\n()]{1,24}\\)|[A-Za-z0-9)][₀₁₂₃₄₅₆₇₈₉⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻]*|[+\\-]?∞|[+\\-]?\\d+(?:[.,]\\d+)?))*)';

const MAX_INLINE_DEPTH = 4;

function renderInlineSegment(segment: string, keyPrefix: string, depth = 0): ReactNode[] {
  if (depth >= MAX_INLINE_DEPTH) {
    return [segment];
  }
  const nodes: ReactNode[] = [];
  let last = 0;
  let tokenIdx = 0;
  const tokenRe = new RegExp(INLINE_TOKEN_PATTERN, 'g');

  let match: RegExpExecArray | null;
  while ((match = tokenRe.exec(segment)) !== null) {
    const raw = match[0];
    if (raw.length === 0) {
      tokenRe.lastIndex += 1;
      continue;
    }
    const start = match.index;
    if (start > last) {
      nodes.push(segment.slice(last, start));
    }

    const key = `${keyPrefix}-${tokenIdx++}`;
    if (raw.startsWith('**') && raw.endsWith('**')) {
      nodes.push(<strong key={key}>{renderInlineSegment(raw.slice(2, -2), `${key}-b`, depth + 1)}</strong>);
    } else if (raw.startsWith('`') && raw.endsWith('`')) {
      nodes.push(
        <code key={key} className="tutor-inline-code">
          {raw.slice(1, -1)}
        </code>,
      );
    } else if (raw.startsWith('$$') && raw.endsWith('$$') && raw.length > 4) {
      const inner = normalizeUnicodeMath(raw.slice(2, -2).trim());
      if (!inner || VIETNAMESE_DIACRITICS_RE.test(inner) || CURRENCY_PROSE_RE.test(inner)) {
        nodes.push(raw);
      } else {
        nodes.push(<MathText key={key} text={`$$${inner}$$`} />);
      }
    } else if (raw.startsWith('$') && raw.endsWith('$')) {
      const inner = normalizeUnicodeMath(raw.slice(1, -1).trim());
      if (!inner || VIETNAMESE_DIACRITICS_RE.test(inner) || CURRENCY_PROSE_RE.test(inner)) {
        nodes.push(raw);
      } else {
        nodes.push(<MathText key={key} text={`$${inner}$`} />);
      }
    } else if (raw.startsWith('\\(') && raw.endsWith('\\)')) {
      const inner = normalizeUnicodeMath(raw.slice(2, -2).trim());
      nodes.push(<MathText key={key} text={`$${inner}$`} />);
    } else if (VIETNAMESE_DIACRITICS_RE.test(raw)) {
      nodes.push(raw);
    } else {
      nodes.push(<MathText key={key} text={`$${normalizeUnicodeMath(raw)}$`} />);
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

export const TutorMessageContent = memo(function TutorMessageContent({ content }: { content: string }) {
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
          const inner = normalizeUnicodeMath(trimmed.slice(2, -2).trim());
          return (
            <div key={blockIdx} className="tutor-display-math">
              <MathText text={`$$${inner}$$`} />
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
});
