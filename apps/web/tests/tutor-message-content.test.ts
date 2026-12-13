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
