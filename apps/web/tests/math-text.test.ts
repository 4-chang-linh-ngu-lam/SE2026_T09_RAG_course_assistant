import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import katex from 'katex';
import 'katex/contrib/mhchem';
import { hasMath, KATEX_OPTIONS, prepareMath, splitMathText } from '../src/lib/math-text';

test('splits text and math with the PDF printer delimiters', () => {
  assert.deepEqual(splitMathText('Tính $x^2$ và \\(\\dfrac{1}{2}\\), rồi $$\\int_0^1 x\\,dx$$.'), [
    { kind: 'text', value: 'Tính ' },
    { kind: 'math', value: 'x^2', display: false },
    { kind: 'text', value: ' và ' },
    { kind: 'math', value: '\\dfrac{1}{2}', display: false },
    { kind: 'text', value: ', rồi ' },
    { kind: 'math', value: '\\int_0^1 x\\,dx', display: true },
    { kind: 'text', value: '.' },
  ]);
  assert.deepEqual(splitMathText('\\[a+b\\]'), [{ kind: 'math', value: 'a+b', display: true }]);
});

test('escaped dollar, unclosed and empty delimiters stay plain text', () => {
  assert.deepEqual(splitMathText('Giá 5\\$ một quyển'), [{ kind: 'text', value: 'Giá 5$ một quyển' }]);
  assert.deepEqual(splitMathText('Thiếu đóng $x + 1'), [{ kind: 'text', value: 'Thiếu đóng $x + 1' }]);
  assert.equal(hasMath('Không có công thức, 25°C.'), false);
  assert.equal(hasMath(null), false);
  assert.equal(hasMath('$\\ce{H2O}$'), true);
});

test('Vietnamese decimal comma gets no space, like icomma in the PDF', () => {
  assert.equal(prepareMath('n=\\dfrac{5,85}{58,5}').source, 'n=\\dfrac{5{,}85}{58{,}5}');
  assert.equal(prepareMath('(x, y)').source, '(x, y)');
  assert.equal(prepareMath('\\begin{align*}a&=b\\end{align*}').display, true);
  assert.equal(prepareMath('\\begin{cases}x=1\\\\y=2\\end{cases}').display, false);
});

test('KaTeX renders every allowlisted command and environment the printer accepts', () => {
  const allow = JSON.parse(
    readFileSync(new URL('../../../services/learning/app/modules/exam_export/latex_allowlist.json', import.meta.url), 'utf8'),
  ) as { math_commands: string[]; math_environments: string[] };
  const unknown = allow.math_commands.filter(cmd => {
    if (!/^[A-Za-z]+$/.test(cmd) || cmd === 'begin' || cmd === 'end') return false;
    try {
      katex.renderToString(`\\${cmd}{x}{y}`, { ...KATEX_OPTIONS, throwOnError: true });
      return false;
    } catch (error) {
      return /Undefined control sequence/.test(String(error));
    }
  });
  assert.deepEqual(unknown, []);
  for (const env of allow.math_environments) {
    const body = env.includes('array') ? `\\begin{${env}}{c}x\\end{${env}}` : `\\begin{${env}}x\\end{${env}}`;
    const prepared = prepareMath(body);
    assert.doesNotThrow(() => katex.renderToString(prepared.source, { ...KATEX_OPTIONS, throwOnError: true, displayMode: prepared.display }), env);
  }
});

test('typical AI items render without KaTeX errors and untrusted commands stay inert', () => {
  for (const expr of [
    '\\ce{2KClO3 ->[\\mathrm{MnO_2},\\ t^\\circ] 2KCl + 3O2 ^}',
    '\\begin{array}{c|ccc} x & -\\infty & 1 & +\\infty \\\\ \\hline y & \\searrow & -2 & \\nearrow \\end{array}',
    '\\overset{t^\\circ}{\\longrightarrow}\\ \\widehat{ABC}=60^\\circ,\\ \\overrightarrow{AB}\\cdot\\overrightarrow{AC}',
  ]) {
    assert.equal(katex.renderToString(expr, KATEX_OPTIONS).includes('katex-error'), false, expr);
  }
  const html = katex.renderToString('\\href{javascript:alert(1)}{x}\\includegraphics{a.png}', KATEX_OPTIONS);
  assert.equal(/<a\s|href=|<img/i.test(html), false);
});
