import test from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import {renderToStaticMarkup} from 'react-dom/server';
import {
 MathFormula,
 ReaderDiagram,
 ReaderPageBlocks,
 RichReaderText,
 filterStandaloneFormulas,
 parseReaderTable,
} from '../src/features/document/reader-content';
test('reader math renders nested fractions with accessible MathML, never executes source markup',()=>{const markup=renderToStaticMarkup(React.createElement(MathFormula,{value:'I\\left(-\\frac{b}{2a};-\\frac{\\Delta}{4a}\\right)'}));assert.equal((markup.match(/<mfrac>/g)??[]).length,2);assert.ok(markup.includes('<mo>Δ</mo>'));assert.ok(!markup.includes('\\frac'));const untrusted=renderToStaticMarkup(React.createElement(MathFormula,{value:'<script>alert(1)</script>'}));assert.ok(!untrusted.includes('<script>'));assert.ok(untrusted.includes('&lt;'));});
test('qualitative source diagram preserves supplied labels and exposes non-scale semantics',()=>{const markup=renderToStaticMarkup(React.createElement(ReaderDiagram,{diagram:{kind:'parabola',title:'Source case',direction:'DOWN',axisLabel:'x = h',vertexLabel:'I(h;k)'}}));assert.ok(markup.includes('I(h;k)'));assert.ok(markup.includes('x = h'));assert.ok(markup.includes('Không theo tỉ lệ'));assert.ok(!markup.includes('y = x'));});
test('parseReaderTable parses GFM tables including math cells and escaped pipes, rejects plain prose',()=>{
 const b3='| Nhóm | Tần số |\n| --- | --- |\n| \\([a_{1};a_{2})\\) | \\(n_{1}\\) |\n| | n |';
 assert.deepEqual(parseReaderTable(b3),{
  headers:['Nhóm','Tần số'],
  rows:[['\\([a_{1};a_{2})\\)','\\(n_{1}\\)'],['','n']],
 });
 const b4='| Nhóm | Tần số |\n| --- | --- |\n| [160 ; 163) | 6 |\n| | \\(n = 36\\) |';
 assert.deepEqual(parseReaderTable(b4),{
  headers:['Nhóm','Tần số'],
  rows:[['[160 ; 163)','6'],['','\\(n = 36\\)']],
 });
 const escaped='| Cột A | Cột B |\n| --- | --- |\n| x \\| y | z |';
 assert.deepEqual(parseReaderTable(escaped),{headers:['Cột A','Cột B'],rows:[['x | y','z']]});
 assert.equal(parseReaderTable('Xét mẫu số liệu ghép nhóm cho bởi Bảng 3.'),null);
});
test('RichReaderText and ReaderPageBlocks strip math delimiters and render HTML table structure',()=>{
 const inline=renderToStaticMarkup(React.createElement(RichReaderText,{text:'Gọi $a_{1}$ và \\([a_{1};a_{2})\\), giá 5\\$'}));
 assert.ok(inline.includes('<math '));
 assert.ok(!inline.includes('$a_{1}$'));
 assert.ok(!inline.includes('\\('));
 assert.ok(!inline.includes('\\)'));
 assert.ok(inline.includes('5$'));
 const pageHtml=renderToStaticMarkup(React.createElement(ReaderPageBlocks,{
  paragraphs:[
   '| Nhóm | Tần số |\n| --- | --- |\n| \\([a_{1};a_{2})\\) | \\(n_{1}\\) |',
   '$$\nR=a_{6}-a_{1}=15\n$$',
   'Đoạn văn thường',
  ],
  paragraphClassName:'page-paragraph',
 }));
 assert.ok(pageHtml.includes('<table class="reader-table">'));
 assert.ok(pageHtml.includes('<thead><tr><th>Nhóm</th><th>Tần số</th></tr></thead>'));
 assert.ok(pageHtml.includes('<tbody><tr><td>'));
 assert.ok(!pageHtml.includes('\\('));
 assert.ok(pageHtml.includes('<div class="reader-equation-block">'));
 assert.ok(pageHtml.includes('<p class="page-paragraph">Đoạn văn thường</p>'));
});
test('RichReaderText highlight never slices inside math delimiters',()=>{
 const html=renderToStaticMarkup(React.createElement(RichReaderText,{
  text:'Gọi $a_{1}$, $a_{m+1}$ lần lượt là đầu mút trái',
  highlight:'a_{1}',
 }));
 assert.ok(html.includes('data-citation-highlight="true"'));
 assert.ok(!html.includes('$a_{1}$'));
});
test('filterStandaloneFormulas drops duplicated inline equations and retains standalone formulas',()=>{
 assert.deepEqual(
  filterStandaloneFormulas(['R=a_{6}-a_{1}=15','x^2+1'], ['$$\nR=a_{6}-a_{1}=15\n$$', 'Đoạn văn']),
  ['x^2+1'],
 );
});
