'use client';

import type { CSSProperties } from 'react';
import { resizeManualTable, type ManualTableDraft } from '@/lib/question-blocks';

const cell: CSSProperties = { display: 'flex', flexDirection: 'column', gap: '0.25rem', width: '8.5rem', flex: 'none' };
const small: CSSProperties = { padding: '0.2rem 0.35rem', minWidth: 0, width: '100%' };

/**
 * Column-by-column entry of a variation / sign table of an abstract f. Values are typed as
 * the teacher writes them (-inf, +inf, 1/2, 2,5); the server checks that signs, arrows and
 * values agree and says which column is wrong.
 */
export function ManualTableGrid({
  value,
  onChange,
  signOnly,
  fnName,
  disabled = false,
}: {
  value: ManualTableDraft;
  onChange(next: ManualTableDraft): void;
  signOnly: boolean;
  fnName: 'y' | 'f' | 'g';
  disabled?: boolean;
}) {
  const { columns, signs } = value;
  const last = columns.length - 1;
  const deriv = fnName === 'y' ? "y'" : `${fnName}'(x)`;
  const func = fnName === 'y' ? 'y' : `${fnName}(x)`;

  function setColumn(index: number, patch: Partial<ManualTableDraft['columns'][number]>) {
    onChange({ ...value, columns: columns.map((c, i) => (i === index ? { ...c, ...patch } : c)) });
  }

  function setSign(index: number, sign: '+' | '-') {
    onChange({ ...value, signs: signs.map((s, i) => (i === index ? sign : s)) });
  }

  return (
    // minWidth 0: a fieldset otherwise grows to its content and the columns never scroll.
    <fieldset style={{ border: '1px solid #e2e8f0', borderRadius: '0.375rem', padding: '0.5rem 0.75rem', minWidth: 0 }}>
      <legend className="muted">Nhập bảng theo từng cột (trái → phải)</legend>
      <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', marginBottom: '0.5rem' }}>
        <span className="muted">Số cột x:</span>
        <button
          type="button"
          className="button small"
          aria-label="Bớt một cột"
          disabled={disabled || columns.length <= 2}
          onClick={() => onChange(resizeManualTable(value, columns.length - 1))}
        >
          −
        </button>
        <strong aria-live="polite">{columns.length}</strong>
        <button
          type="button"
          className="button small"
          aria-label="Thêm một cột"
          disabled={disabled || columns.length >= 9}
          onClick={() => onChange(resizeManualTable(value, columns.length + 1))}
        >
          +
        </button>
      </div>
      <div style={{ overflowX: 'auto' }}>
        <div style={{ display: 'flex', alignItems: 'stretch', gap: '0.35rem', minWidth: 'max-content' }}>
          {columns.map((col, i) => (
            <div key={i} style={{ display: 'flex', gap: '0.35rem' }}>
              <div style={cell}>
                <label style={{ fontSize: '0.85em' }}>
                  x
                  <input
                    className="input"
                    style={small}
                    value={col.x}
                    disabled={disabled}
                    placeholder={i === 0 ? '-inf' : i === last ? '+inf' : 'vd: 1/2'}
                    onChange={e => setColumn(i, { x: e.target.value })}
                  />
                </label>
                <label style={{ fontSize: '0.85em' }}>
                  {deriv} tại x
                  <select
                    className="input"
                    style={small}
                    value={i === 0 || i === last ? '' : col.mark}
                    disabled={disabled || i === 0 || i === last}
                    onChange={e => setColumn(i, { mark: e.target.value as '' | '0' | 'd' })}
                  >
                    <option value="">(trống)</option>
                    <option value="0">0</option>
                    <option value="d">|| (không xác định)</option>
                  </select>
                </label>
                {!signOnly &&
                  (col.mark === 'd' && i !== 0 && i !== last ? (
                    <div style={{ display: 'flex', gap: '0.25rem' }}>
                      <label style={{ fontSize: '0.85em' }}>
                        {func} trái
                        <input
                          className="input"
                          style={small}
                          value={col.yLeft}
                          disabled={disabled}
                          placeholder="-inf"
                          onChange={e => setColumn(i, { yLeft: e.target.value })}
                        />
                      </label>
                      <label style={{ fontSize: '0.85em' }}>
                        phải
                        <input
                          className="input"
                          style={small}
                          value={col.yRight}
                          disabled={disabled}
                          placeholder="+inf"
                          onChange={e => setColumn(i, { yRight: e.target.value })}
                        />
                      </label>
                    </div>
                  ) : (
                    <label style={{ fontSize: '0.85em' }}>
                      {func}
                      <input
                        className="input"
                        style={small}
                        value={col.y}
                        disabled={disabled}
                        onChange={e => setColumn(i, { y: e.target.value })}
                      />
                    </label>
                  ))}
              </div>
              {i < last && (
                <label style={{ ...cell, width: '5.5rem', justifyContent: 'center', fontSize: '0.85em' }}>
                  dấu {deriv}
                  <select
                    className="input"
                    style={small}
                    value={signs[i]}
                    disabled={disabled}
                    onChange={e => setSign(i, e.target.value === '-' ? '-' : '+')}
                  >
                    <option value="+">+ (tăng)</option>
                    <option value="-">− (giảm)</option>
                  </select>
                </label>
              )}
            </div>
          ))}
        </div>
      </div>
      <p className="muted" style={{ margin: '0.35rem 0 0', fontSize: '0.85em' }}>
        Giá trị: số nguyên, thập phân, phân số a/b, -inf, +inf. Cột || là điểm hàm không xác định
        (tiệm cận đứng): nhập giới hạn hai bên. Hệ thống tự đặt vị trí giá trị và từ chối bảng có
        mũi tên mâu thuẫn với giá trị.
      </p>
    </fieldset>
  );
}
