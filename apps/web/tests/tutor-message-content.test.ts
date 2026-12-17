import assert from 'node:assert/strict';
import test from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { TutorMessageContent } from '../src/features/tutor/components/tutor-message-content';

test('TutorMessageContent renders bold text and inline math without infinite regex recursion', () => {
  const sample = [
    '**Định lý Pythagore**: Trong tam giác vuông, **$a^2 + b^2 = c^2$** và **công thức** `v = s / t`.',
    '',
    '- **Bước 1:** Đặt $x_1 = 2$ và tính \\frac{1}{2}.',
    '- **Bước 2:** Kiểm tra lại kết quả **cuối cùng**.',
  ].join('\n');

  const html = renderToStaticMarkup(React.createElement(TutorMessageContent, { content: sample }));
  assert.ok(html.includes('<strong>Định lý Pythagore</strong>'));
  assert.ok(html.includes('<strong>công thức</strong>'));
  assert.ok(html.includes('<code class="tutor-inline-code">v = s / t</code>'));
  assert.ok(html.includes('<math '));
});

test('TutorMessageContent renders inline $$, spaced $, tfrac, thin spaces, and nested mathrm cleanly', () => {
  const sample = [
    "Từ đó tốc độ biến thiên thỏa mãn $$ N'(t) = -kN(t), t \\ge 0 (1.1.1) $$.",
    '',
    'Nghiệm: $ N_0 \\, e^{-kt} $ và thay vào có $$N_0 e^{-k(t+T)} = \\tfrac{1}{2} N_0 e^{-kt}$$.',
    '',
    'Với nhiệt độ môi trường T_{const} và T_{\\mathrm{const}}, giá $5 hay $giá 5 đồng$ giữ nguyên.',
  ].join('\n');

  const html = renderToStaticMarkup(React.createElement(TutorMessageContent, { content: sample }));
  assert.ok(html.includes('<math '));
  assert.ok(html.includes('<mfrac'));
  assert.ok(html.includes('<mspace'));
  assert.ok(html.includes('<msub'));
  assert.ok(html.includes('<mtext>const</mtext>'));
  assert.ok(!html.includes('tfrac'));
  assert.ok(!html.includes('T_{const}'));
  assert.ok(!html.includes('<mo>,</mo><mi>e</mi>'));
  assert.ok(html.includes('giá $5 hay $giá 5 đồng$ giữ nguyên.'));
  assert.ok(!html.includes("$$ N'(t)"));
});
