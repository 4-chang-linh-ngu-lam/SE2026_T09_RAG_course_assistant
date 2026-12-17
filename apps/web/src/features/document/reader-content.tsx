'use client';
import React, {useEffect,useId,useState,type ReactNode} from 'react';
import {KATEX_OPTIONS,prepareMath,splitMathText} from '@/lib/math-text';
import type {DocumentDiagram} from '@/lib/domain';
type MathProps = React.Attributes & React.HTMLAttributes<MathMLElement> & {xmlns?:string; mathvariant?:string; width?:string};
declare module 'react' { namespace JSX { interface IntrinsicElements {math:MathProps;mi:MathProps;mo:MathProps;mn:MathProps;mrow:MathProps;mfrac:MathProps;msqrt:MathProps;mtext:MathProps;mspace:MathProps;msup:MathProps;msub:MathProps;} } }

// A deliberately small, non-HTML math renderer for the supported source notation.
// All strings remain React text; no arbitrary markup/scripts or expression eval.
export function MathFormula({value}:{value:string}){
 let index=0;
 function group():ReactNode[]{if(value[index]==='{'){index++;const result=parse('}');if(value[index]==='}')index++;return result;}const c=value[index++];return c?[<mi key={`c${index}`}>{c}</mi>]:[];}
 function parse(end?:string):ReactNode[]{const nodes:ReactNode[]=[];while(index<value.length&&value[index]!==end){const start=index;let node:ReactNode;const c=value[index++];
  if(c==='\\'){
   const command=/^[A-Za-z]+/.exec(value.slice(index))?.[0]??'';index+=command.length;
   if(!command&&index<value.length){
    const esc=value[index++];
    if(esc===','||esc===';'||esc===':'||esc===' ')node=<mspace key={start} width="0.2em"/>;
    else if(esc!=='!')node=<mo key={start}>{esc}</mo>;
    if(node!==undefined)nodes.push(node);
    continue;
   }
   if(command==='frac'||command==='tfrac'||command==='dfrac'){const numerator=group();const denominator=group();node=<mfrac key={start}><mrow>{numerator}</mrow><mrow>{denominator}</mrow></mfrac>;}
   else if(command==='sqrt')node=<msqrt key={start}><mrow>{group()}</mrow></msqrt>;
   else if(command==='text'||command==='mathrm'||command==='operatorname')node=<mtext key={start}>{textGroup()}</mtext>;
   else if(command==='mathbb')node=<mi key={start} mathvariant="double-struck">{textGroup()}</mi>;
   else if(command==='left'||command==='right')continue;
   else if(command==='quad'||command==='qquad')node=<mspace key={start} width="1em"/>;
   else {const symbols:Record<string,string>={Delta:'Δ',delta:'δ',alpha:'α',beta:'β',gamma:'γ',pi:'π',theta:'θ',lambda:'λ',mu:'μ',sigma:'σ',omega:'ω',phi:'φ',varphi:'φ',epsilon:'ε',varepsilon:'ε',infty:'∞',neq:'≠',leq:'≤',leqslant:'≤',le:'≤',geq:'≥',geqslant:'≥',ge:'≥',approx:'≈',sim:'∼',equiv:'≡',propto:'∝',forall:'∀',exists:'∃',pm:'±',mp:'∓',in:'∈',notin:'∉',subset:'⊂',subseteq:'⊆',cup:'∪',cap:'∩',mathbb:'',cdot:'·',times:'×',div:'÷',partial:'∂',nabla:'∇',sum:'∑',prod:'∏',int:'∫',to:'→',rightarrow:'→',Rightarrow:'⇒',leftarrow:'←',leftrightarrow:'↔',searrow:'↘',nearrow:'↗',ldots:'…',cdots:'⋯',dots:'…',ast:'∗',arctan:'arctan',arcsin:'arcsin',arccos:'arccos',sin:'sin',cos:'cos',tan:'tan',ln:'ln',log:'log',exp:'exp',lim:'lim'};node=<mo key={start}>{symbols[command]??command??'\\'}</mo>;}
  }else if(c==='{' ){node=<mrow key={start}>{parse('}')}</mrow>;if(value[index]==='}')index++;}
  else if(c==='^'||c==='_'){const previous=nodes.pop()??<mrow/>;const script=group();node=c==='^'?<msup key={start}><mrow>{previous}</mrow><mrow>{script}</mrow></msup>:<msub key={start}><mrow>{previous}</mrow><mrow>{script}</mrow></msub>;}
  else if(/\s/.test(c)){continue;}
  else if(/[0-9.]/.test(c)){let n=c;while(index<value.length&&/[0-9.]/.test(value[index]))n+=value[index++];node=<mn key={start}>{n}</mn>;}
  else if(/[A-Za-z]/.test(c))node=<mi key={start}>{c}</mi>;
  else node=<mo key={start}>{c}</mo>;
  nodes.push(node);
 }return nodes;}
 function textGroup(){if(value[index]!=='{')return value[index++]??'';index++;let text='';let depth=1;while(index<value.length&&depth){const c=value[index++];if(c==='{')depth++;else if(c==='}')depth--;if(depth)text+=c;}return text;}
 return <math xmlns="http://www.w3.org/1998/Math/MathML" className="reader-math" aria-label={mathText(value)}><mrow>{parse()}</mrow></math>;
}
export function mathText(value:string):string{return value.replace(/\\left|\\right/g,'').replace(/\\(?:t|d)?frac\{([^{}]*)\}\{([^{}]*)\}/g,'($1)/($2)').replace(/\\Delta/g,'Δ').replace(/\\neq/g,'≠').replace(/\\mathbb\{R\}/g,'ℝ').replace(/\\(?:quad|qquad)/g,' ').replace(/\\[,;: ]/g,' ').replace(/\\!/g,'').replace(/\\(?:text|mathrm|operatorname)\{([^{}]*)\}/g,'$1').replace(/\\searrow/g,'↘').replace(/\\nearrow/g,'↗').replace(/[{}]/g,'');}

