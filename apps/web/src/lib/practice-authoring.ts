import type { ClassSummary, PracticeQuestion, QuestionType, TeacherPracticeEditorModel } from './domain';

// Frontend authoring contract for practice drafts.
export type PracticeDraftContent = Pick<TeacherPracticeEditorModel, 'title' | 'topic' | 'questions'>;
export type PracticeEditorSnapshot = {
  editor: TeacherPracticeEditorModel;
  classSummary?: ClassSummary;
  revision: string;
  defaultPoints: number;
  questionTypes: QuestionType[];
};
export type PracticeAuthoringScope = { classId: string; practiceId: string };
export type PracticeAiProposal = { id: string; question: PracticeQuestion; sourceId: string; sourceVersion: number };
export interface PracticeAuthoringPort {
  load(scope: PracticeAuthoringScope, signal?: AbortSignal): Promise<PracticeEditorSnapshot>;
  save(input: PracticeAuthoringScope & { expectedRevision: string; content: PracticeDraftContent }): Promise<PracticeEditorSnapshot>;
  review(input: PracticeAuthoringScope & { expectedRevision: string; questionId: string; approved: boolean }): Promise<PracticeEditorSnapshot>;
  publish(input: PracticeAuthoringScope & { expectedRevision: string }): Promise<{ publishedVersionId: string }>;
  newVersion(scope: PracticeAuthoringScope): Promise<PracticeEditorSnapshot>;
  propose(input: PracticeAuthoringScope & { expectedRevision: string; sourceId: string; sourceVersion: number; type: QuestionType }): Promise<PracticeAiProposal>;
  proposeBatch?(input: PracticeAuthoringScope & { expectedRevision: string; sourceId: string; sourceVersion: number; type: QuestionType; count: number }): Promise<PracticeAiProposal[]>;
}
