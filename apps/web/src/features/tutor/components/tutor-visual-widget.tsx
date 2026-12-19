'use client';

import { useState } from 'react';
import type { TutorVisualWidget as TutorVisualWidgetData } from '../../../lib/domain';
import { TutorMessageContent } from './tutor-message-content';

export function TutorVisualWidget({ visual }: { visual?: TutorVisualWidgetData }) {
  const [expanded, setExpanded] = useState(false);
  const [reloadKey, setReloadKey] = useState(0);

  if (!visual || !visual.html) return null;

  const baseHeight = visual.height ?? 340;
  const frameHeight = expanded ? Math.min(560, baseHeight + 160) : baseHeight;
  const badgeText =
    visual.kind === 'variation_table'
      ? 'SymPy xác minh'
      : visual.interactive !== false
        ? 'Tương tác trực tiếp'
        : 'Minh họa';

  return (
    <section className="tutor-visual-card" aria-label={visual.title}>
      <div className="tutor-visual-header">
        <div className="tutor-visual-title-group">
          <span className="tutor-visual-title">{visual.title}</span>
          <span className="tutor-visual-pill">{badgeText}</span>
        </div>
        <div className="tutor-visual-actions">
          {visual.interactive !== false && (
            <button
              type="button"
              className="tutor-visual-btn"
              onClick={() => setReloadKey(k => k + 1)}
              title="Đặt lại trạng thái ban đầu"
            >
              Đặt lại
            </button>
          )}
          <button
            type="button"
            className="tutor-visual-btn"
            onClick={() => setExpanded(e => !e)}
          >
            {expanded ? 'Thu gọn' : 'Mở rộng'}
          </button>
        </div>
      </div>
      <iframe
        key={reloadKey}
        className="tutor-visual-iframe"
        title={visual.title}
        sandbox="allow-scripts"
        srcDoc={visual.html}
        style={{ height: `${frameHeight}px` }}
        loading="lazy"
      />
      {visual.caption && (
        <div className="tutor-visual-caption">
          <TutorMessageContent content={visual.caption} />
        </div>
      )}
    </section>
  );
}