export function cleanReaderParagraph(value:string):string{
 return value.replace(/\s+(?:ch\d+|ss\d+(?:\.\d+)*)\s*$/i,'').replace(/^(?:ch\d+|ss\d+(?:\.\d+)*)\s+/i,'');
}

const MATH_TOKEN_RE = /\\(?:frac|tfrac|dfrac)\{(?:[^{}]|\{[^{}]*\})+\}\{(?:[^{}]|\{[^{}]*\})+\}|\\sqrt\{(?:[^{}]|\{[^{}]*\})+\}|\\mathbb\{[^{}]+\}|\\(?:text|mathrm)\{[^{}]+\}|\\[A-Za-z]+|\([A-Za-z0-9+\-*/\s]+\)\^\{(?:[^{}]|\{[^{}]*\})+\}|[A-Za-z0-9]*(?:\^\{(?:[^{}]|\{[^{}]*\})+\}|_\{(?:[^{}]|\{[^{}]*\})+\})+[A-Za-z0-9+\-']*/g;

type Katex = typeof import('katex').default;
let loadedKatex: Katex | null = null;
let loadingKatex: Promise<Katex> | null = null;
const readerKatexCache = new Map<string, string>();

function loadReaderKatex(): Promise<Katex> {
 loadingKatex ??= Promise.all([import('katex'), import('katex/contrib/mhchem')]).then(([mod]) => {
  loadedKatex = mod.default;
  return loadedKatex;
 });
 return loadingKatex;
}

function renderReaderKatex(katex: Katex, expr: string, display: boolean): string {
 const key = `${display ? 'D' : 'I'}${expr}`;
 let html = readerKatexCache.get(key);
 if (html === undefined) {
  const prepared = prepareMath(expr);
  html = katex.renderToString(prepared.source, { ...KATEX_OPTIONS, displayMode: display || prepared.display });
  if (readerKatexCache.size > 2000) readerKatexCache.clear();
  readerKatexCache.set(key, html);
 }
 return html;
}

function ReaderDelimitedMath({ value, display }: { value: string; display: boolean }) {
 const [katex, setKatex] = useState<Katex | null>(loadedKatex);
 useEffect(() => {
  if (katex) return;
  let live = true;
  loadReaderKatex().then(mod => { if (live) setKatex(() => mod); }).catch(() => {});
  return () => { live = false; };
 }, [katex]);
 if (!katex) {
  return <span className={display ? 'math-display reader-math-fallback' : 'math-inline reader-math-fallback'}><MathFormula value={value} /></span>;
 }
 return <span className={display ? 'math-display' : 'math-inline'} dangerouslySetInnerHTML={{ __html: renderReaderKatex(katex, value, display) }} />;
}

function renderBareMathRuns(segment: string, keyPrefix: string): ReactNode[] {
 const parts: ReactNode[] = []; let last = 0; let idx = 0;
 const tokenRe = new RegExp(MATH_TOKEN_RE.source, 'g');
 let match: RegExpExecArray | null;
 while ((match = tokenRe.exec(segment)) !== null) {
  if (match[0].length === 0) { tokenRe.lastIndex += 1; continue; }
  if (match.index > last) parts.push(segment.slice(last, match.index));
  parts.push(<MathFormula key={`${keyPrefix}-b-${idx++}`} value={match[0]} />);
  last = match.index + match[0].length;
 }
 if (last < segment.length) parts.push(segment.slice(last));
 return parts;
}

function renderMathRuns(segment: string, keyPrefix: string): ReactNode[] {
 const segments = splitMathText(segment);
 if (!segments.some(s => s.kind === 'math')) {
  return renderBareMathRuns(segments.map(s => s.value).join(''), keyPrefix);
 }
 const out: ReactNode[] = [];
 segments.forEach((seg, idx) => {
  if (seg.kind === 'math') {
   out.push(<ReaderDelimitedMath key={`${keyPrefix}-k-${idx}`} value={seg.value} display={seg.display} />);
  } else if (seg.value) {
   out.push(...renderBareMathRuns(seg.value, `${keyPrefix}-t-${idx}`));
  }
 });
 return out;
}

function findDelimitedMathSpans(text: string): Array<[number, number]> {
 const spans: Array<[number, number]> = [];
 const isEscapedAt = (idx: number) => {
  let slashes = 0;
  for (let p = idx - 1; p >= 0 && text[p] === '\\'; p -= 1) slashes += 1;
  return slashes % 2 === 1;
 };
 const findClose = (closer: string, from: number) => {
  for (let pos = from; pos < text.length; pos += 1) {
   if (text.startsWith(closer, pos) && !isEscapedAt(pos)) return pos;
  }
  return -1;
 };
 let i = 0;
 while (i < text.length) {
  if (text[i] === '\\' && text[i + 1] === '$') { i += 2; continue; }
  let matched = false;
  for (const [open, close] of [['$$', '$$'], ['\\[', '\\]'], ['\\(', '\\)']] as const) {
   if (text.startsWith(open, i) && !isEscapedAt(i)) {
    const end = findClose(close, i + open.length);
    if (end >= 0) {
     spans.push([i, end + close.length]);
     i = end + close.length;
     matched = true;
    }
    break;
   }
  }
  if (matched) continue;
  if (text[i] === '$' && !text.startsWith('$$', i)) {
   const end = findClose('$', i + 1);
   if (end > i + 1) { spans.push([i, end + 1]); i = end + 1; continue; }
  }
  i += 1;
 }
 return spans;
}

function alignHighlightRange(text: string, start: number, end: number): [number, number] {
 let nextStart = start;
 let nextEnd = end;
 for (const [ms, me] of findDelimitedMathSpans(text)) {
  if (ms < nextEnd && me > nextStart) {
   nextStart = Math.min(nextStart, ms);
   nextEnd = Math.max(nextEnd, me);
  }
 }
 return [nextStart, nextEnd];
}

export function RichReaderText({text,highlight}:{text:string;highlight?:string}){
 const cleaned=cleanReaderParagraph(text);
 const cleanHighlight=highlight?.trim();
 if(cleanHighlight){
  const lowerText=cleaned.toLowerCase();
  const candidates=[cleanHighlight,cleanReaderParagraph(cleanHighlight)];
  for(const needle of candidates){
   if(needle.length<4)continue;
   const at=lowerText.indexOf(needle.toLowerCase());
   if(at>=0){
    const [hlStart, hlEnd] = alignHighlightRange(cleaned, at, at + needle.length);
    const before=cleaned.slice(0,hlStart);
    const hit=cleaned.slice(hlStart,hlEnd);
    const after=cleaned.slice(hlEnd);
    return <>{renderMathRuns(before,'pre')}<mark className="reader-citation-highlight" data-citation-highlight="true">{renderMathRuns(hit,'hit')}</mark>{renderMathRuns(after,'post')}</>;
   }
  }
  const words=cleanHighlight.toLowerCase().split(/\s+/).filter(w=>w.length>=3).slice(0,6);
  if(words.length>=3){
   const hitCount=words.filter(w=>lowerText.includes(w)).length;
   if(hitCount>=Math.ceil(words.length*0.6)){
    return <mark className="reader-citation-highlight" data-citation-highlight="true">{renderMathRuns(cleaned,'fullhit')}</mark>;
   }
  }
 }
 return <>{renderMathRuns(cleaned,'body')}</>;
}

const GFM_SEPARATOR_RE = /^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)*\|?\s*$/;
const DISPLAY_MATH_PARAGRAPH_RE = /^(?:\$\$[\s\S]+\$\$|\\\[[\s\S]+\\\]|\\begin\{[A-Za-z*]+\}[\s\S]+\\end\{[A-Za-z*]+\})$/;

