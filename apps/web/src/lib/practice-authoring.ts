import type {
  ClassSummary,
  PracticeQuestion,
  QuestionType,
  QuizContent,
  QuizDraftMetadata,
  QuizJobProgress,
  QuizLevel,
  QuizSectionSummary,
  QuizShortage,
  TeacherPracticeEditorModel,
} from './domain';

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
export type PracticeAiProposal = {
  id: string;
  question: PracticeQuestion;
  sourceId: string;
  sourceVersion: number;
  aiMeta?: QuizDraftMetadata;
};
export type PracticeQuizOptions = {
  focusTopic?: string;
  content?: QuizContent;
  level?: QuizLevel;
  sectionPaths?: string[][];
  explanations?: boolean;
  allowFactReuse?: boolean;
  signal?: AbortSignal;
  onProgress?: (progress: QuizJobProgress) => void;
  onShortages?: (shortages: QuizShortage[]) => void;
};
export interface PracticeAuthoringPort {
  load(scope: PracticeAuthoringScope, signal?: AbortSignal): Promise<PracticeEditorSnapshot>;
  save(input: PracticeAuthoringScope & { expectedRevision: string; content: PracticeDraftContent }): Promise<PracticeEditorSnapshot>;
  review(input: PracticeAuthoringScope & { expectedRevision: string; questionId: string; approved: boolean }): Promise<PracticeEditorSnapshot>;
  publish(input: PracticeAuthoringScope & { expectedRevision: string }): Promise<{ publishedVersionId: string }>;
  newVersion(scope: PracticeAuthoringScope): Promise<PracticeEditorSnapshot>;
  /** `focusTopic`: optional teacher focus; the AI ranks matching source passages first. */
  propose(input: PracticeAuthoringScope & { expectedRevision: string; sourceId: string; sourceVersion: number; type: QuestionType } & PracticeQuizOptions): Promise<PracticeAiProposal>;
  proposeBatch?(input: PracticeAuthoringScope & { expectedRevision: string; sourceId: string; sourceVersion: number; type: QuestionType; count: number } & PracticeQuizOptions): Promise<PracticeAiProposal[]>;
  listQuizSections?(input: { classId: string; sourceId: string; sourceVersion: number; content?: QuizContent; signal?: AbortSignal }): Promise<QuizSectionSummary[]>;
  regenerateProposal?(input: PracticeAuthoringScope & {
    expectedRevision: string;
    draftId: string;
    sourceId: string;
    sourceVersion: number;
    type: QuestionType;
    instruction?: string;
    signal?: AbortSignal;
  }): Promise<PracticeAiProposal>;
}
