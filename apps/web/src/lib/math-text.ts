/**
 * Split question text into plain text and LaTeX math, with the same delimiters
 * Learning's exam printer uses (`$$…$$`, `\[…\]`, `\(…\)`, `$…$`; `\$` is a dollar sign).
 *
 * The web renders the math with KaTeX so a teacher reviews what the PDF will print.
 * Text with an unclosed delimiter stays plain: the printer would reject it anyway
 * and the raw characters show the teacher what to fix.
 */

export type MathSegment =
  | { kind: 'text'; value: string }
  | { kind: 'math'; value: string; display: boolean };

const OPENERS: ReadonlyArray<readonly [string, string, boolean]> = [
  ['$$', '$$', true],
  ['\\[', '\\]', true],
  ['\\(', '\\)', false],
];

function isEscaped(text: string, index: number): boolean {
  let slashes = 0;
  for (let i = index - 1; i >= 0 && text[i] === '\\'; i -= 1) slashes += 1;
  return slashes % 2 === 1;
}

function findCloser(text: string, closer: string, from: number): number {
  for (let pos = from; pos < text.length; pos += 1) {
    if (text.startsWith(closer, pos) && !isEscaped(text, pos)) return pos;
  }
  return -1;
}

export function splitMathText(input: string | null | undefined): MathSegment[] {
  const text = (input ?? '').replace(/\r\n?/g, '\n');
  const segments: MathSegment[] = [];
  let buf = '';
  const flush = () => {
    if (buf) segments.push({ kind: 'text', value: buf });
    buf = '';
  };
  let i = 0;
  while (i < text.length) {
    if (text[i] === '\\' && text[i + 1] === '$') {
      buf += '$';
      i += 2;
      continue;
    }
    let matched = false;
    for (const [open, close, display] of OPENERS) {
      if (text.startsWith(open, i) && !isEscaped(text, i)) {
        const end = findCloser(text, close, i + open.length);
        if (end < 0) break;
        flush();
        segments.push({ kind: 'math', value: text.slice(i + open.length, end), display });
        i = end + close.length;
        matched = true;
        break;
      }
    }
    if (matched) continue;
    if (text[i] === '$' && !text.startsWith('$$', i)) {
      const end = findCloser(text, '$', i + 1);
      if (end > i + 1) {
        flush();
        segments.push({ kind: 'math', value: text.slice(i + 1, end), display: false });
        i = end + 1;
        continue;
      }
    }
    buf += text[i];
    i += 1;
  }
  flush();
  return segments.length ? segments : [{ kind: 'text', value: '' }];
}

export function hasMath(input: string | null | undefined): boolean {
  return splitMathText(input).some(segment => segment.kind === 'math');
}

/** Environments KaTeX only accepts in display mode. */
const DISPLAY_ONLY_ENV = /\\begin\s*\{(?:align\*?|aligned|split|gather\*?|equation\*?)\}/;

/**
 * Prepare an expression for KaTeX the way the PDF prints it: a Vietnamese decimal
 * comma between digits (`5,85`) gets no space, like the `icomma` package in the templates.
 */
export function prepareMath(expr: string): { source: string; display: boolean } {
  return {
    source: expr.replace(/(\d),(?=\d)/g, '$1{,}'),
    display: DISPLAY_ONLY_ENV.test(expr) && !/\\begin\s*\{aligned\}/.test(expr),
  };
}

/** KaTeX options: no \href/\url/\includegraphics (trust off), bounded macro expansion. */
export const KATEX_OPTIONS = {
  throwOnError: false,
  trust: false,
  strict: 'ignore',
  output: 'htmlAndMathml',
  maxExpand: 500,
  maxSize: 20,
  errorColor: '#b42318',
} as const;
