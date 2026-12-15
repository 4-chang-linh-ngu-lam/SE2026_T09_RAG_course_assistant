'use client';

import { QuestionFigure } from '@/components/question-figure';
import type { CitationItem, TutorMedia } from '@/lib/domain';

export const FIGURE_READING_LABEL = 'Đọc từ hình (tự động, có thể sai)';

/**
 * Document figures that go with a tutor answer. Images are fetched with the student's
 * current access to the document in this class (B7): a revoked share shows a placeholder.
 */
export function TutorFigures({ media }: { media: readonly TutorMedia[] | undefined }) {
  if (!media?.length) return null;
  return (
    <div className="tutor-figures">
      {media.map(item => (
        <div key={`${item.documentVersionId}:${item.blockId}`} className="tutor-figure">
          <QuestionFigure block={item} />
          {item.page !== undefined && <span className="tutor-figure-page">Hình ở trang {item.page}</span>}
        </div>
      ))}
    </div>
  );
}

export function isFigureReading(cite: Pick<CitationItem, 'kind'>): boolean {
  return cite.kind === 'figure_reading';
}

/**
 * The excerpt of a citation group. A figure reading (BUSINESS_RULES C7) is the machine's
 * description of a figure, not text printed in the document, so it is never shown as a
 * quotation.
 */
export function CitationExcerpt({ cite, quote }: { cite: Pick<CitationItem, 'kind'>; quote: string | undefined }) {
  if (!quote) return null;
  if (isFigureReading(cite)) {
    return (
      <div className="citation-figure-reading">
        <span className="tutor-figure-reading-badge">{FIGURE_READING_LABEL}</span>
        <p>{quote}</p>
      </div>
    );
  }
  return <blockquote className="citation-quote">“{quote}”</blockquote>;
}