function splitPipeRow(line: string): string[] {
 const trimmed = line.trim();
 const rawCells: string[] = [];
 let buf = '';
 let slashes = 0;
 for (let i = 0; i < trimmed.length; i += 1) {
  const ch = trimmed[i];
  if (ch === '\\') {
   slashes += 1;
   buf += ch;
   continue;
  }
  if (ch === '|' && slashes % 2 === 0) {
   rawCells.push(buf);
   buf = '';
  } else {
   buf += ch;
  }
  slashes = 0;
 }
 rawCells.push(buf);
 if (rawCells.length > 1 && rawCells[0].trim() === '') rawCells.shift();
 if (rawCells.length > 1 && rawCells[rawCells.length - 1].trim() === '') rawCells.pop();
 return rawCells.map(cell => cell.replace(/\\\|/g, '|').trim());
}

export function parseReaderTable(text: string): { headers: string[]; rows: string[][] } | null {
 const lines = (text || '').replace(/\r\n?/g, '\n').split('\n').map(l => l.trim()).filter(Boolean);
 if (lines.length < 3 || !lines[0].includes('|') || !GFM_SEPARATOR_RE.test(lines[1])) {
  return null;
 }
 const headers = splitPipeRow(lines[0]);
 const sepCols = splitPipeRow(lines[1]);
 if (headers.length < 2 || sepCols.length < 2) return null;
 const rows: string[][] = [];
 for (const rowLine of lines.slice(2)) {
  if (!rowLine.includes('|')) return null;
  const cells = splitPipeRow(rowLine);
  const normalized = cells.slice(0, headers.length);
  while (normalized.length < headers.length) normalized.push('');
  rows.push(normalized);
 }
 return rows.length >= 1 ? { headers, rows } : null;
}

