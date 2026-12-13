'use client';

import { useEffect, useState } from 'react';
import { useParams } from 'next/navigation';
import { adapter } from '@/lib/data';
import type { QuestionImageBlock } from '@/lib/domain';
import { MathText } from './math-text';

type FigureState = { key: string; url?: string; hidden?: boolean };

/**
 * A document figure printed with a question. The image is fetched with the viewer's
 * own access to that document in this class: when the share is revoked, or the
 * document is in the teacher's library only, students get a placeholder instead.
 */
export function QuestionFigure({ block }: { block: QuestionImageBlock }) {
  const params = useParams<{ classId?: string }>();
  const classId = typeof params?.classId === 'string' ? params.classId : '';
  const key = `${classId}:${block.documentVersionId}:${block.blockId}`;
  const [state, setState] = useState<FigureState>({ key: '' });

  const { documentId, documentVersionId, blockId } = block;
  useEffect(() => {
    if (!classId) return;
    let active = true;
    let url: string | undefined;
    adapter.document
      .loadClassFigure(classId, { documentId, documentVersionId, blockId })
      .then(blob => {
        if (!active) return;
        url = URL.createObjectURL(new Blob([blob], { type: 'image/png' }));
        setState({ key, url });
      })
      .catch(() => { if (active) setState({ key, hidden: true }); });
    return () => {
      active = false;
      if (url) URL.revokeObjectURL(url);
    };
  }, [key, classId, documentId, documentVersionId, blockId]);

  const current = state.key === key ? state : { key };
  const label = block.caption || 'Hình minh hoạ';
  return (
    <figure className="question-block question-figure">
      {current.url ? (
        // Object URL of an authenticated fetch: next/image cannot load it.
        // eslint-disable-next-line @next/next/no-img-element
        <img src={current.url} alt={label} />
      ) : (
        <div className="question-figure-placeholder" role="img" aria-label={label}>
          {!classId || current.hidden
            ? 'Hình minh hoạ hiện không khả dụng (tài liệu nguồn đã thu hồi hoặc chưa chia sẻ cho lớp).'
            : 'Đang tải hình…'}
        </div>
      )}
      {block.caption && <MathText as="figcaption" text={block.caption} />}
    </figure>
  );
}
