'use client';

import 'katex/dist/katex.min.css';
import { Fragment, useEffect, useMemo, useState, type ElementType, type ReactNode } from 'react';
import { KATEX_OPTIONS, prepareMath, splitMathText } from '@/lib/math-text';

type Katex = typeof import('katex').default;

// KaTeX + mhchem load once, and only on pages that actually show math.
let loaded: Katex | null = null;
let loading: Promise<Katex> | null = null;
function loadKatex(): Promise<Katex> {
  loading ??= Promise.all([import('katex'), import('katex/contrib/mhchem')]).then(([mod]) => {
    loaded = mod.default;
    return loaded;
  });
  return loading;
}

const cache = new Map<string, string>();
function renderMath(katex: Katex, expr: string, display: boolean): string {
  const key = `${display ? 'D' : 'I'}${expr}`;
  let html = cache.get(key);
  if (html === undefined) {
    const prepared = prepareMath(expr);
    html = katex.renderToString(prepared.source, { ...KATEX_OPTIONS, displayMode: display || prepared.display });
    if (cache.size > 2000) cache.clear();
    cache.set(key, html);
  }
  return html;
}

type Props = {
  text: string | null | undefined;
  /** Element to render; defaults to an inline span. */
  as?: ElementType;
  className?: string;
  children?: ReactNode;
};

/**
 * Question text with LaTeX math rendered by KaTeX (same delimiters as the PDF printer).
 * Until KaTeX has loaded the math shows as source; plain text never loads KaTeX.
 */
export function MathText({ text, as: Tag = 'span', className, children }: Props) {
  const segments = useMemo(() => splitMathText(text), [text]);
  const needsMath = segments.some(segment => segment.kind === 'math');
  const [katex, setKatex] = useState<Katex | null>(loaded);

  useEffect(() => {
    if (!needsMath || katex) return;
    let live = true;
    loadKatex()
      .then(mod => {
        if (live) setKatex(() => mod);
      })
      .catch(() => {
        /* keep showing the source text */
      });
    return () => {
      live = false;
    };
  }, [needsMath, katex]);

  return (
    <Tag className={className ? `math-text ${className}` : 'math-text'}>
      {segments.map((segment, index) => {
        if (segment.kind === 'text') return <Fragment key={index}>{segment.value}</Fragment>;
        if (!katex) {
          return (
            <span key={index} className="math-source">
              {segment.display ? `$$${segment.value}$$` : `$${segment.value}$`}
            </span>
          );
        }
        return (
          <span
            key={index}
            className={segment.display ? 'math-display' : 'math-inline'}
            // KaTeX output with trust disabled is escaped markup (no links, scripts or images).
            dangerouslySetInnerHTML={{ __html: renderMath(katex, segment.value, segment.display) }}
          />
        );
      })}
      {children}
    </Tag>
  );
}