export function isDisplayMathParagraph(text: string): boolean {
 const trimmed = (text || '').trim();
 return DISPLAY_MATH_PARAGRAPH_RE.test(trimmed);
}

function normalizeMathComparable(expr: string): string {
 return (expr || '')
  .trim()
  .replace(/^(?:\$\$|\\\[|\\\()|(?:\$\$|\\\]|\\\))$/g, '')
  .replace(/^\$|\$$/g, '')
  .replace(/\s+/g, '');
}

export function filterStandaloneFormulas(formulas: string[] | undefined, paragraphs: string[]): string[] {
 if (!formulas?.length) return [];
 const inParagraphs = new Set<string>();
 for (const paragraph of paragraphs) {
  const trimmed = (paragraph || '').trim();
  if (!trimmed) continue;
  if (isDisplayMathParagraph(trimmed)) {
   inParagraphs.add(normalizeMathComparable(trimmed));
  }
  for (const seg of splitMathText(trimmed)) {
   if (seg.kind === 'math') {
    inParagraphs.add(normalizeMathComparable(seg.value));
   }
  }
 }
 return formulas.filter(f => {
  const key = normalizeMathComparable(f);
  return Boolean(key) && !inParagraphs.has(key);
 });
}

export function ReaderPageBlocks({
 paragraphs,
 highlight,
 paragraphClassName,
}: {
 paragraphs: string[];
 highlight?: string;
 paragraphClassName?: string;
}) {
 return (
  <>
   {paragraphs.map((text, i) => {
    const table = parseReaderTable(text);
    if (table) {
     return (
      <div className="reader-table-wrap" key={i}>
       <table className="reader-table">
        <thead>
         <tr>
          {table.headers.map((cell, ci) => (
           <th key={ci}><RichReaderText text={cell} highlight={highlight} /></th>
          ))}
         </tr>
        </thead>
        <tbody>
         {table.rows.map((row, ri) => (
          <tr key={ri}>
           {row.map((cell, ci) => (
            <td key={ci}><RichReaderText text={cell} highlight={highlight} /></td>
           ))}
          </tr>
         ))}
        </tbody>
       </table>
      </div>
     );
    }
    if (isDisplayMathParagraph(text)) {
     return (
      <div key={i} className="reader-equation-block">
       <RichReaderText text={text} highlight={highlight} />
      </div>
     );
    }
    return (
     <p key={i} className={paragraphClassName}>
      <RichReaderText text={text} highlight={highlight} />
     </p>
    );
   })}
  </>
 );
}
export function ReaderDiagram({diagram}:{diagram:DocumentDiagram}){
 const id=useId();
 if(diagram.kind==='variation')return <figure className="reader-diagram"><figcaption>{diagram.title}</figcaption><div className="reader-variation" role="img" aria-label={`${diagram.title}: ${diagram.xLabels.join(', ')}; ${diagram.directions.map(d=>d==='UP'?'đồng biến':'nghịch biến').join(' rồi ')}; ${diagram.extremumLabel}`}><div>x</div>{diagram.xLabels.map((label,i)=><div key={i}>{label}</div>)}<div>y</div><div className="variation-arrow">{diagram.directions[0]==='UP'?'↗':'↘'}</div><div>{diagram.extremumLabel}</div><div className="variation-arrow">{diagram.directions[1]==='UP'?'↗':'↘'}</div></div></figure>;
 const up=diagram.direction==='UP';const vertexY=up?118:76;
 return <figure className={`reader-diagram ${up?'up':'down'}`}><figcaption>{diagram.title}</figcaption><svg viewBox="0 0 320 210" role="img" aria-labelledby={`${id}-title ${id}-description`}><title id={`${id}-title`}>{diagram.title}</title><desc id={`${id}-description`}>Sơ đồ định tính của parabol. {diagram.vertexLabel}. Trục đối xứng {diagram.axisLabel}. Không theo tỉ lệ.</desc><defs><marker id={`${id}-arrow`} viewBox="0 0 10 10" refX="9" refY="5" markerWidth="5" markerHeight="5" orient="auto-start-reverse"><path d="M0 0 10 5 0 10Z" fill="#64748b"/></marker></defs><path d="M32 168H298 M78 188V20" stroke="#94a3b8" strokeWidth="1.5" markerEnd={`url(#${id}-arrow)`}/><text x="300" y="181">x</text><text x="64" y="19">y</text><text x="64" y="182">O</text><path d={up?'M40 40 Q160 196 280 40':'M40 154 Q160 -2 280 154'} fill="none" stroke={up?'#2563eb':'#c2410c'} strokeWidth="3"/><path d="M160 24V186" stroke="#2563eb" strokeDasharray="4 4"/><circle cx="160" cy={vertexY} r="4" fill={up?'#2563eb':'#c2410c'}/><text x="171" y={vertexY-10} className="diagram-vertex">I</text><text x="165" y="201" className="diagram-axis">{diagram.axisLabel}</text></svg><p>{diagram.vertexLabel}</p><small>Sơ đồ định tính, không theo tỉ lệ.</small></figure>;
}
