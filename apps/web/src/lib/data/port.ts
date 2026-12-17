import type { PersonalDataPort } from '../personal-data';
import type { IntelligencePort } from '../intelligence';
import type { ClassroomAdminPort } from '../classroom-admin';
import type { ClassSourcePreview } from '../document-preview';
import type { PracticeAuthoringPort } from '../practice-authoring';
import type { AccountsPort } from '../accounts';
import type { AssignmentPort } from '../assignment';
import type { AssessmentPort } from '../assessment';
import type { ExamExportPort, ExamStudioPort } from '../exam-studio';
import type {
  CalendarEvent,
  DataRequest,
  DataRequestType,
  DocumentItem,
  DocumentVersion,
  FeedComment,
  FeedPost,
  IssuedCode,
  Login,
  NotificationItem,
  Page,
  PersonalNoteItem,
  PracticeAnswer,
  PracticeQuestion,
  PracticeQuestionFeedback,
  RouteParams,
  TeacherTutorInstructionConfig,
  TutorConversation,
  TutorMessage,
  TutorMode,
  TutorPolicyConfig,
  User,
  WorkspaceData,
} from '../domain';

export interface DocumentVersionPreviewBlock {
  blockId: string;
  kind: string;
  text: string;
  held: boolean;
  reviewApproved: boolean;
  confidence: number | null;
  reviewReason: string | null;
}

export interface DocumentVersionPreviewPage {
  pageNumber: number;
  flagged: boolean;
  blocks: DocumentVersionPreviewBlock[];
}

export interface DocumentVersionPreview {
  documentId: string;
  versionId: string;
  versionNumber: number;
  title: string;
  format: string;
  processingStatus: string;
  totalPages: number;
  flaggedPages: number[];
  pages: DocumentVersionPreviewPage[];
}

export interface DataAdapter {
  personalData: PersonalDataPort;
  practiceAuthoring: PracticeAuthoringPort;
  accounts: AccountsPort;
  assignment: AssignmentPort;
  assessment: AssessmentPort;
  readonly source: 'live' | 'mock';
  readonly fixtureSignature?: string;
  identity: {
    restore(): Promise<User | null>;
    login(input: Login): Promise<User>;
    logout(): Promise<void>;
    logoutAll(): Promise<void>;
    updateProfile(displayName: string | null): Promise<User>;
    activate(input: { username: string; activation_code: string; new_password: string }): Promise<void>;
    forgot(email: string): Promise<void>;
    reset(token: string, newPassword: string): Promise<void>;
    acceptInvitation(token: string, newPassword: string): Promise<void>;
    requests(cursor?: string): Promise<Page<DataRequest>>;
    createRequest(type: DataRequestType, reason?: string): Promise<DataRequest>;
    createStudent(username: string, displayName?: string): Promise<IssuedCode>;
    issueCode(userId: string, identityVerified: boolean): Promise<IssuedCode>;
  };
  social: {
    listPosts(classId: string, cursor?: string, signal?: AbortSignal): Promise<Page<FeedPost>>;
    listComments(classId: string, postId: string, cursor?: string, signal?: AbortSignal): Promise<Page<FeedComment>>;
    createPost(classId: string, content: string): Promise<FeedPost>;
    updatePost(classId: string, postId: string, content: string): Promise<FeedPost>;
    deletePost(classId: string, postId: string): Promise<void>;
    createComment(classId: string, postId: string, content: string): Promise<FeedComment>;
    deleteComment(classId: string, postId: string, commentId: string): Promise<void>;
  };
  calendar: {
    createEvent(event: Omit<CalendarEvent, 'id'>): Promise<CalendarEvent>;
    updateEvent(id: string, patch: Partial<CalendarEvent>, classId?: string): Promise<CalendarEvent>;
    deleteEvent(id: string, classId?: string): Promise<void>;
  };
  notifications: {
    listPage(options?: {
      limit?: number;
      cursor?: string;
      unreadOnly?: boolean;
      classId?: string;
      type?: string;
      signal?: AbortSignal;
    }): Promise<{ items: NotificationItem[]; unreadCount: number; nextCursor: string | null }>;
    markAsRead(id: string): Promise<void>;
    markAllAsRead(): Promise<void>;
  };
  document: {
    listClassDocuments?(classId: string, signal?: AbortSignal): Promise<DocumentItem[]>;
    previewClassSource(input: {classId: string; documentId: string; version?: number}): Promise<ClassSourcePreview>;
    uploadDocument(file: { name: string; size: number; type: string; file?: File | Blob; title: string; description?: string }): Promise<DocumentItem>;
    uploadVersion(documentId: string, file: { name: string; size: number; type: string; file?: File | Blob }): Promise<DocumentVersion>;
    acceptVersion(documentId: string, versionId: string): Promise<DocumentVersion>;
    previewVersion?(documentId: string, versionId: string): Promise<DocumentVersionPreview>;
    retryProcessing(documentId: string, versionNumber?: number, versionId?: string): Promise<DocumentItem>;
    downloadClassDocument(classId: string, documentId: string, version?: number, versionId?: string, original?: boolean): Promise<{ blob: Blob; filename?: string }>;
    /** PNG of a document figure printed with a question; same access as reading that document in the class. */
    loadClassFigure(classId: string, figure: { documentId: string; documentVersionId: string; blockId: string }): Promise<Blob>;
    shareDocument(documentId: string, classIds: string[]): Promise<void>;
    revokeShare(documentId: string, classId: string): Promise<void>;
    deleteDocument(documentId: string, options?: { confirmMultiClass?: boolean }): Promise<void>;
    saveNote(input: { id?: string; documentId: string; classId: string; locator: string; noteText: string; version?: number; pageNumber?: number; sourceQuote?: string }): Promise<PersonalNoteItem>;
    deleteNote(noteId: string): Promise<void>;
    toggleBookmark(documentId: string, classId: string, locator?: string, version?: number, pageNumber?: number): Promise<{ bookmarked: boolean }>;
  };
  tutor: {
    updatePolicyConfig?(classId: string, policy: Omit<TutorPolicyConfig, 'version'> & { expectedVersion: number | null }): Promise<TeacherTutorInstructionConfig>;
    updateConfig(classId: string, instructions: string): Promise<TeacherTutorInstructionConfig>;
    listMessages?(classId: string, conversationId: string, signal?: AbortSignal): Promise<TutorMessage[]>;
    createConversation(classId: string, title?: string): Promise<TutorConversation>;
    renameConversation?(classId: string, conversationId: string, title: string): Promise<TutorConversation>;
    deleteConversation?(classId: string, conversationId: string): Promise<void>;
    sendMessage(input: {
      classId: string;
      conversationId: string;
      content: string;
      mode: TutorMode;
      operation?: 'ASK' | 'CHECK' | 'HINT' | 'REVEAL';
      onChunk?: (chunk: string) => void;
      onStatus?: (stage: 'retrieving' | 'generating' | 'locating') => void;
      signal?: AbortSignal;
      isRetry?: boolean;
      retryUserMessageId?: string;
      viewportDocumentId?: string;
      viewportPage?: number;
    }): Promise<TutorMessage>;
    stopStreaming(conversationId: string): Promise<void>;
  };
  learning: {
    startPracticeAttempt(input: {
      classId: string;
      practiceId: string;
      intent?: 'start' | 'resume' | 'retry';
    }): Promise<{ attemptId: string; href: string }>;
    checkPracticeAnswer(input: {
      classId: string;
      practiceId: string;
      attemptId: string;
      questionId: string;
      answer: PracticeAnswer;
    }): Promise<PracticeQuestionFeedback>;
    savePracticeDraft(input: {
      classId: string;
      practiceId: string;
      attemptId: string;
      answers: Record<string, PracticeAnswer>;
      currentQuestionIndex?: number;
    }): Promise<{ savedAt: string }>;
    finishPracticeAttempt(input: {
      classId: string;
      practiceId: string;
      attemptId: string;
    }): Promise<{ resultHref: string; attemptId: string }>;
    createPracticeDraft(input: {
      classId: string;
      title: string;
      topic: string;
    }): Promise<{ practiceId: string; editHref: string }>;
    savePracticeEditorDraft(input: {
      classId: string;
      practiceId: string;
      title?: string;
      topic?: string;
      questions: PracticeQuestion[];
      expectedRevision?: string;
    }): Promise<{ savedAt: string; reviewedCount: number; canPublish: boolean }>;
    publishPractice(input: {
      classId: string;
      practiceId: string;
      expectedRevision?: string;
    }): Promise<{ success: boolean; practiceId: string; publishedVersionId: string }>;
    reviewEditorQuestion(input: {
      classId: string;
      practiceId: string;
      questionId: string;
      approved: boolean;
      expectedRevision?: string;
    }): Promise<{ reviewedCount: number; canPublish: boolean }>;
  };
  // Future domain extension ports:
  classroom: ClassroomAdminPort;
  administration?: unknown;
  intelligence: IntelligencePort;
  examStudio?: ExamStudioPort;
  examExport?: ExamExportPort;
  workspace: {
    load(routeId: string, params: RouteParams, signal?: AbortSignal): Promise<WorkspaceData>;
  };
}
